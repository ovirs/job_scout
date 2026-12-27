"""The First Run Budget: Settings holds one amount in dollars for all First Runs (75 unless the
owner says, it can be turned off), which every First Run call counts toward, on any Provider and in
any month, rather than toward a Monthly Cap. Once it is spent, First Runs' work waits until it is
raised, while ongoing work goes on; work the user starts runs, and does not draw on it."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from board_helpers import board_postings, ingested, pulled
from test_board_checks import (
    NOTHING_STORED,
    Pull,
    board_calls,
    entry,
    found,
    pull,  # noqa: F401  # a fixture
    scoring,
)
from test_costs import called, costs, spent
from test_llm_usage import run_sql
from test_model_prices import UNPRICED, save_price
from test_provider_caps import (
    a_month_passes,
    another_worker,  # noqa: F401  # a fixture
    capped,
    in_a_first_run,
    set_cap,
    spend,
    statuses_stored,
    the_look_every_minute,
)
from test_run_order import (
    NEWER,
    NEWEST,
    OLD,
    api,  # noqa: F401  # a fixture
    board,
    evaluate,
    evaluated,
    queue_automatic,
    statuses,
)
from test_screening import (
    BACKEND,
    STAFF,
    add_google_key,
    noul,
    rules,
    screen_now,
    set_paid_tier,
)
from test_screening_rules import title
from test_waits import NO_CREDIT, fifteen_minutes_pass, waiting

from job_scout import migrations
from job_scout.config import Settings
from job_scout.llm import Failure
from job_scout.llm.fake import NO_DEAL_BREAKERS_JUDGED, FakeLlm, FakeModelLister
from job_scout.llm_runs import domain as llm_runs
from job_scout.runtime import Runtime
from job_scout.screening import domain as screening

RunTasks = Callable[[], Awaitable[None]]

BUDGET = "/api/settings/first-run-budget"


async def set_budget(client: httpx.AsyncClient, budget: float | None) -> httpx.Response:
    return await client.put(BUDGET, json={"budget": budget})


async def budget_of(client: httpx.AsyncClient) -> dict[str, Any]:
    """The First Run Budget as Settings shows it."""
    response = await client.get(BUDGET)
    assert response.status_code == 200, response.text
    read: dict[str, Any] = response.json()
    return read


def first_runs_spend(settings: Settings, cost: float | None, **fields: Any) -> None:
    """A First Run's call made now that cost this much, on Anthropic unless told otherwise."""
    spend(settings, cost, automatic=True, first_run=True, **fields)


async def first_run_board(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    **postings: str,
) -> dict[str, int]:
    """A board of these postings, all brought in by a First Run."""
    ids = await board(api, **postings)
    in_a_first_run(settings, *ids.values())
    return ids


# Settings


async def test_the_budget_is_75_dollars_and_can_be_changed_or_turned_off(
    client: httpx.AsyncClient,
) -> None:
    before = await budget_of(client)
    changed = await set_budget(client, 12.5)
    changed_to = await budget_of(client)
    off = await set_budget(client, None)

    unused = {"spent": spent(0, 0), "reached": False}
    assert before == {"budget": 75, **unused}
    assert (changed.status_code, changed.json()) == (200, {"budget": 12.5, **unused})
    assert changed_to == changed.json()
    assert (off.status_code, off.json()) == (200, {"budget": None, **unused})
    assert await budget_of(client) == off.json()


@pytest.mark.parametrize("budget", [0, -1, 0.001, 10_000_000, "a lot"])
async def test_the_budget_is_a_positive_amount_in_whole_cents(
    client: httpx.AsyncClient, budget: Any
) -> None:
    assert (await set_budget(client, budget)).status_code == 422
    assert (await budget_of(client))["budget"] == 75


async def test_first_runs_calls_on_every_provider_in_every_month_draw_on_it_and_no_others(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    long_ago = datetime.now(UTC) - timedelta(days=100)
    called(settings, long_ago, 1, automatic=True, first_run=True)
    first_runs_spend(settings, 2)
    first_runs_spend(settings, 4, provider="google", step="screening")
    first_runs_spend(settings, None, provider="openai")
    spend(settings, 8)
    spend(settings, 16, automatic=True)

    assert (await budget_of(client))["spent"] == spent(4, 7, 1)


async def test_settings_says_when_it_is_spent(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    first_runs_spend(settings, 74.99)
    before = await budget_of(client)
    first_runs_spend(settings, 0.01)
    reached = await budget_of(client)
    raised = await set_budget(client, 75.01)

    assert (before["reached"], reached["reached"]) == (False, True)
    assert raised.json()["reached"] is False


# Once it is spent


async def test_a_first_runs_work_waits_and_resumes_in_order_once_the_budget_is_raised(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    runtime: Runtime,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
) -> None:
    ids = await first_run_board(api, settings, old=OLD, newest=NEWEST, newer=NEWER)
    first_runs_spend(settings, 75, provider="google")  # whichever Provider it went to
    await queue_automatic(runtime, *ids.values())

    await run_queued_tasks()

    assert evaluated(fake_llm) == []
    assert [await statuses(api, posting_id) for posting_id in ids.values()] == [["waiting"]] * 3
    [wait] = await waiting(api)
    assert (wait["reason"], wait["provider"], wait["model"]) == ("first_run_budget", None, None)
    assert (wait["waiting_postings"], wait["next_try_at"], wait["detail"]) == (3, None, None)
    assert wait["resumes_on"] is None
    assert (await api.post(f"/api/waits/{wait['id']}/try-again")).status_code == 409

    await set_budget(api, 74)  # still spent
    await run_queued_tasks()
    assert evaluated(fake_llm) == []

    await set_budget(api, 80)
    await run_queued_tasks()

    assert evaluated(fake_llm) == ["newest", "newer", "old"]
    assert await waiting(api) == []


async def test_no_new_month_renews_it_but_turning_it_off_resumes_the_work_it_held(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    runtime: Runtime,
    run_queued_tasks: RunTasks,
) -> None:
    ids = await first_run_board(api, settings, posting=NEWEST)
    first_runs_spend(settings, 75)
    await queue_automatic(runtime, ids["posting"])
    await run_queued_tasks()

    a_month_passes(settings)
    await the_look_every_minute(runtime, run_queued_tasks)
    assert await statuses(api, ids["posting"]) == ["waiting"]

    await set_budget(api, None)
    await run_queued_tasks()
    assert await statuses(api, ids["posting"]) == ["done"]


async def test_the_call_that_spends_it_is_the_last_and_draws_on_no_cap(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    runtime: Runtime,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
) -> None:
    ids = await first_run_board(api, settings, old=OLD, newest=NEWEST)
    await set_budget(api, 0.01)  # each call costs $0.0174
    await queue_automatic(runtime, *ids.values())

    await run_queued_tasks()

    assert evaluated(fake_llm) == ["newest"]
    assert await statuses(api, ids["old"]) == ["waiting"]
    assert (await budget_of(api))["spent"] == spent(1, 0.0174)
    assert (await capped(api))["toward_cap"] == spent(0, 0)


async def test_ongoing_work_goes_on_once_it_is_spent(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    runtime: Runtime,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
) -> None:
    ids = await board(api, first_run=NEWEST, ongoing=OLD)
    in_a_first_run(settings, ids["first_run"])
    first_runs_spend(settings, 75)
    await queue_automatic(runtime, *ids.values())

    await run_queued_tasks()

    assert evaluated(fake_llm) == ["ongoing"]
    assert await statuses(api, ids["first_run"]) == ["waiting"]


async def test_with_a_cap_reached_too_each_limit_holds_and_resumes_its_own_work(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    runtime: Runtime,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
) -> None:
    ids = await board(api, first_run=NEWEST, ongoing=OLD)
    in_a_first_run(settings, ids["first_run"])
    first_runs_spend(settings, 75)
    spend(settings, 25)
    await queue_automatic(runtime, *ids.values())
    await run_queued_tasks()
    assert evaluated(fake_llm) == []
    held = {wait["reason"]: wait["waiting_postings"] for wait in await waiting(api)}
    assert held == {"first_run_budget": 1, "monthly_cap": 1}

    await set_budget(api, 100)
    await run_queued_tasks()
    assert evaluated(fake_llm) == ["first_run"]
    assert [wait["reason"] for wait in await waiting(api)] == ["monthly_cap"]

    await set_cap(api, 30)
    await run_queued_tasks()
    assert evaluated(fake_llm) == ["first_run", "ongoing"]
    assert await waiting(api) == []


async def test_work_the_user_starts_on_a_first_runs_posting_runs_and_counts_toward_the_cap(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
) -> None:
    ids = await first_run_board(api, settings, posting=NEWEST)
    first_runs_spend(settings, 75)

    assert (await evaluate(api, ids["posting"])).status_code == 201
    await run_queued_tasks()

    assert evaluated(fake_llm) == ["posting"]
    assert (await budget_of(api))["spent"] == spent(1, 75)
    assert (await capped(api))["toward_cap"] == spent(1, 0.0174)


async def test_a_retry_of_a_failed_call_waits_too_once_it_is_spent(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    runtime: Runtime,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
) -> None:
    ids = await first_run_board(api, settings, posting=NEWEST)
    fake_llm.evaluation.respond_with(Failure("malformed", "Not JSON"), NO_DEAL_BREAKERS_JUDGED)

    async def it_is_spent(_: object) -> None:
        first_runs_spend(settings, 75)

    fake_llm.evaluation.while_answering(it_is_spent)
    await queue_automatic(runtime, ids["posting"])

    await run_queued_tasks()

    assert evaluated(fake_llm) == ["posting"]
    assert await statuses(api, ids["posting"]) == ["waiting"]


async def test_a_posting_it_holds_is_evaluated_now_when_asked(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    runtime: Runtime,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
) -> None:
    ids = await first_run_board(api, settings, posting=NEWEST)
    first_runs_spend(settings, 75)
    await queue_automatic(runtime, ids["posting"])
    await run_queued_tasks()

    asked = await api.post(f"/api/job-postings/{ids['posting']}/evaluate-now")
    await run_queued_tasks()

    assert asked.is_success, asked.text
    assert evaluated(fake_llm) == ["posting"]


async def test_the_call_tried_for_a_refusal_once_it_is_spent_is_of_ongoing_work(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    runtime: Runtime,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
) -> None:
    ids = await board(api, first_run=NEWEST, ongoing=OLD)
    in_a_first_run(settings, ids["first_run"])
    fake_llm.evaluation.respond_with(NO_CREDIT)
    await queue_automatic(runtime, *ids.values())
    await run_queued_tasks()
    assert [wait["reason"] for wait in await waiting(api)] == ["account"]
    first_runs_spend(settings, 75)
    fake_llm.evaluation.respond_with(NO_DEAL_BREAKERS_JUDGED)
    fake_llm.evaluation.calls.clear()

    await fifteen_minutes_pass(settings, runtime)
    await run_queued_tasks()

    assert evaluated(fake_llm) == ["ongoing"]
    assert [(wait["reason"], wait["waiting_postings"]) for wait in await waiting(api)] == [
        ("first_run_budget", 1)
    ]


async def test_work_another_worker_takes_as_it_resumes_still_waits_if_it_is_spent_by_then(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    runtime: Runtime,
    fake_llm: FakeLlm,
    monkeypatch: pytest.MonkeyPatch,
    run_queued_tasks: RunTasks,
    another_worker: tuple[Callable[[], Awaitable[None]], list[asyncio.Future[None]]],  # noqa: F811
) -> None:
    """Runs are put on the queue before the commit that lifts their wait and queues them, so
    another worker may take one before that."""
    takes_it, workers = another_worker
    enqueue = llm_runs._enqueue

    async def then_another_worker_takes_it(*args: Any, **kwargs: Any) -> None:
        if not workers:
            first_runs_spend(settings, 0.01)  # since it was found spent no longer
        await enqueue(*args, **kwargs)
        if not workers:
            await takes_it()

    ids = await first_run_board(api, settings, posting=NEWEST)
    first_runs_spend(settings, 75)
    await queue_automatic(runtime, ids["posting"])
    await run_queued_tasks()
    await set_budget(api, 75.01)

    monkeypatch.setattr(llm_runs, "_enqueue", then_another_worker_takes_it)
    await run_queued_tasks()
    await asyncio.gather(*workers)
    await run_queued_tasks()

    assert len(workers) == 1
    assert evaluated(fake_llm) == []
    assert [(wait["reason"], wait["waiting_postings"]) for wait in await waiting(api)] == [
        ("first_run_budget", 1)
    ]


async def test_a_cost_filled_in_by_a_price_draws_on_it(
    client: httpx.AsyncClient, settings: Settings, fake_lister: FakeModelLister
) -> None:
    fake_lister.listings["openai"] = [UNPRICED]
    await client.put("/api/settings/providers/openai/key", json={"api_key": "sk-openai"})
    on_openai: dict[str, Any] = {"provider": "openai", "model": UNPRICED.id}
    first_runs_spend(
        settings, None, **on_openai, requested_model=UNPRICED.id, input_tokens=1_000_000
    )
    await set_budget(client, 1)
    before = await budget_of(client)

    await save_price(client)

    after = await budget_of(client)
    assert (before["spent"], before["reached"]) == (spent(1, None, 1), False)
    assert (after["spent"]["unknown_cost_calls"], after["reached"]) == (0, True)


# Screening and Discovery's board check


async def test_a_first_runs_screening_waits_while_the_others_go_on_however_many_wait(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    fake_llm: FakeLlm,
    monkeypatch: pytest.MonkeyPatch,
    run_queued_tasks: RunTasks,
) -> None:
    monkeypatch.setattr(screening, "QUEUED_AT_MOST", 2)
    first_runs_spend(settings, 75)
    ids = await first_run_board(api, settings, old=OLD, newer=NEWER, newest=NEWEST)
    await add_google_key(api)
    await rules(api)
    await run_queued_tasks()
    assert fake_llm.decisions.calls == []
    [wait] = await waiting(api)
    # The one there is no room to queue waits too
    assert (wait["reason"], wait["waiting_postings"]) == ("first_run_budget", 3)

    # The two First Runs may have under way are held; the others are counted apart
    run_sql(
        settings, "UPDATE job_postings SET in_first_run = false WHERE id = %(id)s", id=ids["old"]
    )
    await screen_now(settings)
    await run_queued_tasks()

    screened = {name: one["screened_in"] for name, one in (await board_postings(api)).items()}
    assert screened == {"old": True, "newer": None, "newest": None}

    await set_budget(api, None)
    await run_queued_tasks()
    assert all(one["screened_in"] for one in (await board_postings(api)).values())


async def test_postings_beyond_the_queue_count_for_the_wait_that_would_hold_them_alone(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    run_queued_tasks: RunTasks,
) -> None:
    monkeypatch.setattr(screening, "QUEUED_AT_MOST", 1)
    first_runs_spend(settings, 75)
    spend(settings, 25, provider="google")
    ids = await board(api, first_1=OLD, first_2=NEWER, first_3=NEWEST, on_1=OLD, on_2=NEWEST)
    in_a_first_run(settings, *(ids[name] for name in ("first_1", "first_2", "first_3")))
    await add_google_key(api)
    await rules(api)
    await run_queued_tasks()

    held = {wait["reason"]: wait["waiting_postings"] for wait in await waiting(api)}
    assert held == {"first_run_budget": 3, "monthly_cap": 2}


async def test_a_posting_waiting_for_its_evaluation_and_beyond_the_queue_counts_once(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    runtime: Runtime,
    monkeypatch: pytest.MonkeyPatch,
    run_queued_tasks: RunTasks,
) -> None:
    monkeypatch.setattr(screening, "QUEUED_AT_MOST", 1)
    first_runs_spend(settings, 75)
    ids = await first_run_board(api, settings, old=OLD, newest=NEWEST)
    await queue_automatic(runtime, *ids.values())
    await add_google_key(api)
    await rules(api)
    await run_queued_tasks()

    assert [await statuses(api, posting_id) for posting_id in ids.values()] == [["waiting"]] * 2
    assert [wait["waiting_postings"] for wait in await waiting(api)] == [2]


async def test_the_first_request_that_spends_it_leaves_the_focus_check_to_wait(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
) -> None:
    await add_google_key(api)
    await set_paid_tier(api)
    await rules(api, [title(STAFF, focuses=[BACKEND])])
    fake_llm.decisions.respond_with({}, {"focus_1": noul(0.9)})
    first_runs_spend(settings, 74.99996, provider="google")  # the first request costs $0.00004
    spend(settings, 25, provider="google")  # the cap, reached, does not hold it
    await ingested(api, pulled("p1", title=STAFF))
    in_a_first_run(settings, (await board_postings(api))["p1"]["id"])

    await run_queued_tasks()
    await screen_now(settings)
    await run_queued_tasks()

    assert len(fake_llm.decisions.calls) == 1
    assert [wait["reason"] for wait in await waiting(api)] == ["first_run_budget"]

    await set_budget(api, 80)
    await run_queued_tasks()
    assert [list(call.questions) for call in fake_llm.decisions.calls[1:]] == [["focus_1"]]
    assert (await board_postings(api))["p1"]["screened_in"] is True


async def test_a_board_found_in_a_first_run_is_not_checked_once_it_is_spent_until_raised(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    fake_llm: FakeLlm,
    pull: Pull,  # noqa: F811
) -> None:
    await add_google_key(api)
    await found(api, "first-run", "ongoing")
    run_sql(
        settings, "UPDATE watchlist_entries SET in_first_run = false WHERE ats_board = 'ongoing'"
    )
    first_runs_spend(settings, 75)
    scoring(fake_llm.decisions, 0.1, 0.1)

    assert await pull(ats_board="first-run") == {"board": "undecided", **NOTHING_STORED}
    assert (await pull(ats_board="ongoing"))["board"] == "ingested"

    assert len(board_calls(fake_llm.decisions)) == 1
    assert (await entry(api, "first-run"))["last_pull_error"] == (
        "First Runs used up the First Run Budget: raise it in Settings to have this board"
        " checked on its next pull"
    )

    await set_budget(api, 80)
    assert (await pull(ats_board="first-run"))["board"] == "ingested"


# Costs


async def test_the_costs_page_has_what_is_spent_of_it_in_all_whatever_the_month(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    called(settings, "2026-05-31T10:00Z", 1, automatic=True, first_run=True)
    called(settings, "2026-06-01T10:00Z", 2, provider="google", automatic=True, first_run=True)
    called(settings, "2026-06-02T10:00Z", 4)
    await set_budget(client, 2.5)

    june = await costs(client, "2026-06-01")

    assert june["first_run_budget"] == {"budget": 2.5, "spent": spent(2, 3), "reached": True}
    assert (await costs(client))["first_run_budget"] == june["first_run_budget"]


# Going back


async def test_going_back_to_before_the_budget_resumes_the_work_it_held(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    runtime: Runtime,
    run_queued_tasks: RunTasks,
) -> None:
    ids = await first_run_board(api, settings, posting=NEWEST)
    first_runs_spend(settings, 75)
    await queue_automatic(runtime, ids["posting"])
    await run_queued_tasks()
    assert await statuses(api, ids["posting"]) == ["waiting"]

    migrations.downgrade(settings.database_url, "0040")
    assert statuses_stored(settings) == ["queued"]
    migrations.upgrade(settings.database_url)
    assert await waiting(api) == []
