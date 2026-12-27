"""Evaluate now: a posting whose automatic work waits, for a Monthly Cap here, can be evaluated
without waiting, whichever step waits; through the webapp's HTTP API against a real Postgres."""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import psycopg
import pytest
from board_helpers import ingested, pulled
from test_costs import spent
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
from test_provider_caps import capped, set_cap, spend
from test_run_choices import SONNET_HIGH
from test_screening import BACKEND, DATA, STAFF, noul, rules, screen_now, set_paid_tier
from test_screening_rules import title

from job_scout.config import Settings
from job_scout.llm.decisions import DecisionRequest
from job_scout.llm.fake import OPUS, FakeLlm, FakeModelLister
from job_scout.pipeline_extraction import routes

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


async def held(
    client: httpx.AsyncClient,
    settings: Settings,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
    step: str,
) -> dict[str, Any]:
    """A posting screened in whose extraction, or Evaluation, Anthropic's cap holds."""

    async def the_cap_is_reached(_: object) -> None:
        spend(settings, 25)

    if step == "evaluation":
        fake_llm.pipeline_extraction.while_answering(the_cap_is_reached)
    else:
        spend(settings, 25)
    one = await pulled_in(client, run_queued_tasks)
    assert one["waits_for"] == step
    return one


@pytest.mark.parametrize("step", ["extraction", "evaluation"])
async def test_held_work_the_user_acting_on_the_posting_ended_waits_for_nothing(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
    step: str,
) -> None:
    one = await held(api, settings, fake_llm, run_queued_tasks, step)

    await triage(api, one["id"], "maybe")

    assert (await posting(api, "p1"))["waits_for"] is None


@pytest.mark.parametrize("step", ["extraction", "evaluation"])
async def test_held_work_a_new_screening_ended_waits_for_nothing_or_for_that_screening(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
    step: str,
) -> None:
    await held(api, settings, fake_llm, run_queued_tasks, step)

    # New Screening Rules withdraw its Screening, and Google's cap holds the next one
    await set_cap(api, 0.01, "google")
    spend(settings, 1, provider="google")
    await rules(api, locations=["remote in Canada"])
    await run_queued_tasks()
    assert (await posting(api, "p1"))["waits_for"] == "screening"

    fake_llm.decisions.decide_with(screen_out(DATA))
    await set_cap(api, None, "google")
    await run_queued_tasks()
    out = await posting(api, "p1")
    assert (out["screened_in"], out["waits_for"]) == (False, None)


async def test_an_evaluation_held_for_an_earlier_text_gives_way_to_the_new_texts_work(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
) -> None:
    await held(api, settings, fake_llm, run_queued_tasks, "evaluation")

    await ingested(api, pulled("p1", description="Quite another description."))
    await run_queued_tasks()
    assert (await posting(api, "p1"))["waits_for"] == "extraction"

    fake_llm.decisions.decide_with(screen_out(DATA))
    await ingested(api, pulled("p1", description="And another."))
    await run_queued_tasks()
    assert (await posting(api, "p1"))["waits_for"] is None


async def test_a_focus_check_the_cap_holds_waits_and_the_posting_is_evaluated_now(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
) -> None:
    await rules(api, [title(STAFF, focuses=[BACKEND])])
    fake_llm.decisions.respond_with({}, {"focus_1": noul(0.9)})

    async def the_cap_is_reached(_: object) -> None:
        spend(settings, 25, provider="google")

    fake_llm.decisions.while_answering(the_cap_is_reached)

    # The cap is reached between the two requests: the second is not made
    await ingested(api, pulled("p1", title=STAFF))
    await run_queued_tasks()
    await screen_now(settings)
    await run_queued_tasks()
    assert len(fake_llm.decisions.calls) == 1
    one = await posting(api, "p1")
    assert (one["focus_check_due"], one["waits_for"]) == (True, "screening")

    assert (await evaluate_now(api, one["id"])).json()["waits_for"] is None
    await run_queued_tasks()
    assert evaluated(fake_llm) == [STAFF]

    # Once the cap is off, the Focuses are asked, alone
    await set_cap(api, None, "google")
    await run_queued_tasks()
    assert [list(call.questions) for call in fake_llm.decisions.calls[1:]] == [["focus_1"]]
    assert (await posting(api, "p1"))["screened_in"] is True


async def test_the_first_request_that_reaches_the_cap_leaves_the_focus_check_to_wait(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
) -> None:
    await set_paid_tier(api)
    await rules(api, [title(STAFF, focuses=[BACKEND])])
    fake_llm.decisions.respond_with({}, {"focus_1": noul(0.9)})
    spend(settings, 24.99996, provider="google")  # the first request costs $0.00004

    await ingested(api, pulled("p1", title=STAFF))
    await run_queued_tasks()
    await screen_now(settings)
    await run_queued_tasks()

    assert len(fake_llm.decisions.calls) == 1
    assert (await capped(api, "google"))["toward_cap"] == spent(2, 25)
    assert (await posting(api, "p1"))["waits_for"] == "screening"

    await set_cap(api, 30, "google")
    await run_queued_tasks()
    assert [list(call.questions) for call in fake_llm.decisions.calls[1:]] == [["focus_1"]]
    assert (await capped(api, "google"))["toward_cap"] == spent(3, 25.00004)


async def test_a_first_request_counts_for_other_screenings_while_its_focus_check_is_under_way(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
) -> None:
    await set_paid_tier(api)
    await rules(api, [title(STAFF, focuses=[BACKEND])])
    fake_llm.decisions.decide_with(lambda _: {})
    spend(settings, 24.99992, provider="google")  # each first request costs $0.00004
    asking, go_on = asyncio.Event(), asyncio.Event()

    async def the_first_focus_check_takes_long(request: DecisionRequest) -> None:
        if "focus_1" in request.questions and not asking.is_set():
            asking.set()
            await asyncio.wait_for(go_on.wait(), timeout=20)

    fake_llm.decisions.while_answering(the_first_focus_check_takes_long)
    await ingested(api, pulled("p1", title=STAFF), pulled("p2", title=STAFF))
    await screen_now(settings)
    one_worker = asyncio.ensure_future(run_queued_tasks())
    await asyncio.wait_for(asking.wait(), timeout=20)

    # Another worker screens the other posting, whose first request brings the month to the cap
    await run_queued_tasks()
    assert (await capped(api, "google"))["toward_cap"] == spent(3, 25)
    go_on.set()
    await one_worker

    assert [list(call.questions) for call in fake_llm.decisions.calls].count(["focus_1"]) == 1
    assert (await capped(api, "google"))["toward_cap"] == spent(4, 25.00004)
    await screen_now(settings)
    await run_queued_tasks()
    assert len(fake_llm.decisions.calls) == 3
    waits_for = [(await posting(api, each))["waits_for"] for each in ("p1", "p2")]
    assert waits_for.count("screening") == 1


@pytest.mark.parametrize("path", ["evaluate-now", "evaluate-anyway"])
async def test_asked_while_the_worker_moves_the_held_run_the_posting_is_still_evaluated(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
    path: str,
) -> None:
    one = await held(api, settings, fake_llm, run_queued_tasks, "evaluation")

    with psycopg.connect(settings.database_url) as worker:
        worker.execute("SELECT 1 FROM evaluations FOR UPDATE")
        asking = asyncio.create_task(api.post(f"/api/job-postings/{one['id']}/{path}"))
        await asyncio.sleep(0.3)
        assert not asking.done()
    assert (await asking).status_code == 200
    await run_queued_tasks()

    assert evaluated(fake_llm) == [DATA]


async def test_asked_while_the_held_run_stays_locked_it_is_refused_and_changes_nothing(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    fake_llm: FakeLlm,
    monkeypatch: pytest.MonkeyPatch,
    run_queued_tasks: RunTasks,
) -> None:
    monkeypatch.setattr(routes, "BUSY_TRIES", 2)
    one = await held(api, settings, fake_llm, run_queued_tasks, "evaluation")

    with psycopg.connect(settings.database_url) as worker:
        worker.execute("SELECT 1 FROM evaluations FOR UPDATE")
        refused = await evaluate_now(api, one["id"])

    assert refused.status_code == 409
    assert refused.json()["detail"] == "The posting's work is being moved right now. Try again."
    assert (await posting(api, "p1"))["waits_for"] == "evaluation"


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
