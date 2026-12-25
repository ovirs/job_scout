"""Test harness: the HTTP API against a real Postgres, with queued tasks run in-test.

One Postgres container per test run (on tmpfs), shared across pytest-xdist workers.
Migrations run once into a template database; each worker keeps one database cloned from
it, resetting dirty tables and sequences between tests (and re-cloning from the template
if a test changes the schema). One FastAPI app, SQLAlchemy engine, and Procrastinate queue
stay warm across tests.

Browser tests drive one frontend dev server and one headless Chromium browser per browser
worker, giving each test a fresh BrowserContext, against the in-process API and the fake
LLM. They need the frontend's packages (`npm ci` in webapp/frontend) and Chromium
(`uv run playwright install chromium`).
"""

import asyncio
import atexit
import contextlib
import fcntl
import json
import os
import shutil
import socket
import tempfile
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import httpx
import httpx2
import psycopg
import pytest
import uvicorn
from asgi_lifespan import LifespanManager
from fastapi import FastAPI
from playwright.async_api import Browser, Page, async_playwright
from procrastinate.periodic import PeriodicDeferrer
from testcontainers.community.postgres import PostgresContainer
from testcontainers.core.docker_client import DockerClient

from job_scout import migrations, queue
from job_scout.app import create_app
from job_scout.config import Settings
from job_scout.llm.fake import FakeLlm, FakeModelLister
from job_scout.llm.interface import ModelChoice
from job_scout.llm_runs.domain import STUCK_AFTER
from job_scout.runtime import Runtime
from job_scout.waits import domain as waits

TEMPLATE_DATABASE = "job_scout_template"
POSTGRES_IMAGE = "postgres:17-alpine"
POSTGRES_COMMAND = [
    "postgres",
    "-c",
    "fsync=off",
    "-c",
    "synchronous_commit=off",
    "-c",
    "full_page_writes=off",
    "-c",
    "max_connections=200",
]
_PG_DIR_ENV = "_JOB_SCOUT_PG_DIR"
_controller_pg_dir: Path | None = None

# The Anthropic key the `client` fixture sets up, which the fake lister accepts
TEST_KEY = "sk-ant-test-0000000000000000"

# The service credential the ETL presents, which the `settings` fixture configures
ETL_TOKEN = "etl-test-credential"
FRONTEND = Path(__file__).parents[2] / "frontend"

# Clears every non-empty table (bypassing FK/trigger overhead) and resets every touched
# sequence back to its start value. Runs in ~2-3ms instead of ~35ms for CREATE+DROP DB.
_RESET_DB_SQL = """
DO $$
DECLARE
    r record;
    has_row boolean;
BEGIN
    SET LOCAL session_replication_role = 'replica';
    FOR r IN
        SELECT tablename FROM pg_tables
        WHERE schemaname = 'public' AND tablename <> 'alembic_version'
    LOOP
        EXECUTE format('SELECT EXISTS (SELECT 1 FROM %I LIMIT 1)', r.tablename) INTO has_row;
        IF has_row THEN
            EXECUTE format('DELETE FROM %I', r.tablename);
        END IF;
    END LOOP;
    FOR r IN
        SELECT sequencename FROM pg_sequences
        WHERE schemaname = 'public' AND last_value IS NOT NULL
    LOOP
        EXECUTE format('ALTER SEQUENCE %I RESTART', r.sequencename);
    END LOOP;
END $$;
"""

_SCHEMA_SIGNATURE_SQL = """
SELECT
    (SELECT count(*) FROM pg_tables WHERE schemaname = 'public'),
    (SELECT count(*) FROM pg_attribute a
     JOIN pg_class c ON c.oid = a.attrelid
     JOIN pg_namespace n ON n.oid = c.relnamespace
     WHERE n.nspname = 'public' AND c.relkind = 'r' AND a.attnum > 0 AND NOT a.attisdropped)
"""


def pytest_xdist_auto_num_workers(config: pytest.Config) -> int:
    """Cap auto workers to avoid excessive startup/DB contention, and stay single-process
    for focused runs (-k, -s, a single test file, or a single test node) where spawning
    workers is slower than running in-process."""
    if config.option.keyword or config.option.capture == "no":
        return 0
    args = [arg for arg in config.args if not arg.startswith("-")]
    if args and all("::" in arg for arg in args):
        return 0
    if len(args) == 1 and Path(args[0].split("::", 1)[0]).is_file():
        return 0
    return min(os.cpu_count() or 1, 8)


def pytest_configure(config: pytest.Config) -> None:
    """When running under pytest-xdist, prepare a shared state directory on the controller
    so all workers reuse a single Postgres container that is cleaned up after all workers exit."""
    global _controller_pg_dir
    if hasattr(config, "workerinput"):
        return
    numprocesses = getattr(config.option, "numprocesses", None)
    if numprocesses not in (None, 0):
        state_dir = Path(tempfile.mkdtemp(prefix="job-scout-pg-"))
        os.environ[_PG_DIR_ENV] = str(state_dir)
        _controller_pg_dir = state_dir
        atexit.register(_cleanup_shared_postgres, state_dir)


def pytest_unconfigure(config: pytest.Config) -> None:
    global _controller_pg_dir
    if _controller_pg_dir is not None and not hasattr(config, "workerinput"):
        _cleanup_shared_postgres(_controller_pg_dir)
        _controller_pg_dir = None
        os.environ.pop(_PG_DIR_ENV, None)


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Group tests that share expensive session/module servers so xdist starts each once:
    - browser tests stay in one group (one Vite dev server + one Chromium browser, avoiding
      concurrent writes to node_modules/.vite)
    - frontend proxy tests stay in one group (one Caddy container)"""
    for item in items:
        if "browser" in item.keywords:
            item.add_marker(pytest.mark.xdist_group("browser"))
        elif item.path.name == "test_frontend_proxy.py":
            item.add_marker(pytest.mark.xdist_group("frontend-proxy"))


def _cleanup_shared_postgres(state_dir: Path) -> None:
    state_file = state_dir / "pg.json"
    if state_file.exists():
        with contextlib.suppress(Exception):
            info = json.loads(state_file.read_text(encoding="utf-8"))
            container_id = info.get("container_id")
            if container_id:
                DockerClient().client.containers.get(container_id).remove(force=True)
    shutil.rmtree(state_dir, ignore_errors=True)


@dataclass(frozen=True)
class _PostgresServer:
    host: str
    port: str
    username: str
    password: str
    dbname: str
    lock_path: Path | None = None

    def url(self, database: str | None = None) -> str:
        db = database or self.dbname
        return f"postgresql://{self.username}:{self.password}@{self.host}:{self.port}/{db}"


@contextlib.contextmanager
def _file_lock(lock_path: Path | None) -> Iterator[None]:
    if lock_path is None:
        yield
        return
    with lock_path.open("a+") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _wait_for_postgres(url: str, timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while True:
        try:
            with psycopg.connect(url) as conn:
                conn.execute("SELECT 1")
            return
        except psycopg.OperationalError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.05)


def _start_shared_postgres(state_dir: Path) -> _PostgresServer:
    lock_path = state_dir / "pg.lock"
    state_file = state_dir / "pg.json"
    with _file_lock(lock_path):
        if not state_file.exists():
            docker_client = DockerClient()
            try:
                docker_client.client.images.get(POSTGRES_IMAGE)
            except Exception:
                docker_client.client.images.pull(POSTGRES_IMAGE)
            container = docker_client.client.containers.run(
                POSTGRES_IMAGE,
                command=POSTGRES_COMMAND,
                environment={
                    "POSTGRES_USER": "test",
                    "POSTGRES_PASSWORD": "test",
                    "POSTGRES_DB": "test",
                },
                ports={"5432/tcp": None},
                tmpfs={"/var/lib/postgresql/data": ""},
                detach=True,
                auto_remove=True,
            )
            host = docker_client.host()
            port = str(docker_client.port(container.id, 5432))
            server = _PostgresServer(
                host=host,
                port=port,
                username="test",
                password="test",
                dbname="test",
                lock_path=lock_path,
            )
            try:
                _wait_for_postgres(server.url())
                with psycopg.connect(server.url(), autocommit=True) as conn:
                    conn.execute(f"CREATE DATABASE {TEMPLATE_DATABASE}")
                migrations.upgrade(server.url(TEMPLATE_DATABASE))
            except Exception:
                with contextlib.suppress(Exception):
                    container.remove(force=True)
                raise
            tmp = state_dir / f"pg.{os.getpid()}.tmp"
            tmp.write_text(
                json.dumps(
                    {
                        "container_id": container.id,
                        "host": host,
                        "port": port,
                        "username": "test",
                        "password": "test",
                        "dbname": "test",
                    }
                ),
                encoding="utf-8",
            )
            os.replace(tmp, state_file)
        info = json.loads(state_file.read_text(encoding="utf-8"))
        return _PostgresServer(
            host=info["host"],
            port=info["port"],
            username=info["username"],
            password=info["password"],
            dbname=info["dbname"],
            lock_path=lock_path,
        )


class _WorkerDatabase:
    """One persistent test database per pytest worker, reset between tests and re-cloned
    from the template if a test changes the schema (migrations or direct DDL)."""

    def __init__(self, server: _PostgresServer) -> None:
        self.server = server
        self.admin_url = server.url()
        self.name = f"test_{uuid.uuid4().hex}"
        self.url = server.url(self.name)
        self.settings = Settings(
            database_url=self.url,
            llm_retry_wait_seconds=0,
            worker_concurrency=1,  # so tasks, and the fake LLM's canned answers, keep their order
            etl_service_token=ETL_TOKEN,
        )
        self.generation = 0
        self.schema_dirty = False
        self._create_from_template()
        self._conn = psycopg.connect(self.url)
        self._expected_signature = self._schema_signature()

    def _create_from_template(self) -> None:
        # Postgres forbids concurrent CREATE DATABASE ... TEMPLATE on the same template DB
        with _file_lock(self.server.lock_path):
            with psycopg.connect(self.admin_url, autocommit=True) as conn:
                conn.execute(f"CREATE DATABASE {self.name} TEMPLATE {TEMPLATE_DATABASE}")

    def _drop(self) -> None:
        with psycopg.connect(self.admin_url, autocommit=True) as conn:
            conn.execute(f"DROP DATABASE IF EXISTS {self.name} WITH (FORCE)")

    def _schema_signature(self) -> tuple[int, int]:
        row = self._conn.execute(_SCHEMA_SIGNATURE_SQL).fetchone()
        self._conn.commit()
        assert row is not None
        return (int(row[0]), int(row[1]))

    def reset(self) -> None:
        if self.schema_dirty:
            self.recreate()
            return
        try:
            if self._schema_signature() != self._expected_signature:
                self.recreate()
                return
            self._conn.execute(_RESET_DB_SQL)
            self._conn.commit()
        except psycopg.Error:
            self.recreate()

    def recreate(self) -> None:
        with contextlib.suppress(Exception):
            self._conn.close()
        self._drop()
        self._create_from_template()
        self._conn = psycopg.connect(self.url)
        self.schema_dirty = False
        self.generation += 1

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self._conn.close()
        self._drop()


class _WorkerApp:
    """One warm FastAPI app (with its SQLAlchemy engine and Procrastinate queue) per worker.
    Reopens automatically if the worker database was re-cloned after a schema-mutating test."""

    def __init__(self, db: _WorkerDatabase) -> None:
        self.db = db
        self.app: FastAPI = create_app(
            db.settings,
            model_lister=FakeModelLister(),
            search_transport=FakeSearchProviders(),
        )
        self._lifespan: LifespanManager | None = None
        self._generation = -1

    async def ensure_ready(self) -> FastAPI:
        if self._lifespan is None or self._generation != self.db.generation:
            await self.close()
            lifespan = LifespanManager(self.app)
            await lifespan.__aenter__()
            self._lifespan = lifespan
            self._generation = self.db.generation
        return self.app

    @property
    def runtime(self) -> Runtime:
        return Runtime(self.app.state.sessions, self.app.state.task_queue)

    async def close(self) -> None:
        if self._lifespan is not None:
            lifespan, self._lifespan = self._lifespan, None
            with contextlib.suppress(Exception):
                await lifespan.__aexit__(None, None, None)


@pytest.fixture(scope="session")
def postgres_server() -> Iterator[_PostgresServer]:
    pg_dir = os.environ.get(_PG_DIR_ENV)
    if pg_dir is not None:
        yield _start_shared_postgres(Path(pg_dir))
        return
    # Single-process run: start a throwaway container on tmpfs and stop it at session end.
    container = (
        PostgresContainer(POSTGRES_IMAGE, driver=None)
        .with_tmpfs_mount("/var/lib/postgresql/data")
        .with_command(" ".join(POSTGRES_COMMAND))
    )
    with container as running:
        server = _PostgresServer(
            host=running.get_container_host_ip(),
            port=str(running.get_exposed_port(running.port)),
            username=running.username,
            password=running.password,
            dbname=running.dbname,
        )
        with psycopg.connect(server.url(), autocommit=True) as conn:
            conn.execute(f"CREATE DATABASE {TEMPLATE_DATABASE}")
        migrations.upgrade(server.url(TEMPLATE_DATABASE))
        yield server


@pytest.fixture(scope="session")
def _worker_db(postgres_server: _PostgresServer) -> Iterator[_WorkerDatabase]:
    db = _WorkerDatabase(postgres_server)
    orig_downgrade = migrations.downgrade

    def tracked_downgrade(database_url: str, revision: str) -> None:
        if database_url == db.url:
            db.schema_dirty = True
        orig_downgrade(database_url, revision)

    migrations.downgrade = tracked_downgrade
    try:
        yield db
    finally:
        migrations.downgrade = orig_downgrade
        db.close()


@pytest.fixture(scope="session")
async def _worker_app(_worker_db: _WorkerDatabase) -> AsyncIterator[_WorkerApp]:
    worker_app = _WorkerApp(_worker_db)
    await worker_app.ensure_ready()
    try:
        yield worker_app
    finally:
        await worker_app.close()


@pytest.fixture
def settings(_worker_db: _WorkerDatabase) -> Iterator[Settings]:
    yield _worker_db.settings
    _worker_db.reset()


@pytest.fixture
async def shared_runtime(settings: Settings, _worker_app: _WorkerApp) -> Runtime:
    """The worker's warm SQLAlchemy sessions and Procrastinate queue on the test database."""
    await _worker_app.ensure_ready()
    return _worker_app.runtime


@pytest.fixture
async def runtime(shared_runtime: Runtime) -> Runtime:
    """The resources a package works with, on the test database."""
    return shared_runtime


class FakeSearchProviders(httpx2.AsyncBaseTransport):
    """Serper's and Brave's search APIs, which the API checks a key with in tests: they accept
    every key, or answer with what `answer` was given. Records the requests made. A test can
    `hold` the next request, which then goes unanswered until the event it returns is set."""

    def __init__(self) -> None:
        self.requests: list[httpx2.Request] = []
        self._answer: httpx2.Response | httpx2.RequestError | None = None
        self._held: asyncio.Event | None = None

    def hold(self) -> asyncio.Event:
        self._held = asyncio.Event()
        return self._held

    def answer(self, answer: httpx2.Response | httpx2.RequestError) -> None:
        """Answer every later request with this response, or raise this error."""
        self._answer = answer

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        held, self._held = self._held, None
        if held is not None:
            await held.wait()
        if isinstance(self._answer, httpx2.RequestError):
            raise self._answer
        return self._answer or httpx2.Response(200, json={})


@pytest.fixture
def fake_search_providers() -> FakeSearchProviders:
    return FakeSearchProviders()


@pytest.fixture
def fake_lister() -> FakeModelLister:
    """What the API checks a key with in tests: lists canned models, or refuses."""
    return FakeModelLister()


@pytest.fixture
async def client_without_provider(
    settings: Settings,
    _worker_app: _WorkerApp,
    fake_lister: FakeModelLister,
    fake_search_providers: FakeSearchProviders,
) -> AsyncIterator[httpx.AsyncClient]:
    """The API on an empty database, with no Provider set up yet."""
    app = await _worker_app.ensure_ready()
    app.state.model_lister = fake_lister
    app.state.search_transport = fake_search_providers
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


@pytest.fixture
async def client_with_provider_only(
    client_without_provider: httpx.AsyncClient,
) -> httpx.AsyncClient:
    """The API with Anthropic's key saved, `TEST_KEY`, and no default model chosen yet."""
    await set_up_provider(client_without_provider)
    return client_without_provider


@pytest.fixture
async def client(client_with_provider_only: httpx.AsyncClient) -> httpx.AsyncClient:
    """The API set up: Anthropic with `TEST_KEY`, and `DEFAULT_CHOICE` for every step."""
    await set_up_defaults(client_with_provider_only)
    return client_with_provider_only


# The default model choice the `client` fixture sets up for every step
DEFAULT_CHOICE = ModelChoice(provider="anthropic", model="claude-opus-5-5", effort=None)


async def set_up_provider(client: httpx.AsyncClient) -> None:
    response = await client.put("/api/settings/providers/anthropic/key", json={"api_key": TEST_KEY})
    response.raise_for_status()


async def set_up_defaults(client: httpx.AsyncClient) -> None:
    choice = {"provider": "anthropic", "model": DEFAULT_CHOICE.model, "effort": None}
    response = await client.put(
        "/api/settings/defaults",
        json={
            "extraction": choice,
            "evaluation": choice,
            "cover_letter": choice,
            "location_search_words": choice,
        },
    )
    response.raise_for_status()


@pytest.fixture
def fake_llm() -> FakeLlm:
    """The LLM the worker calls in tests: give it canned outcomes, read its calls."""
    return FakeLlm()


@pytest.fixture
def run_queued_tasks(
    settings: Settings,
    shared_runtime: Runtime,
    fake_llm: FakeLlm,
    fake_lister: FakeModelLister,
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[[], Awaitable[None]]:
    """Run every queued task to completion, retries included, then return. The worker's
    periodic tasks are not queued, which would otherwise come at each new minute; a test
    runs the look for tries due itself, when it means to."""

    async def no_periodic_tasks(self: PeriodicDeferrer) -> None:
        return None

    monkeypatch.setattr(PeriodicDeferrer, "worker", no_periodic_tasks)

    async def run() -> None:
        await shared_runtime.task_queue.run_worker_async(
            additional_context=queue.worker_context(
                shared_runtime.sessions, fake_llm.connect, fake_lister
            ),
            wait=False,
            concurrency=settings.worker_concurrency,
            listen_notify=False,
            install_signal_handlers=False,
        )

    return run


@pytest.fixture
def queued_tasks(shared_runtime: Runtime) -> Callable[[], Awaitable[list[str]]]:
    """The names of the tasks waiting in the queue, but for the looks for tries due, for
    postings to screen, for those due their extraction or Evaluation and for models that got
    a price, which the worker queues every minute."""

    async def list_queued() -> list[str]:
        jobs = await shared_runtime.task_queue.job_manager.list_jobs_async(status="todo")
        looks = (
            waits.TRY_TASK,
            queue.SCREENING_TASK,
            queue.PIPELINE_WORK_TASK,
            queue.PRICED_WORK_TASK,
        )
        return [job.task_name for job in jobs if job.task_name not in looks]

    return list_queued


@pytest.fixture
def make_stuck(settings: Settings) -> Callable[[str, int], None]:
    """Make an LLM run, by its table and id, look running for longer than any attempt takes,
    as if its worker died."""

    def make(table: str, run_id: int) -> None:
        with psycopg.connect(settings.database_url) as conn:
            conn.execute(
                f"UPDATE {table} SET status = 'running', started_at = now() - %(by)s"
                " WHERE id = %(id)s",
                {"by": STUCK_AFTER * 2, "id": run_id},
            )

    return make


@pytest.fixture(scope="session")
async def _browser_api(_worker_app: _WorkerApp) -> AsyncIterator[str]:
    """One uvicorn server per worker serving the shared FastAPI app for browser tests."""
    app = await _worker_app.ensure_ready()
    port = _free_port()
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            log_level="warning",
            lifespan="off",
        )
    )
    serving = asyncio.create_task(server.serve())
    while not server.started:
        if serving.done():
            serving.result()  # raises why it stopped
        await asyncio.sleep(0.02)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    await serving


@pytest.fixture
async def api_url(
    settings: Settings,
    _worker_app: _WorkerApp,
    _browser_api: str,
    fake_lister: FakeModelLister,
    fake_search_providers: FakeSearchProviders,
) -> str:
    app = await _worker_app.ensure_ready()
    app.state.model_lister = fake_lister
    app.state.search_transport = fake_search_providers
    return _browser_api


def vite() -> str:
    path = FRONTEND / "node_modules" / ".bin" / "vite"
    assert path.exists(), "Install the frontend's packages: npm ci in webapp/frontend"
    return str(path)


@contextlib.asynccontextmanager
async def serve_frontend(api_url: str, *command: str) -> AsyncIterator[str]:
    """The frontend served by this Vite command, in front of the API given."""
    port = _free_port()
    server = await asyncio.create_subprocess_exec(
        vite(),
        *command,
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--strictPort",
        cwd=FRONTEND,
        env={**os.environ, "API_URL": api_url},
        stdout=asyncio.subprocess.DEVNULL,
    )
    url = f"http://127.0.0.1:{port}"
    try:
        async with httpx.AsyncClient() as client:
            for _ in range(500):
                try:
                    await client.get(url)
                    break
                except httpx.TransportError:
                    await asyncio.sleep(0.02)
            else:
                pytest.fail("The frontend's server did not start")
        yield url
    finally:
        if server.returncode is None:
            server.terminate()
            await server.wait()


@pytest.fixture(scope="session")
async def _vite_server(_browser_api: str) -> AsyncIterator[str]:
    async with serve_frontend(_browser_api) as url:
        yield url


@pytest.fixture
def frontend_url(api_url: str, _vite_server: str) -> str:
    return _vite_server


@pytest.fixture(scope="session")
async def _chromium() -> AsyncIterator[Browser]:
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        try:
            yield browser
        finally:
            await browser.close()


@pytest.fixture
async def page(frontend_url: str, _chromium: Browser) -> AsyncIterator[Page]:
    context = await _chromium.new_context(base_url=frontend_url)
    page = await context.new_page()
    try:
        yield page
    finally:
        await context.close()


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
        return port
