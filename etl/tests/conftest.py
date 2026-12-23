"""Seam 2: the ETL's task entrypoints against the real webapp, run in-process on a real
Postgres, with every service outside the webapp faked. No test reaches the live internet,
and none needs a running Airflow scheduler.

One Postgres container per session. The webapp's migrations run once into a template
database; every test gets a fresh database cloned from it. Docker must be running.
"""

import atexit
import os
import shutil
import tempfile

# Airflow reads its configuration when first imported: give the DagBag check a throwaway
# home, so no test reads or writes the machine's own Airflow
_airflow_home = tempfile.mkdtemp(prefix="airflow-home-")
atexit.register(shutil.rmtree, _airflow_home, ignore_errors=True)
os.environ["AIRFLOW_HOME"] = _airflow_home

import uuid  # noqa: E402
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator  # noqa: E402
from dataclasses import dataclass  # noqa: E402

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

from job_scout_etl.config import EtlSettings  # noqa: E402

TEMPLATE_DATABASE = "job_scout_template"

# The service credential the webapp is configured with, and the ETL presents
ETL_TOKEN = "etl-test-credential"

# Where the ETL finds the webapp in tests; the harness routes this host to the in-process app
WEBAPP = "http://webapp.test"

Handler = Callable[[httpx2.Request], httpx2.Response | Awaitable[httpx2.Response]]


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


class Webapp(httpx2.AsyncBaseTransport):
    """The real webapp, in-process. A test can make its next calls fail, and reads the
    requests made."""

    def __init__(self, app: FastAPI) -> None:
        self._app = httpx2.ASGITransport(app=app)
        self._failures: list[tuple[str | None, Failure]] = []
        self.requests: list[httpx2.Request] = []

    def fail_next(self, *failures: Failure, path: str | None = None) -> None:
        """Fail the next calls, to `path` only when given, one failure each, in order."""
        self._failures.extend((path, failure) for failure in failures)

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        failure = None
        if self._failures and self._failures[0][0] in (None, request.url.path):
            _, failure = self._failures.pop(0)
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


@dataclass
class Etl:
    """What a test runs an ETL task entrypoint with: `await entrypoint(etl.settings,
    transport=etl.transport)`."""

    settings: EtlSettings
    transport: EtlTransport
    webapp: Webapp
    outside: OutsideServices


@pytest.fixture(scope="session")
def postgres_server() -> Iterator[PostgresContainer]:
    # A throwaway database needs no crash safety. Never use these settings outside tests.
    container = PostgresContainer("postgres:17-alpine", driver=None).with_command(
        "postgres -c fsync=off -c synchronous_commit=off -c full_page_writes=off"
    )
    with container as server:
        with psycopg.connect(server.get_connection_url(), autocommit=True) as conn:
            conn.execute(f"CREATE DATABASE {TEMPLATE_DATABASE}")
        migrations.upgrade(_database_url(server, TEMPLATE_DATABASE))
        yield server


@pytest.fixture
def webapp_settings(postgres_server: PostgresContainer) -> Iterator[Settings]:
    """The webapp's settings, on a fresh database."""
    name = f"test_{uuid.uuid4().hex}"
    admin_url = postgres_server.get_connection_url()
    with psycopg.connect(admin_url, autocommit=True) as conn:
        conn.execute(f"CREATE DATABASE {name} TEMPLATE {TEMPLATE_DATABASE}")
    yield Settings(
        database_url=_database_url(postgres_server, name),
        llm_retry_wait_seconds=0,
        etl_service_token=SecretStr(ETL_TOKEN),
    )
    with psycopg.connect(admin_url, autocommit=True) as conn:
        conn.execute(f"DROP DATABASE {name} WITH (FORCE)")


# What the webapp itself checks a Search Provider's key with, apart from the ETL's searches
accepts_every_key = httpx2.MockTransport(lambda request: httpx2.Response(200, json={}))


@pytest.fixture
async def webapp_app(webapp_settings: Settings) -> AsyncIterator[FastAPI]:
    """The webapp's API, started, on an empty database."""
    app = create_app(
        webapp_settings, model_lister=FakeModelLister(), search_transport=accepts_every_key
    )
    async with LifespanManager(app):
        yield app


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
    return Etl(settings, EtlTransport(webapp, outside), webapp, outside)


def _database_url(server: PostgresContainer, database: str) -> str:
    host = server.get_container_host_ip()
    port = server.get_exposed_port(5432)
    return f"postgresql://{server.username}:{server.password}@{host}:{port}/{database}"
