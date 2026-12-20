"""`report_adapters`, DAG 1's first task: the ETL reports its adapters to the webapp."""

import httpx2
import pytest
from conftest import Etl
from pydantic import SecretStr

from job_scout_etl import tasks
from job_scout_etl.webapp_api import ATTEMPTS, WebappRefused

GREENHOUSE_BOARD = "https://job-boards.greenhouse.io/acme"


async def watch(user: httpx2.AsyncClient, url: str) -> httpx2.Response:
    return await user.post("/api/watchlist", json={"url": url})


async def test_the_etl_reports_that_it_ships_no_adapters_yet(
    etl: Etl, user: httpx2.AsyncClient
) -> None:
    before = await watch(user, GREENHOUSE_BOARD)
    assert "have not reported" in before.json()["detail"]

    supported = await tasks.report_adapters(etl.settings, transport=etl.transport)

    assert supported == []
    after = await watch(user, GREENHOUSE_BOARD)
    assert after.status_code == 422
    assert after.json()["detail"].startswith("Greenhouse boards are not supported yet")
    assert after.json()["detail"].endswith("Supported: none.")


@pytest.mark.parametrize(
    "failure",
    [
        503,
        502,
        429,
        httpx2.ConnectError("Connection refused"),
        httpx2.ReadTimeout("Timed out"),  # after the webapp applied the call
    ],
    ids=["503", "502", "429", "connection-refused", "answer-lost"],
)
async def test_a_call_the_webapp_could_not_answer_is_retried(
    etl: Etl, user: httpx2.AsyncClient, failure: int | httpx2.TransportError
) -> None:
    etl.webapp.fail_next(failure)

    supported = await tasks.report_adapters(etl.settings, transport=etl.transport)

    assert supported == []
    assert len(etl.webapp.requests) == 2
    after = await watch(user, GREENHOUSE_BOARD)
    assert after.json()["detail"].endswith("Supported: none.")


async def test_the_etl_gives_up_on_a_call_after_its_last_attempt(etl: Etl) -> None:
    etl.webapp.fail_next(*[503] * ATTEMPTS)

    with pytest.raises(WebappRefused) as refused:
        await tasks.report_adapters(etl.settings, transport=etl.transport)

    assert refused.value.status_code == 503
    assert len(etl.webapp.requests) == ATTEMPTS


async def test_the_etl_gives_up_on_a_lost_connection_after_its_last_attempt(etl: Etl) -> None:
    etl.webapp.fail_next(*[httpx2.ConnectError("Connection refused")] * ATTEMPTS)

    with pytest.raises(httpx2.ConnectError):
        await tasks.report_adapters(etl.settings, transport=etl.transport)

    assert len(etl.webapp.requests) == ATTEMPTS


async def test_a_call_the_webapp_refused_is_not_retried(etl: Etl, user: httpx2.AsyncClient) -> None:
    wrong = etl.settings.model_copy(update={"etl_service_token": SecretStr("not-the-credential")})

    with pytest.raises(WebappRefused) as refused:
        await tasks.report_adapters(wrong, transport=etl.transport)

    assert refused.value.status_code == 401
    assert len(etl.webapp.requests) == 1
    after = await watch(user, GREENHOUSE_BOARD)
    assert "have not reported" in after.json()["detail"]


async def test_every_call_presents_the_service_credential(etl: Etl) -> None:
    await tasks.report_adapters(etl.settings, transport=etl.transport)

    assert [request.headers["Authorization"] for request in etl.webapp.requests] == [
        f"Bearer {etl.settings.etl_service_token.get_secret_value()}"
    ]


async def test_an_error_answer_retrying_cannot_fix_is_not_retried(etl: Etl) -> None:
    etl.webapp.fail_next(501)

    with pytest.raises(WebappRefused) as refused:
        await tasks.report_adapters(etl.settings, transport=etl.transport)

    assert refused.value.status_code == 501
    assert len(etl.webapp.requests) == 1
