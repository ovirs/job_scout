"""What the app spent on one Job Posting: every recorded call about it under its step, the calls
that read the Clipping it was confirmed from included, with subtotals and a total."""

import uuid
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import psycopg
import pytest
from board_helpers import board_postings, ingested, pulled
from clipping_helpers import ENVELOPE, PASTED_TEXT, an_extraction, submit_and_extract
from test_applications import delete
from test_costs import NOTHING, called, spent
from test_cover_letter_drafts import generated_application
from test_etl_api import report_adapters
from test_evaluations import write_career_profile
from test_llm_usage import call_fields
from test_screening import (
    api,  # noqa: F401  # a fixture
    fake_decisions,  # noqa: F401  # a fixture
)
from test_watchlist import watched

from job_scout.config import Settings
from job_scout.llm import Failure
from job_scout.llm.fake import FakeLlm

RunTasks = Callable[[], Awaitable[None]]

# What each of the fake LLM's calls costs on Claude Opus 5.5
A_CALL = 0.0174


async def posting_costs(client: httpx.AsyncClient, posting_id: int) -> dict[str, Any]:
    response = await client.get(f"/api/job-postings/{posting_id}/costs")
    assert response.status_code == 200, response.text
    found: dict[str, Any] = response.json()
    return found


def step_of(costs: dict[str, Any], step: str) -> dict[str, Any]:
    found: dict[str, Any] = next(each for each in costs["steps"] if each["step"] == step)
    return found


def outcomes(costs: dict[str, Any], step: str) -> list[str]:
    return [call["outcome"] for call in step_of(costs, step)["calls"]]


@pytest.fixture
async def posting_id(client: httpx.AsyncClient) -> int:
    """A Pipeline posting nothing was spent on yet."""
    await report_adapters(client, "lever")
    await watched(client, "https://jobs.lever.co/acme")
    await ingested(client, pulled("p1"))
    found: int = (await board_postings(client))["p1"]["id"]
    return found


async def confirm(client: httpx.AsyncClient, clipping_id: int) -> int:
    confirmed = await client.post(f"/api/clippings/{clipping_id}/confirm", json=ENVELOPE)
    assert confirmed.status_code == 201, confirmed.text
    found: int = confirmed.json()["id"]
    return found


# The calls, their steps and their sums


async def test_each_call_is_under_its_step_newest_first_with_subtotals_and_a_total(
    client: httpx.AsyncClient, settings: Settings, posting_id: int
) -> None:
    def spend(at: str, cost: float | None, step: str, **fields: Any) -> None:
        called(settings, at, cost, step=step, job_posting_id=posting_id, **fields)

    # Recorded in another order than they were made
    spend("2026-06-05T10:00Z", 0.4, "cover_letter", provider="openai", model="gpt", effort="low")
    spend("2026-06-03T10:00Z", 0.2, "evaluation", outcome="malformed", effort="medium")
    spend("2026-06-04T10:00Z", 0.1, "evaluation")
    spend("2026-06-01T10:00Z", 0, "screening", provider="google", automatic=True)
    spend("2026-06-01T10:01Z", 0, "screening", provider="google", automatic=True)
    spend("2026-06-02T10:00Z", None, "extraction", automatic=True, first_run=True)
    spend("2026-06-02T11:00Z", 0.03, "extraction", automatic=True)

    found = await posting_costs(client, posting_id)

    assert found["total"] == spent(7, 0.73, unknown=1)
    assert [(each["step"], each["subtotal"]) for each in found["steps"]] == [
        ("screening", spent(2, 0)),
        ("extraction", spent(2, 0.03, unknown=1)),
        ("evaluation", spent(2, 0.3)),
        ("cover_letter", spent(1, 0.4)),
    ]
    evaluation = step_of(found, "evaluation")["calls"]
    for call in evaluation:
        del call["id"]
    assert evaluation == [
        {
            "called_at": "2026-06-04T10:00:00Z",
            "provider": "anthropic",
            "model": "a-model",
            "effort": None,
            "outcome": "ok",
            "cost": 0.1,
        },
        {
            "called_at": "2026-06-03T10:00:00Z",
            "provider": "anthropic",
            "model": "a-model",
            "effort": "medium",
            "outcome": "malformed",
            "cost": 0.2,
        },
    ]
    assert [call["cost"] for call in step_of(found, "extraction")["calls"]] == [0.03, None]


async def test_a_step_whose_every_cost_is_unknown_has_no_sum_and_not_zero(
    client: httpx.AsyncClient, settings: Settings, posting_id: int
) -> None:
    called(settings, "2026-06-03T10:00Z", None, job_posting_id=posting_id)

    found = await posting_costs(client, posting_id)

    assert found["total"] == found["steps"][0]["subtotal"] == spent(1, None, unknown=1)


async def test_a_posting_with_no_recorded_calls_has_no_steps(
    client: httpx.AsyncClient, settings: Settings, posting_id: int
) -> None:
    called(settings, "2026-06-03T10:00Z", 1, job_posting_id=posting_id + 1)  # another posting's
    called(settings, "2026-06-03T10:00Z", 1, step="extraction")  # an earlier Clipping's
    called(settings, "2026-06-03T10:00Z", 1, step="extraction", clipping_id=posting_id)

    assert await posting_costs(client, posting_id) == {"total": NOTHING, "steps": []}


async def test_a_pipeline_postings_work_is_all_counted(
    api: httpx.AsyncClient,  # noqa: F811
    run_queued_tasks: RunTasks,
) -> None:
    await write_career_profile(api)
    await ingested(api, pulled("p1"))
    await run_queued_tasks()

    found = await posting_costs(api, (await board_postings(api))["p1"]["id"])

    assert [each["step"] for each in found["steps"]] == ["screening", "extraction", "evaluation"]
    # Google's free tier costs nothing, which is known
    assert step_of(found, "screening")["subtotal"]["cost"] == 0
    assert found["total"]["cost"] == 2 * A_CALL


# Whose posting, and whose calls


async def test_a_posting_that_does_not_exist_or_is_another_owners_is_not_found(
    client: httpx.AsyncClient, settings: Settings, posting_id: int
) -> None:
    called(settings, "2026-06-03T10:00Z", 1, job_posting_id=posting_id)
    with psycopg.connect(settings.database_url) as conn:
        conn.execute("UPDATE job_postings SET owner_id = %s", (uuid.uuid4(),))

    for each in (posting_id, posting_id + 1):
        response = await client.get(f"/api/job-postings/{each}/costs")
        assert response.status_code == 404
        assert response.json() == {"detail": "No such Job Posting"}


async def test_only_the_owners_calls_count(
    client: httpx.AsyncClient, settings: Settings, posting_id: int
) -> None:
    called(settings, "2026-06-03T10:00Z", 1, job_posting_id=posting_id)
    called(settings, "2026-06-03T10:00Z", 2, job_posting_id=posting_id, owner_id=uuid.uuid4())

    assert (await posting_costs(client, posting_id))["total"] == spent(1, 1)


# A Manual Entry's Clipping


async def test_a_manual_entry_counts_the_calls_that_read_its_clipping_before_a_retry_too(
    client: httpx.AsyncClient, settings: Settings, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    fake_llm.manual_entry_extraction.respond_with(Failure("refusal", "The model declined"))
    clipping = await submit_and_extract(client, run_queued_tasks)
    assert clipping["status"] == "failed"
    fake_llm.manual_entry_extraction.respond_with(an_extraction())
    await client.post(f"/api/clippings/{clipping['id']}/retry")
    await run_queued_tasks()
    entry = await confirm(client, clipping["id"])

    found = await posting_costs(client, entry)

    assert found["total"] == spent(4, 4 * A_CALL)
    assert outcomes(found, "extraction") == ["ok", "refusal", "refusal", "refusal"]
    # The calls are still about no posting
    assert set(call_fields(settings, "job_posting_id", "clipping_id")) == {(None, clipping["id"])}


async def test_clippings_read_at_the_same_time_each_keep_their_own_calls(
    client: httpx.AsyncClient, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    ids = [
        (await client.post("/api/clippings", json={"pasted_text": PASTED_TEXT})).json()["id"]
        for _ in range(3)
    ]
    # The first one's first try fails, with the others waiting their turn
    fake_llm.manual_entry_extraction.respond_with(
        Failure("malformed", "Not the expected shape"), an_extraction()
    )
    await run_queued_tasks()
    first, second = [await confirm(client, clipping_id) for clipping_id in ids[:2]]
    abandoned = await client.post(f"/api/clippings/{ids[2]}/abandon")
    assert abandoned.is_success, abandoned.text

    # The abandoned one's calls are on neither
    assert outcomes(await posting_costs(client, first), "extraction") == ["ok", "malformed"]
    assert outcomes(await posting_costs(client, second), "extraction") == ["ok"]


# A Cover Letter


async def test_a_cover_letters_calls_still_count_after_its_application_is_deleted(
    client: httpx.AsyncClient, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    application = await generated_application(client, fake_llm, run_queued_tasks, "Generated.")
    posting_id = application["job_posting_id"]
    before = await posting_costs(client, posting_id)
    assert step_of(before, "cover_letter")["subtotal"] == spent(1, A_CALL)

    assert (await delete(client, application["id"])).status_code == 204

    assert await posting_costs(client, posting_id) == before
