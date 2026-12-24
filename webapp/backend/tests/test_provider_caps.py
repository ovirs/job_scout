"""Monthly Caps on the LLM Providers: Settings holds a cap in dollars per Provider (25 unless
the owner says, each can be turned off), which counts the calendar month in UTC and every call
but a First Run's. At the cap, automatic work on that Provider waits, until the month ends or the
cap is raised; work the user starts runs, and counts. `test_evaluate_now` covers evaluating a
waiting posting now."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import psycopg
import pytest
from board_helpers import board_postings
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
from test_model_prices import UNPRICED, queue_automatic_on, save_price
from test_monthly_caps import next_month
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
from test_screening import add_google_key, rules, screen_now
from test_waits import NO_CREDIT, fifteen_minutes_pass, refused, tries_come_due, waiting
from test_waits import the_look_every_minute as the_tries

from job_scout import migrations, queue
from job_scout.config import Settings
from job_scout.llm import Failure
from job_scout.llm.fake import NO_DEAL_BREAKERS_JUDGED, FakeLlm, FakeModelLister
from job_scout.llm_runs import domain as llm_runs
from job_scout.llm_usage import domain as llm_usage
from job_scout.runtime import Runtime
from job_scout.screening import domain as screening

RunTasks = Callable[[], Awaitable[None]]


async def set_cap(
    client: httpx.AsyncClient, cap: float | None, provider: str = "anthropic"
) -> httpx.Response:
    return await client.put(
        f"/api/settings/providers/{provider}/monthly-cap", json={"monthly_cap": cap}
    )


async def capped(client: httpx.AsyncClient, provider: str = "anthropic") -> dict[str, Any]:
    """The Provider as Settings shows it, less its key."""
    response = await client.get("/api/settings/providers")
    assert response.status_code == 200, response.text
    (one,) = [each for each in response.json() if each["provider"] == provider]
    return {name: one[name] for name in ("monthly_cap", "toward_cap", "cap_resumes_on")}


def spend(settings: Settings, cost: float | None, **fields: Any) -> None:
    """A call made now that cost this much: one the user started on Anthropic, unless told
    otherwise."""
    called(settings, datetime.now(UTC), cost, **fields)


def a_month_passes(settings: Settings) -> None:
    """Every call so far was made 32 days earlier: always in an earlier month."""
    run_sql(settings, "UPDATE llm_calls SET called_at = called_at - interval '32 days'")


async def the_look_every_minute(runtime: Runtime, run_queued_tasks: RunTasks) -> None:
    await queue.look_soon(runtime.task_queue, queue.CAPPED_WORK_TASK)
    await run_queued_tasks()


def first_of_next_month() -> str:
    return next_month(datetime.now(UTC).date()).isoformat()


# Settings


async def test_each_provider_has_a_cap_of_25_dollars_which_can_be_changed_or_turned_off(
    client: httpx.AsyncClient,
) -> None:
    before = [await capped(client, name) for name in ("anthropic", "openai", "google")]

    changed = await set_cap(client, 12.5, "openai")
    off = await set_cap(client, None, "google")

    unused = {"toward_cap": spent(0, 0), "cap_resumes_on": None}
    assert before == [{"monthly_cap": 25, **unused}] * 3
    assert (changed.status_code, changed.json()["monthly_cap"]) == (200, 12.5)
    assert (off.status_code, off.json()["monthly_cap"]) == (200, None)
    assert [
        (await capped(client, name))["monthly_cap"] for name in ("anthropic", "openai", "google")
    ] == [25, 12.5, None]


@pytest.mark.parametrize("cap", [0, -1, 0.001, 10_000_000, "a lot"])
async def test_a_cap_is_a_positive_amount_in_whole_cents(
    client: httpx.AsyncClient, cap: Any
) -> None:
    assert (await set_cap(client, cap)).status_code == 422
    assert (await capped(client))["monthly_cap"] == 25


async def test_the_month_in_utc_and_every_call_but_a_first_runs_count_toward_the_cap(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    month = datetime.now(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    called(settings, month - timedelta(microseconds=1), 1)
    called(settings, month, 2)
    spend(settings, 4, automatic=True)
    spend(settings, 8, automatic=True, first_run=True)
    spend(settings, 16, provider="openai")
    spend(settings, None)

    assert (await capped(client))["toward_cap"] == spent(3, 6, 1)
    assert (await capped(client, "openai"))["toward_cap"] == spent(1, 16)


async def test_settings_says_when_a_cap_reached_ends(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    spend(settings, 24.99)
    before = await capped(client)
    spend(settings, 0.01)
    reached = await capped(client)
    await set_cap(client, 25.01)

    assert before["cap_resumes_on"] is None
    assert reached["cap_resumes_on"] == first_of_next_month()
    assert (await capped(client))["cap_resumes_on"] is None


# At the cap


async def test_at_the_cap_automatic_work_waits_and_resumes_in_order_once_the_cap_is_raised(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    runtime: Runtime,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
) -> None:
    ids = await board(api, old=OLD, newest=NEWEST, newer=NEWER)
    spend(settings, 25)
    await queue_automatic(runtime, *ids.values())

    await run_queued_tasks()

    assert evaluated(fake_llm) == []
    assert [await statuses(api, posting_id) for posting_id in ids.values()] == [["waiting"]] * 3
    [wait] = await waiting(api)
    assert (wait["reason"], wait["provider"], wait["model"]) == ("monthly_cap", "anthropic", None)
    assert (wait["waiting_postings"], wait["next_try_at"], wait["detail"]) == (3, None, None)
    assert wait["resumes_on"] == first_of_next_month()
    assert (await api.post(f"/api/waits/{wait['id']}/try-again")).status_code == 409

    await set_cap(api, 24)  # still reached
    await run_queued_tasks()
    assert evaluated(fake_llm) == []

    await set_cap(api, 30)
    await run_queued_tasks()

    assert evaluated(fake_llm) == ["newest", "newer", "old"]
    assert await waiting(api) == []


async def test_turning_the_cap_off_resumes_the_work_it_held(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    runtime: Runtime,
    run_queued_tasks: RunTasks,
) -> None:
    ids = await board(api, posting=NEWEST)
    spend(settings, 40)
    await queue_automatic(runtime, ids["posting"])
    await run_queued_tasks()
    assert await statuses(api, ids["posting"]) == ["waiting"]

    await set_cap(api, None)
    await run_queued_tasks()

    assert await statuses(api, ids["posting"]) == ["done"]


async def test_work_held_by_the_cap_resumes_when_the_next_month_begins(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    runtime: Runtime,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
) -> None:
    ids = await board(api, old=OLD, newest=NEWEST)
    spend(settings, 25)
    await queue_automatic(runtime, *ids.values())
    await run_queued_tasks()

    await the_look_every_minute(runtime, run_queued_tasks)
    assert evaluated(fake_llm) == []

    a_month_passes(settings)
    await the_look_every_minute(runtime, run_queued_tasks)

    assert evaluated(fake_llm) == ["newest", "old"]
    assert await waiting(api) == []


async def test_the_call_that_reaches_the_cap_is_the_last(
    api: httpx.AsyncClient,  # noqa: F811
    runtime: Runtime,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
) -> None:
    ids = await board(api, old=OLD, newest=NEWEST)
    await set_cap(api, 0.01)  # each call costs $0.0174
    await queue_automatic(runtime, *ids.values())

    await run_queued_tasks()

    assert evaluated(fake_llm) == ["newest"]
    assert await statuses(api, ids["newest"]) == ["done"]
    assert await statuses(api, ids["old"]) == ["waiting"]


async def test_automatic_work_on_another_provider_goes_on_at_the_cap(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    runtime: Runtime,
    run_queued_tasks: RunTasks,
) -> None:
    ids = await board(api, posting=NEWEST)
    spend(settings, 25, provider="openai")
    await queue_automatic(runtime, ids["posting"])

    await run_queued_tasks()

    assert await statuses(api, ids["posting"]) == ["done"]
    assert await waiting(api) == []


async def test_work_the_user_starts_runs_past_the_cap_and_counts(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    runtime: Runtime,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
) -> None:
    ids = await board(api, automatic=NEWEST, by_the_user=OLD)
    spend(settings, 25)
    await queue_automatic(runtime, ids["automatic"])

    assert (await evaluate(api, ids["by_the_user"])).status_code == 201
    await run_queued_tasks()

    assert evaluated(fake_llm) == ["by_the_user"]
    assert await statuses(api, ids["automatic"]) == ["waiting"]
    assert (await capped(api))["toward_cap"] == spent(2, 25.0174)


async def test_a_retry_of_a_failed_call_waits_too_once_the_cap_is_reached(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    runtime: Runtime,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
) -> None:
    ids = await board(api, posting=NEWEST)
    fake_llm.evaluation.respond_with(Failure("malformed", "Not JSON"), NO_DEAL_BREAKERS_JUDGED)

    async def the_cap_is_reached(_: object) -> None:
        spend(settings, 25)

    fake_llm.evaluation.while_answering(the_cap_is_reached)
    await queue_automatic(runtime, ids["posting"])

    await run_queued_tasks()

    assert evaluated(fake_llm) == ["posting"]
    assert await statuses(api, ids["posting"]) == ["waiting"]


async def test_a_task_left_from_a_run_since_replaced_places_no_wait(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    runtime: Runtime,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
) -> None:
    ids = await board(api, posting=NEWEST)
    await queue_automatic(runtime, ids["posting"])
    run_sql(settings, "UPDATE evaluations SET status = 'skipped'")
    spend(settings, 25)

    await run_queued_tasks()

    assert evaluated(fake_llm) == []
    assert await waiting(api) == []


# First Runs


async def test_a_first_runs_work_goes_on_at_the_cap_and_does_not_count(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    runtime: Runtime,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
) -> None:
    ids = await board(api, first_run=OLD, ongoing=NEWEST)
    in_a_first_run(settings, ids["first_run"])
    spend(settings, 25)
    await queue_automatic(runtime, *ids.values())

    await run_queued_tasks()

    assert evaluated(fake_llm) == ["first_run"]
    assert await statuses(api, ids["ongoing"]) == ["waiting"]
    assert (await capped(api))["toward_cap"] == spent(1, 25)


def in_a_first_run(settings: Settings, *posting_ids: int) -> None:
    """The postings came in with a First Run company's first pull."""
    run_sql(
        settings,
        "UPDATE job_postings SET in_first_run = true WHERE id = ANY(%(ids)s)",
        ids=list(posting_ids),
    )


# With Google at its cap


async def test_screening_waits_at_googles_cap_while_a_first_runs_goes_on_however_many_wait(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    fake_llm: FakeLlm,
    monkeypatch: pytest.MonkeyPatch,
    run_queued_tasks: RunTasks,
) -> None:
    monkeypatch.setattr(screening, "QUEUED_AT_MOST", 2)
    await add_google_key(api)
    await rules(api)
    spend(settings, 25, provider="google")
    ids = await board(api, old=OLD, newer=NEWER, newest=NEWEST)
    await run_queued_tasks()
    assert fake_llm.decisions.calls == []
    [wait] = await waiting(api)
    assert (wait["reason"], wait["provider"]) == ("monthly_cap", "google")
    assert wait["waiting_postings"] == 3  # the one there is no room to queue too

    # The two it may have under way are held; those of a First Run are counted apart
    in_a_first_run(settings, ids["old"])
    await screen_now(settings)
    await run_queued_tasks()

    screened = {name: one["screened_in"] for name, one in (await board_postings(api)).items()}
    assert screened == {"old": True, "newer": None, "newest": None}

    await set_cap(api, None, "google")
    await run_queued_tasks()
    assert all(one["screened_in"] for one in (await board_postings(api)).values())


async def test_a_board_is_not_checked_at_googles_cap_unless_in_a_first_run(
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
    spend(settings, 25, provider="google")
    scoring(fake_llm.decisions, 0.1, 0.1)

    assert (await pull(ats_board="first-run"))["board"] == "ingested"
    assert await pull(ats_board="ongoing") == {"board": "undecided", **NOTHING_STORED}

    assert len(board_calls(fake_llm.decisions)) == 1
    assert (await entry(api, "ongoing"))["last_pull_error"] == (
        "Google reached its Monthly Cap: raise it in Settings, or boards are checked again"
        " next month"
    )


# With the Provider refusing calls for the account too


async def test_the_call_tried_for_a_refusal_at_the_cap_is_a_first_runs(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    runtime: Runtime,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
) -> None:
    ids = await board(api, newest=NEWEST, newer=NEWER, first_run=OLD)
    in_a_first_run(settings, ids["first_run"])
    fake_llm.evaluation.respond_with(NO_CREDIT)
    await queue_automatic(runtime, *ids.values())
    await run_queued_tasks()
    assert [wait["reason"] for wait in await waiting(api)] == ["account"]
    spend(settings, 25)
    fake_llm.evaluation.respond_with(NO_DEAL_BREAKERS_JUDGED)
    fake_llm.evaluation.calls.clear()

    await fifteen_minutes_pass(settings, runtime)
    await run_queued_tasks()

    assert evaluated(fake_llm) == ["first_run"]
    assert [(wait["reason"], wait["waiting_postings"]) for wait in await waiting(api)] == [
        ("monthly_cap", 2)
    ]


async def test_a_try_whose_run_the_cap_holds_first_is_given_to_other_work(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    runtime: Runtime,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
) -> None:
    ids = await board(api, newest=NEWEST, first_run=OLD)
    in_a_first_run(settings, ids["first_run"])
    fake_llm.evaluation.respond_with(NO_CREDIT)
    await queue_automatic(runtime, *ids.values())
    await run_queued_tasks()
    fake_llm.evaluation.respond_with(NO_DEAL_BREAKERS_JUDGED)
    fake_llm.evaluation.calls.clear()

    # The newest is picked to be tried, then the cap is reached before its call
    tries_come_due(settings)
    await the_tries(runtime, fake_llm)()
    spend(settings, 25)
    await run_queued_tasks()
    assert evaluated(fake_llm) == []
    assert await statuses(api, ids["newest"]) == ["waiting"]

    await the_tries(runtime, fake_llm)()
    await run_queued_tasks()

    assert evaluated(fake_llm) == ["first_run"]
    assert [wait["reason"] for wait in await waiting(api)] == ["monthly_cap"]


# With other workers


@pytest.fixture
def another_worker(
    run_queued_tasks: RunTasks, monkeypatch: pytest.MonkeyPatch
) -> tuple[Callable[[], Awaitable[None]], list[asyncio.Future[None]]]:
    """What has another worker take what is queued, returning once that starts to take the
    locks a run starts with, for the caller to hold; and the workers so started."""
    locking = asyncio.Event()
    workers: list[asyncio.Future[None]] = []
    start = llm_runs._start

    async def say_so(*args: Any, **kwargs: Any) -> Any:
        asyncio.get_running_loop().call_later(0.3, locking.set)
        return await start(*args, **kwargs)

    async def takes_it() -> None:
        monkeypatch.setattr(llm_runs, "_start", say_so)
        workers.append(asyncio.ensure_future(run_queued_tasks()))
        await asyncio.wait_for(locking.wait(), timeout=10)

    return takes_it, workers


@pytest.mark.parametrize("lifted", ["the refusal", "the cap"])
async def test_work_another_worker_takes_as_it_is_queued_again_still_waits_at_the_cap(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    runtime: Runtime,
    fake_llm: FakeLlm,
    monkeypatch: pytest.MonkeyPatch,
    run_queued_tasks: RunTasks,
    another_worker: tuple[Callable[[], Awaitable[None]], list[asyncio.Future[None]]],
    lifted: str,
) -> None:
    """Runs are put on the queue before the commit that lifts their wait and queues them, so
    another worker may take one before that. The cap is reached by then."""
    takes_it, workers = another_worker
    enqueue = llm_runs._enqueue

    async def then_another_worker_takes_it(*args: Any, **kwargs: Any) -> None:
        if not workers and lifted == "the cap":
            spend(settings, 0.01)  # since the cap was found reached no longer
        await enqueue(*args, **kwargs)
        if not workers:
            await takes_it()

    if lifted == "the refusal":
        ids = await refused(api, runtime, fake_llm, run_queued_tasks, by_the_user=OLD)
        spend(settings, 25)
        fake_llm.evaluation.respond_with(NO_DEAL_BREAKERS_JUDGED)
        fake_llm.evaluation.calls.clear()
        # The call that goes through lifts the refusal
        assert (await evaluate(api, ids["by_the_user"])).status_code == 201
        called_by_then, held = ["by_the_user"], 3
    else:
        spend(settings, 25)
        await queue_automatic(runtime, *(await board(api, newest=NEWEST)).values())
        await run_queued_tasks()
        assert (await set_cap(api, 25.01)).status_code == 200
        called_by_then, held = [], 1

    monkeypatch.setattr(llm_runs, "_enqueue", then_another_worker_takes_it)
    await run_queued_tasks()
    await asyncio.gather(*workers)
    await run_queued_tasks()

    assert len(workers) == 1
    assert evaluated(fake_llm) == called_by_then
    assert [(wait["reason"], wait["waiting_postings"]) for wait in await waiting(api)] == [
        ("monthly_cap", held)
    ]


async def test_work_starting_as_a_first_price_fills_in_the_costs_that_reach_the_cap_waits(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    runtime: Runtime,
    fake_llm: FakeLlm,
    fake_lister: FakeModelLister,
    monkeypatch: pytest.MonkeyPatch,
    another_worker: tuple[Callable[[], Awaitable[None]], list[asyncio.Future[None]]],
) -> None:
    fake_lister.listings["openai"] = [UNPRICED]
    await api.put("/api/settings/providers/openai/key", json={"api_key": "sk-openai"})
    on_openai: dict[str, Any] = {"provider": "openai", "model": UNPRICED.id}
    spend(settings, None, **on_openai, requested_model=UNPRICED.id, input_tokens=25_000_000)
    await queue_automatic_on(runtime, UNPRICED, *(await board(api, newest=NEWEST)).values())

    takes_it, workers = another_worker
    fill = llm_usage.fill_unknown_costs

    async def then_another_worker_starts_the_work(*args: Any, **kwargs: Any) -> None:
        await fill(*args, **kwargs)
        await takes_it()

    monkeypatch.setattr(llm_usage, "fill_unknown_costs", then_another_worker_starts_the_work)
    assert (await save_price(api)).status_code == 204
    monkeypatch.setattr(llm_usage, "fill_unknown_costs", fill)
    await asyncio.gather(*workers)

    assert evaluated(fake_llm) == []
    assert [(wait["reason"], wait["waiting_postings"]) for wait in await waiting(api)] == [
        ("monthly_cap", 1)
    ]


# Costs


async def test_the_costs_page_has_what_counts_toward_each_cap_as_set_now(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    spend(settings, 4)
    spend(settings, 8, automatic=True, first_run=True)
    spend(settings, 1, provider="google")
    await set_cap(client, None, "google")

    anthropic, google = (await costs(client))["providers"]

    assert (anthropic["cost"], anthropic["toward_cap"]) == (12, spent(1, 4))
    assert anthropic["monthly_cap"] == 25
    assert (google["toward_cap"], google["monthly_cap"]) == (spent(1, 1), None)


async def test_a_cost_filled_in_by_a_price_counts_toward_the_cap(
    client: httpx.AsyncClient, settings: Settings, fake_lister: FakeModelLister
) -> None:
    fake_lister.listings["openai"] = [UNPRICED]
    await client.put("/api/settings/providers/openai/key", json={"api_key": "sk-openai"})
    spend(
        settings,
        None,
        provider="openai",
        model=UNPRICED.id,
        requested_model=UNPRICED.id,
        input_tokens=1_000_000,
    )
    await set_cap(client, 1, "openai")
    assert await capped(client, "openai") == {
        "monthly_cap": 1,
        "toward_cap": spent(1, None, 1),
        "cap_resumes_on": None,
    }

    await save_price(client)

    after = await capped(client, "openai")
    assert (after["toward_cap"]["cost"] >= 1, after["toward_cap"]["unknown_cost_calls"]) == (
        True,
        0,
    )
    assert after["cap_resumes_on"] == first_of_next_month()


async def test_going_back_to_before_the_caps_resumes_the_work_they_held(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    runtime: Runtime,
    run_queued_tasks: RunTasks,
) -> None:
    ids = await board(api, posting=NEWEST)
    spend(settings, 25)
    await queue_automatic(runtime, ids["posting"])
    await run_queued_tasks()
    assert await statuses(api, ids["posting"]) == ["waiting"]

    migrations.downgrade(settings.database_url, "0039")
    assert statuses_stored(settings) == ["queued"]
    migrations.upgrade(settings.database_url)
    assert await waiting(api) == []


def statuses_stored(settings: Settings) -> list[str]:
    with psycopg.connect(settings.database_url) as conn:
        return [status for (status,) in conn.execute("SELECT status FROM evaluations ORDER BY id")]
