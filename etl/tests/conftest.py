"""Seam 2: the ETL's task entrypoints against the real webapp, run in-process on a real
Postgres, with every service outside the webapp faked. No test reaches the live internet,
and none needs a running Airflow scheduler.

One Postgres container per test run (on tmpfs), shared across pytest-xdist workers.
The webapp's migrations run once into a template database; each worker keeps one database
cloned from it and resets dirty tables and sequences between tests. Docker must be running.
"""

import asyncio
import atexit
import contextlib
import fcntl
import json
import os
import shutil
import tempfile
import time

# Airflow reads its configuration when first imported: give the DagBag check a throwaway
# home, so no test reads or writes the machine's own Airflow
_airflow_home = tempfile.mkdtemp(prefix="airflow-home-")
atexit.register(shutil.rmtree, _airflow_home, ignore_errors=True)
os.environ["AIRFLOW_HOME"] = _airflow_home

import uuid  # noqa: E402
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator  # noqa: E402
from dataclasses import dataclass  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import Any  # noqa: E402

import httpx2  # noqa: E402
import psycopg  # noqa: E402
import pytest  # noqa: E402
from asgi_lifespan import LifespanManager  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from job_scout import migrations  # noqa: E402
from job_scout.app import create_app  # noqa: E402
from job_scout.config import Settings  # noqa: E402
from job_scout.llm.fake import FakeModelLister  # noqa: E402
from pydantic import SecretStr  # noqa: E402
from testcontainers.community.postgres import PostgresContainer  # noqa: E402
from testcontainers.core.docker_client import DockerClient  # noqa: E402

from job_scout_etl.config import EtlSettings  # noqa: E402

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
_PG_DIR_ENV = "_JOB_SCOUT_ETL_PG_DIR"
_controller_pg_dir: Path | None = None

# The service credential the webapp is configured with, and the ETL presents
ETL_TOKEN = "etl-test-credential"

# Where the ETL finds the webapp in tests; the harness routes this host to the in-process app
WEBAPP = "http://webapp.test"

Handler = Callable[[httpx2.Request], httpx2.Response | Awaitable[httpx2.Response]]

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


def pytest_xdist_auto_num_workers(config: pytest.Config) -> int:
    if config.option.keyword or config.option.capture == "no":
        return 0
    args = [arg for arg in config.args if not arg.startswith("-")]
    if args and all("::" in arg for arg in args):
        return 0
    if len(args) == 1 and Path(args[0].split("::", 1)[0]).is_file():
        return 0
    return min(os.cpu_count() or 1, 4)


def pytest_configure(config: pytest.Config) -> None:
    global _controller_pg_dir
    if hasattr(config, "workerinput"):
        return
    numprocesses = getattr(config.option, "numprocesses", None)
    if numprocesses not in (None, 0):
        state_dir = Path(tempfile.mkdtemp(prefix="job-scout-etl-pg-"))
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
    for item in items:
        if item.path.name == "test_dags.py":
            item.add_marker(pytest.mark.xdist_group("dags"))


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


class LiveInternetRefused(AssertionError):
    """A request to a host no test serves: it would have reached the live internet."""


class OutsideServices(httpx2.AsyncBaseTransport):
    """Every service outside the webapp the ETL calls (search providers, ATS boards), faked.
    A test serves canned answers per host, and reads the requests made; a request to any
    other host fails the test."""

    def __init__(self) -> None:
        self._hosts: dict[str, Handler] = {}
        self.requests: list[httpx2.Request] = []

    def serve(self, host: str, handler: Handler) -> None:
        """Answer every request to `host` with `handler`."""
        self._hosts[host] = handler

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        handler = self._hosts.get(request.url.host)
        if handler is None:
            raise LiveInternetRefused(f"No test serves {request.url.host}: {request.url}")
        answer = handler(request)
        return answer if isinstance(answer, httpx2.Response) else await answer


# How a call to the webapp fails: answered with this status code without reaching the app;
# a connection error raised before reaching it; or any other transport error raised after
# the app handled the request, as when its answer is lost
Failure = int | httpx2.TransportError

# Errors that happen before a request reaches the webapp
_UNCONNECTED = (httpx2.ConnectError, httpx2.ConnectTimeout)


# Which calls a failure is for
Matches = Callable[[httpx2.Request], bool]


class Webapp(httpx2.AsyncBaseTransport):
    """The real webapp, in-process. A test can make its next calls fail, and reads the
    requests made."""

    def __init__(self, app: FastAPI) -> None:
        self._app = httpx2.ASGITransport(app=app)
        self._failures: list[tuple[str | None, Matches | None, Failure]] = []
        self.requests: list[httpx2.Request] = []

    def fail_next(
        self, *failures: Failure, path: str | None = None, matching: Matches | None = None
    ) -> None:
        """Fail the next calls, to `path` only when given, and only those `matching` says
        when given, one failure each, in order."""
        self._failures.extend((path, matching, failure) for failure in failures)

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        failure = None
        if self._failures:
            path, matching, first = self._failures[0]
            if path in (None, request.url.path) and (matching is None or matching(request)):
                self._failures.pop(0)
                failure = first
        if isinstance(failure, int):
            return httpx2.Response(failure, json={"detail": "Failed by the test"})
        if isinstance(failure, _UNCONNECTED):
            raise failure
        response = await self._app.handle_async_request(request)
        if failure is not None:
            await response.aread()
            raise failure
        return response


class EtlTransport(httpx2.AsyncBaseTransport):
    """What every ETL request goes through in tests: to the webapp, or to an outside
    service."""

    def __init__(self, webapp: Webapp, outside: OutsideServices) -> None:
        self._webapp = webapp
        self._outside = outside
        self._webapp_host = httpx2.URL(WEBAPP).host

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        if request.url.host == self._webapp_host:
            return await self._webapp.handle_async_request(request)
        return await self._outside.handle_async_request(request)


class FakeClock:
    """The time `discovery` waits by: a wait passes at once, unless a test holds waits, and
    moves the time on. A test reads the waits asked for, and can let time pass."""

    def __init__(self) -> None:
        self.time = 1000.0
        self.waits: list[float] = []
        self._go_on = asyncio.Event()
        self._go_on.set()

    def now(self) -> float:
        return self.time

    async def sleep(self, seconds: float) -> None:
        until = self.time + seconds
        self.waits.append(seconds)
        await self._go_on.wait()
        self.time = max(self.time, until)

    def hold(self) -> None:
        """Keep every wait from ending until `release`."""
        self._go_on.clear()

    def release(self) -> None:
        self._go_on.set()


@dataclass
class Etl:
    """What a test runs an ETL task entrypoint with: `await entrypoint(etl.settings,
    transport=etl.transport)`, and `clock=etl.clock` for `discovery`."""

    settings: EtlSettings
    transport: EtlTransport
    webapp: Webapp
    outside: OutsideServices
    clock: FakeClock


class _WorkerDatabase:
    def __init__(self, server: _PostgresServer) -> None:
        self.server = server
        self.admin_url = server.url()
        self.name = f"test_{uuid.uuid4().hex}"
        self.url = server.url(self.name)
        self.settings = Settings(
            database_url=self.url,
            llm_retry_wait_seconds=0,
            etl_service_token=SecretStr(ETL_TOKEN),
        )
        with _file_lock(server.lock_path):
            with psycopg.connect(self.admin_url, autocommit=True) as conn:
                conn.execute(f"CREATE DATABASE {self.name} TEMPLATE {TEMPLATE_DATABASE}")
        self._conn = psycopg.connect(self.url)

    def reset(self) -> None:
        self._conn.execute(_RESET_DB_SQL)
        self._conn.commit()

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self._conn.close()
        with psycopg.connect(self.admin_url, autocommit=True) as conn:
            conn.execute(f"DROP DATABASE IF EXISTS {self.name} WITH (FORCE)")


@pytest.fixture(scope="session")
def postgres_server() -> Iterator[_PostgresServer]:
    pg_dir = os.environ.get(_PG_DIR_ENV)
    if pg_dir is not None:
        yield _start_shared_postgres(Path(pg_dir))
        return
    container = (
        PostgresContainer(POSTGRES_IMAGE, driver=None)
        .with_tmpfs_mount("/var/lib/postgresql/data")
        .with_command(" ".join(POSTGRES_COMMAND))
    )
    with container as running:
        server = _PostgresServer(
            host=running.get_container_host_ip(),
            port=str(running.get_exposed_port(5432)),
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
    try:
        yield db
    finally:
        db.close()


@pytest.fixture
def webapp_settings(_worker_db: _WorkerDatabase) -> Iterator[Settings]:
    """The webapp's settings, on a fresh database."""
    yield _worker_db.settings
    _worker_db.reset()


# What the webapp itself checks a Search Provider's key with, apart from the ETL's searches
accepts_every_key = httpx2.MockTransport(lambda request: httpx2.Response(200, json={}))


@pytest.fixture(scope="session")
async def _worker_webapp(_worker_db: _WorkerDatabase) -> AsyncIterator[FastAPI]:
    app = create_app(
        _worker_db.settings, model_lister=FakeModelLister(), search_transport=accepts_every_key
    )
    async with LifespanManager(app):
        yield app


@pytest.fixture
async def webapp_app(webapp_settings: Settings, _worker_webapp: FastAPI) -> FastAPI:
    """The webapp's API, started, on an empty database."""
    return _worker_webapp


@pytest.fixture
async def user(webapp_app: FastAPI) -> AsyncIterator[httpx2.AsyncClient]:
    """The webapp's user-facing API, to set up and check what the ETL changed."""
    transport = httpx2.ASGITransport(app=webapp_app)
    async with httpx2.AsyncClient(transport=transport, base_url=WEBAPP) as client:
        yield client


@pytest.fixture
def etl(webapp_app: FastAPI) -> Etl:
    """The ETL, pointed at the in-process webapp, with every outside service faked."""
    webapp = Webapp(webapp_app)
    outside = OutsideServices()
    settings = EtlSettings(
        job_scout_api_url=WEBAPP,
        etl_service_token=SecretStr(ETL_TOKEN),
        api_retry_wait_seconds=0,
        search_retry_wait_seconds=0,
        brave_request_interval_seconds=0,
        board_retry_wait_seconds=0,
    )
    return Etl(settings, EtlTransport(webapp, outside), webapp, outside, FakeClock())


# The webapp, set up as the user (and, for what the ETL would report, the ETL) would, and
# what it stores, as the user reads it


async def support(user: httpx2.AsyncClient, *ats: str) -> None:
    """Report adapters for `ats`, as an ETL with those adapters would."""
    response = await user.post(
        "/api/etl/adapters",
        json={"adapters": list(ats)},
        headers={"Authorization": f"Bearer {ETL_TOKEN}"},
    )
    assert response.status_code == 200, response.text


async def watch(user: httpx2.AsyncClient, url: str) -> None:
    response = await user.post("/api/watchlist", json={"url": url})
    assert response.status_code == 201, response.text


async def watchlist(user: httpx2.AsyncClient) -> dict[str, dict[str, Any]]:
    """The Watchlist entries, by board."""
    response = await user.get("/api/watchlist", params={"page_size": 100})
    page = response.json()
    assert page["total"] == len(page["items"]), "more entries than one page holds"
    return {entry["ats_board"]: entry for entry in page["items"]}


async def postings(user: httpx2.AsyncClient) -> dict[str, dict[str, Any]]:
    """The stored Job Postings, by title."""
    response = await user.get("/api/job-postings")
    return {posting["title"]: posting for posting in response.json()}


async def description(user: httpx2.AsyncClient, title: str = "Data Engineer") -> str:
    """The stored text of the Job Posting with this title, which only the posting by itself
    has."""
    posting_id = (await postings(user))[title]["id"]
    response = await user.get(f"/api/job-postings/{posting_id}")
    assert response.status_code == 200, response.text
    text = response.json()["description"]
    assert isinstance(text, str)
    return text
