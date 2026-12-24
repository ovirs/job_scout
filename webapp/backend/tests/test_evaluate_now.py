"""Evaluate now: a posting whose automatic work waits, for a Monthly Cap here, can be evaluated
without waiting, whichever step waits; through the webapp's HTTP API against a real Postgres."""

from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import pytest
from board_helpers import ingested, pulled
from test_models import SONNET
from test_pipeline_extraction import (
    api,  # noqa: F401  # a fixture
    calls,
    evaluated,
    evaluations,
    extracted,
    listed,
    posting,
    screen_out,
    triage,
)
from test_provider_caps import set_cap, spend
from test_run_choices import SONNET_HIGH
from test_screening import DATA

from job_scout.config import Settings
from job_scout.llm.fake import OPUS, FakeLlm, FakeModelLister

RunTasks = Callable[[], Awaitable[None]]


async def evaluate_now(
    client: httpx.AsyncClient, posting_id: int, body: dict[str, Any] | None = None
) -> httpx.Response:
    return await client.post(f"/api/job-postings/{posting_id}/evaluate-now", json=body)


@pytest.fixture
def at_the_cap(settings: Settings) -> None:
    """Google and Anthropic have each cost this month's cap."""
    for provider in ("google", "anthropic"):
        spend(settings, 25, provider=provider)


async def pulled_in(client: httpx.AsyncClient, run_queued_tasks: RunTasks) -> dict[str, Any]:
    """A posting pulled, once its automatic work ran as far as it goes."""
    await ingested(client, pulled("p1"))
    await run_queued_tasks()
    return await posting(client, "p1")


async def test_a_posting_waiting_for_its_screening_is_extracted_and_evaluated_now(
    api: httpx.AsyncClient,  # noqa: F811
    at_the_cap: None,
    settings: Settings,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
) -> None:
    one = await pulled_in(api, run_queued_tasks)
    assert one["waits_for"] == "screening"

    asked = await evaluate_now(api, one["id"])
    assert (asked.status_code, asked.json()["waits_for"]) == (200, None)
    await run_queued_tasks()

    assert extracted(fake_llm) == evaluated(fake_llm) == [DATA]
    assert calls(settings, "evaluation")[-1]["automatic"] is False
    after = await posting(api, "p1")
    assert (after["screened_in"], after["evaluate_anyway"]) == (None, False)
    assert (after["evaluation_status"], after["waits_for"]) == ("done", None)
    assert await listed(api, "inbox") == [DATA]


async def test_the_screening_still_to_come_decides_on_its_list(
    api: httpx.AsyncClient,  # noqa: F811
    at_the_cap: None,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
) -> None:
    fake_llm.decisions.decide_with(screen_out(DATA))
    one = await pulled_in(api, run_queued_tasks)
    await evaluate_now(api, one["id"])
    await run_queued_tasks()

    await set_cap(api, None, "google")
    await run_queued_tasks()

    assert await listed(api, "inbox") == []
    assert await listed(api, "screened-out") == [DATA]


async def test_a_posting_whose_extraction_waits_is_extracted_and_evaluated_now_and_only_once(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
) -> None:
    spend(settings, 25)
    one = await pulled_in(api, run_queued_tasks)
    assert (one["screened_in"], one["waits_for"]) == (True, "extraction")

    for _ in range(2):
        assert (await evaluate_now(api, one["id"])).status_code == 200
    await run_queued_tasks()
    await set_cap(api, None)
    await run_queued_tasks()

    assert extracted(fake_llm) == evaluated(fake_llm) == [DATA]
    assert (await posting(api, "p1"))["waits_for"] is None


async def test_a_posting_whose_evaluation_waits_is_evaluated_now_on_the_model_chosen(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    fake_llm: FakeLlm,
    fake_lister: FakeModelLister,
    run_queued_tasks: RunTasks,
) -> None:
    async def the_cap_is_reached(_: object) -> None:
        spend(settings, 25)

    fake_llm.pipeline_extraction.while_answering(the_cap_is_reached)
    one = await pulled_in(api, run_queued_tasks)
    assert (one["evaluation_status"], one["waits_for"]) == ("waiting", "evaluation")
    fake_lister.listings["anthropic"] = [OPUS, SONNET]
    (await api.post("/api/settings/models/refresh")).raise_for_status()

    asked = await evaluate_now(api, one["id"], {"model_choice": SONNET_HIGH})
    assert asked.status_code == 200, asked.text
    await run_queued_tasks()

    assert len(extracted(fake_llm)) == 1
    assert evaluated(fake_llm) == [DATA]
    done, waited = await evaluations(api, one["id"])
    assert (done["status"], done["model_choice"], waited["status"]) == (
        "done",
        SONNET_HIGH,
        "skipped",
    )


async def test_a_posting_nothing_more_is_due_for_waits_for_nothing(
    api: httpx.AsyncClient,  # noqa: F811
    at_the_cap: None,
    run_queued_tasks: RunTasks,
) -> None:
    await ingested(api, pulled("acted-on"), pulled("closed"), pulled("waits"))
    await run_queued_tasks()

    await triage(api, (await posting(api, "acted-on"))["id"], "maybe")
    await ingested(api, pulled("acted-on"), pulled("waits"))

    found = {name: (await posting(api, name)) for name in ("acted-on", "closed", "waits")}
    assert found["closed"]["closed_at"] is not None
    assert {name: one["waits_for"] for name, one in found.items()} == {
        "acted-on": None,
        "closed": None,
        "waits": "screening",
    }


async def test_with_no_google_key_a_posting_waits_for_the_key_and_not_for_a_limit(
    api: httpx.AsyncClient,  # noqa: F811
    at_the_cap: None,
    run_queued_tasks: RunTasks,
) -> None:
    await pulled_in(api, run_queued_tasks)

    assert (await api.delete("/api/settings/providers/google/key")).status_code == 204

    assert (await posting(api, "p1"))["waits_for"] is None


async def test_only_a_posting_there_is_can_be_evaluated_now(
    api: httpx.AsyncClient,  # noqa: F811
) -> None:
    assert (await evaluate_now(api, 404)).status_code == 404
