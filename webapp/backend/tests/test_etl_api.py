"""The ETL-facing endpoints: only the ETL, presenting the service credential, may call them."""

from collections.abc import AsyncIterator

import httpx
import pytest
from asgi_lifespan import LifespanManager
from conftest import ETL_TOKEN

from job_scout.app import create_app
from job_scout.config import Settings
from job_scout.llm.fake import FakeModelLister

ETL = {"Authorization": f"Bearer {ETL_TOKEN}"}


async def report_adapters(client: httpx.AsyncClient, *adapters: str) -> httpx.Response:
    return await client.post("/api/etl/adapters", json={"adapters": list(adapters)}, headers=ETL)


async def etl_watchlist(client: httpx.AsyncClient, **params: str) -> httpx.Response:
    return await client.get("/api/etl/watchlist", params=params, headers=ETL)


A_SEARCH_RUN = {
    "run_id": "1",
    "search_id": 1,
    "host": "jobs.lever.co",
    "provider": "serper",
    "kind": "full",
    "requests": 1,
    "pages": 1,
}

ETL_CALLS = [
    ("POST", "/api/etl/adapters", {"adapters": ["greenhouse"]}),
    ("GET", "/api/etl/watchlist", None),
    ("POST", "/api/etl/searches/due", {"batch_id": "1"}),
    ("POST", "/api/etl/searches/failures", {**A_SEARCH_RUN, "error": "Timed out"}),
    ("POST", "/api/etl/searches/results", {**A_SEARCH_RUN, "results": []}),
    ("POST", "/api/etl/boards/snapshots", {"ats": "lever", "ats_board": "acme", "postings": []}),
    (
        "POST",
        "/api/etl/boards/outcomes",
        {
            "pull_id": "1",
            "ats": "lever",
            "ats_board": "acme",
            "outcome": "failed",
            "error": "Timed out",
        },
    ),
    ("GET", "/api/etl/logos/due?ats=lever", None),
    ("POST", "/api/etl/logos/checks", {"ats": "lever", "ats_board": "acme", "image": None}),
]


@pytest.mark.parametrize(("method", "path", "body"), ETL_CALLS)
@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer not-the-credential"},
        {"Authorization": ETL_TOKEN},  # no scheme
        {"Authorization": f"Basic {ETL_TOKEN}"},
    ],
    ids=["missing", "wrong", "no-scheme", "wrong-scheme"],
)
async def test_an_etl_endpoint_rejects_a_request_without_the_service_credential(
    client_without_provider: httpx.AsyncClient,
    method: str,
    path: str,
    body: object,
    headers: dict[str, str],
) -> None:
    response = await client_without_provider.request(method, path, json=body, headers=headers)

    assert response.status_code == 401


@pytest.fixture
async def client_without_credential(settings: Settings) -> AsyncIterator[httpx.AsyncClient]:
    """The API with no service credential configured."""
    unconfigured = settings.model_copy(update={"etl_service_token": None})
    app = create_app(unconfigured, model_lister=FakeModelLister())
    async with LifespanManager(app) as manager:
        transport = httpx.ASGITransport(app=manager.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield client


@pytest.mark.parametrize(("method", "path", "body"), ETL_CALLS)
async def test_without_a_configured_credential_every_etl_request_is_rejected(
    client_without_credential: httpx.AsyncClient, method: str, path: str, body: object
) -> None:
    for headers in [{}, {"Authorization": "Bearer "}, ETL]:
        response = await client_without_credential.request(method, path, json=body, headers=headers)

        assert response.status_code == 401


def test_the_service_credential_is_read_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@localhost/db")
    monkeypatch.setenv("ETL_SERVICE_TOKEN", "from-the-environment")

    token = Settings().etl_service_token
    assert token is not None
    assert token.get_secret_value() == "from-the-environment"


def test_an_empty_service_credential_counts_as_not_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@localhost/db")
    monkeypatch.setenv("ETL_SERVICE_TOKEN", "")

    assert Settings().etl_service_token is None


async def test_the_adapter_report_answers_with_the_supported_atss(
    client_without_provider: httpx.AsyncClient,
) -> None:
    response = await report_adapters(client_without_provider, "greenhouse", "lever", "ashby")

    assert response.status_code == 200
    assert response.json() == {"supported": ["ashby", "greenhouse", "lever"]}


async def test_the_adapter_report_is_idempotent_on_retry(
    client_without_provider: httpx.AsyncClient,
) -> None:
    first = await report_adapters(client_without_provider, "greenhouse", "lever")
    retried = await report_adapters(client_without_provider, "greenhouse", "lever")

    assert first.json() == retried.json() == {"supported": ["greenhouse", "lever"]}


async def test_an_adapter_report_replaces_the_last_one(
    client_without_provider: httpx.AsyncClient,
) -> None:
    await report_adapters(client_without_provider, "greenhouse", "lever")

    response = await report_adapters(client_without_provider, "ashby")

    assert response.json() == {"supported": ["ashby"]}


async def test_an_adapter_report_naming_an_unknown_ats_is_refused_and_changes_nothing(
    client_without_provider: httpx.AsyncClient,
) -> None:
    await report_adapters(client_without_provider, "greenhouse")

    refused = await report_adapters(client_without_provider, "lever", "taleo")

    assert refused.status_code == 422
    assert "taleo" in refused.json()["detail"]
    still_supported = await client_without_provider.post(
        "/api/watchlist", json={"url": "https://job-boards.greenhouse.io/acme"}
    )
    not_supported = await client_without_provider.post(
        "/api/watchlist", json={"url": "https://jobs.lever.co/acme"}
    )
    assert still_supported.status_code == 201
    assert not_supported.status_code == 422
