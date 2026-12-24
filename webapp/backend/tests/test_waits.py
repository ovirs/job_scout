"""Automatic work waits, rather than failing, while a Provider refuses calls because of the
account: one call is tried every 15 minutes, or at once when asked, and once a call goes
through every waiting run resumes in order. User-started work is always tried.

Nothing queues automatic Evaluations yet, so these tests queue them directly."""

import asyncio
from collections.abc import Awaitable, Callable, Coroutine
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import httpx
import psycopg
import pytest
from board_helpers import ingested, pulled
from procrastinate.jobs import Job
from procrastinate.manager import JobManager
from sqlalchemy.ext.asyncio import AsyncSession
from test_etl_api import report_adapters
from test_evaluations import write_career_profile
from test_run_order import (
    NEWER,
    NEWEST,
    OLD,
    automatic_evaluation,
    board,
    evaluate,
    evaluated,
    queue_automatic,
    statuses,
)
from test_watchlist import WAVE_1, watched

from job_scout import queue, worker
from job_scout.config import Settings
from job_scout.evaluations.tasks import EVALUATION
from job_scout.llm import Failure
from job_scout.llm.fake import NO_DEAL_BREAKERS_JUDGED, FakeLlm, FakeModelLister
from job_scout.llm.interface import ListedModel, ModelChoice
from job_scout.llm_runs import domain as llm_runs
from job_scout.owners import LOCAL_USER_ID
from job_scout.pipeline_extraction.tasks import WORKER_EVALUATION
from job_scout.runtime import LLM_TASKS, Runtime
from job_scout.waits import domain as waits
from job_scout.waits.models import Wait

RunTasks = Callable[[], Awaitable[None]]

NO_CREDIT = Failure(
    "account", "Anthropic refuses calls for the account: Your credit balance is too low"
)
RATE_LIMITED = Failure("rate_limited", "Anthropic put the call off for its rate limit")

GPT = ListedModel(
    provider="openai", id="gpt-5.1", display_name="GPT-5.1", snapshot=False, efforts=("low",)
)


# The postings `refused` pulls but the newest, by when they were published
REMAINING = {"old": OLD, "newer": NEWER}


@pytest.fixture
async def api(client: httpx.AsyncClient) -> httpx.AsyncClient:
    """The API with a Career Profile written and one company watched: Acme, on Lever."""
    await write_career_profile(client)
    await report_adapters(client, *WAVE_1)
    await watched(client, "https://jobs.lever.co/acme")
    return client


async def waiting(api: httpx.AsyncClient) -> list[dict[str, Any]]:
    response = await api.get("/api/waits")
    response.raise_for_status()
    result: list[dict[str, Any]] = response.json()
    return result


def looks_queued(settings: Settings) -> int:
    """How many looks for tries due are on the queue, still to run."""
    with psycopg.connect(settings.database_url) as conn:
        row = conn.execute(
            "SELECT count(*) FROM procrastinate_jobs WHERE task_name = %s AND status = 'todo'",
            (waits.TRY_TASK,),
        ).fetchone()
    assert row is not None
    count: int = row[0]
    return count


def wait_ids(settings: Settings) -> list[int]:
    """The waits in place, as the database has them, whether shown or not."""
    with psycopg.connect(settings.database_url) as conn:
        return [wait_id for (wait_id,) in conn.execute("SELECT id FROM waits ORDER BY id")]


def tries_come_due(settings: Settings) -> None:
    """Bring every wait's next try forward to now, as if its time had come, but tell no
    worker: only the look every minute finds it."""
    with psycopg.connect(settings.database_url) as conn:
        conn.execute("UPDATE waits SET next_try_at = now() WHERE next_try_at IS NOT NULL")


async def fifteen_minutes_pass(settings: Settings, runtime: Runtime) -> None:
    """Bring every wait's next try forward to now, and the worker's next look for tries due
    with it, as if their time had come."""
    tries_come_due(settings)
    await waits.try_soon(runtime.task_queue)


def the_look_every_minute(
    runtime: Runtime, fake_llm: FakeLlm
) -> Callable[[], Coroutine[Any, Any, None]]:
    """The worker's look for tries due, every minute, without a worker: what it queues still
    has to run."""
    context: Any = SimpleNamespace(
        app=runtime.task_queue,
        additional_context=queue.worker_context(
            runtime.sessions, fake_llm.connect, FakeModelLister()
        ),
    )

    async def look() -> None:
        await llm_runs.try_due_waits(context, LLM_TASKS)

    return look


async def next_try_at(api: httpx.AsyncClient) -> datetime:
    [wait] = await waiting(api)
    return datetime.fromisoformat(wait["next_try_at"])


async def refused(
    api: httpx.AsyncClient,
    runtime: Runtime,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
    **others: str,
) -> dict[str, int]:
    """Three postings whose automatic Evaluations wait, old, newer and newest: Anthropic
    refused the newest's call. The `others` are on the board too, published then, with no
    Evaluation."""
    ids = await board(api, old=OLD, newer=NEWER, newest=NEWEST, **others)
    await queue_automatic(runtime, ids["old"], ids["newer"], ids["newest"])
    fake_llm.evaluation.respond_with(NO_CREDIT)
    await run_queued_tasks()
    return ids


# Waiting instead of failing


async def test_an_automatic_run_the_provider_refuses_for_the_account_waits_instead_of_failing(
    api: httpx.AsyncClient,
    runtime: Runtime,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
    settings: Settings,
) -> None:
    ids = await refused(api, runtime, fake_llm, run_queued_tasks)

    # Only the newest was called: no other automatic work calls Anthropic meanwhile
    assert evaluated(fake_llm) == ["newest"]
    for posting_id in ids.values():
        assert await statuses(api, posting_id) == ["waiting"]
        [run] = (await api.get(f"/api/job-postings/{posting_id}/evaluations")).json()
        assert (run["failure"], run["stuck"]) == (None, False)
        # The refused call made nothing, so the run is as if never called
        assert (run["provider"], run["model"], run["prompt_version"]) == (None, None, None)
        posting = (await api.get(f"/api/job-postings/{posting_id}")).json()
        assert posting["evaluation_status"] == "waiting"
    [wait] = await waiting(api)
    assert wait["reason"] == "account"
    assert wait["provider"] == "anthropic"
    assert wait["detail"] == NO_CREDIT.reason
    assert wait["waiting_postings"] == 3
    next_try_at = datetime.fromisoformat(wait["next_try_at"])
    since = datetime.fromisoformat(wait["since"])
    assert next_try_at - since == pytest.approx(timedelta(minutes=15), abs=timedelta(seconds=5))
    assert looks_queued(settings) == 0  # the look every minute finds it when due


async def test_a_rate_limit_that_outlasts_its_retries_counts_as_an_account_refusal(
    api: httpx.AsyncClient, runtime: Runtime, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    ids = await board(api, posting=NEWEST)
    await queue_automatic(runtime, ids["posting"])
    fake_llm.evaluation.respond_with(RATE_LIMITED)

    await run_queued_tasks()

    assert len(fake_llm.evaluation.calls) == llm_runs.ATTEMPTS
    assert await statuses(api, ids["posting"]) == ["waiting"]
    [wait] = await waiting(api)
    assert (wait["reason"], wait["detail"]) == ("account", RATE_LIMITED.reason)


async def test_a_rate_limit_a_retry_gets_past_holds_nothing(
    api: httpx.AsyncClient, runtime: Runtime, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    ids = await board(api, posting=NEWEST)
    await queue_automatic(runtime, ids["posting"])
    fake_llm.evaluation.respond_with(RATE_LIMITED, NO_DEAL_BREAKERS_JUDGED)

    await run_queued_tasks()

    assert await statuses(api, ids["posting"]) == ["done"]
    assert await waiting(api) == []


async def test_a_request_the_provider_rejects_as_invalid_still_fails_the_run(
    api: httpx.AsyncClient, runtime: Runtime, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    ids = await board(api, posting=NEWEST)
    await queue_automatic(runtime, ids["posting"])
    fake_llm.evaluation.respond_with(Failure("rejected", "Unknown model"))

    await run_queued_tasks()

    assert await statuses(api, ids["posting"]) == ["failed"]
    assert await waiting(api) == []


async def test_automatic_work_on_another_provider_goes_on(
    api: httpx.AsyncClient,
    runtime: Runtime,
    fake_llm: FakeLlm,
    fake_lister: FakeModelLister,
    run_queued_tasks: RunTasks,
) -> None:
    fake_lister.listings["openai"] = [GPT]
    saved = await api.put("/api/settings/providers/openai/key", json={"api_key": "sk-openai"})
    assert saved.status_code == 200
    ids = await refused(api, runtime, fake_llm, run_queued_tasks, on_openai=OLD)
    fake_llm.evaluation.respond_with(NO_DEAL_BREAKERS_JUDGED)
    async with runtime.sessions() as session:
        run = await automatic_evaluation(session, ids["on_openai"])
        run.requested = ModelChoice(provider="openai", model="gpt-5.1", effort=None)
        session.add(run)
        await llm_runs.commit_and_enqueue(
            session, runtime.task_queue, FakeModelLister(), EVALUATION, run
        )

    await run_queued_tasks()

    assert await statuses(api, ids["on_openai"]) == ["done"]
    assert await statuses(api, ids["old"]) == ["waiting"]
    assert evaluated(fake_llm) == ["newest", "on_openai"]


# User-started work


async def test_user_started_work_is_still_tried_and_fails_with_the_providers_reason(
    api: httpx.AsyncClient, runtime: Runtime, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    ids = await refused(api, runtime, fake_llm, run_queued_tasks)

    assert (await evaluate(api, ids["old"])).status_code == 201  # the waiting one replaced
    await run_queued_tasks()

    assert evaluated(fake_llm) == ["newest", "old"]
    [latest, replaced] = (await api.get(f"/api/job-postings/{ids['old']}/evaluations")).json()
    assert latest["status"] == "failed"
    assert latest["failure"] == {"kind": "account", "reason": NO_CREDIT.reason}
    assert replaced["status"] == "skipped"
    [wait] = await waiting(api)
    assert wait["waiting_postings"] == 2


async def test_a_user_started_refusal_holds_automatic_work_queued_after_it(
    api: httpx.AsyncClient, runtime: Runtime, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    ids = await board(api, by_the_user=NEWEST, automatic=OLD)
    fake_llm.evaluation.respond_with(NO_CREDIT)
    assert (await evaluate(api, ids["by_the_user"])).status_code == 201
    await queue_automatic(runtime, ids["automatic"])

    await run_queued_tasks()

    assert evaluated(fake_llm) == ["by_the_user"]
    assert await statuses(api, ids["by_the_user"]) == ["failed"]
    assert await statuses(api, ids["automatic"]) == ["waiting"]


async def test_a_user_started_call_that_goes_through_resumes_all_waiting_work_in_order(
    api: httpx.AsyncClient, runtime: Runtime, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    ids = await refused(api, runtime, fake_llm, run_queued_tasks, by_the_user=OLD)
    fake_llm.evaluation.respond_with(NO_DEAL_BREAKERS_JUDGED)

    assert (await evaluate(api, ids["by_the_user"])).status_code == 201
    await run_queued_tasks()

    assert evaluated(fake_llm) == ["newest", "by_the_user", "newest", "newer", "old"]
    for posting_id in ids.values():
        assert await statuses(api, posting_id) == ["done"]
    assert await waiting(api) == []


async def test_a_call_that_goes_through_but_was_sent_before_the_latest_refusal_lifts_nothing(
    api: httpx.AsyncClient,
    runtime: Runtime,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
    settings: Settings,
) -> None:
    ids = await refused(api, runtime, fake_llm, run_queued_tasks, by_the_user=OLD)
    fake_llm.evaluation.respond_with(NO_DEAL_BREAKERS_JUDGED)
    refused_meanwhile: list[bool] = []

    async def another_call_refused_meanwhile(_: object) -> None:
        if not refused_meanwhile:
            refused_meanwhile.append(True)
            await asyncio.sleep(0.01)  # the refusal comes after this call was sent
            with psycopg.connect(settings.database_url) as conn:
                conn.execute("UPDATE waits SET refused_at = now()")

    fake_llm.evaluation.while_answering(another_call_refused_meanwhile)

    assert (await evaluate(api, ids["by_the_user"])).status_code == 201
    await run_queued_tasks()

    assert evaluated(fake_llm) == ["newest", "by_the_user"]
    assert await statuses(api, ids["by_the_user"]) == ["done"]
    assert [await statuses(api, ids[title]) for title in ("newest", "newer", "old")] == [
        ["waiting"]
    ] * 3
    [wait] = await waiting(api)
    assert wait["waiting_postings"] == 3


async def test_a_refusal_stored_late_keeps_the_latest_refusal_a_call_sent_between_lifts_nothing(
    api: httpx.AsyncClient, runtime: Runtime, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    ids = await refused(api, runtime, fake_llm, run_queued_tasks, by_the_user=OLD)
    fake_llm.evaluation.respond_with(NO_DEAL_BREAKERS_JUDGED)
    late = datetime.now(UTC)  # refusal A's time, taken before the user's call is sent
    stored: list[bool] = []

    async def refused_meanwhile_then_late(_: object) -> None:
        if stored:
            return
        stored.append(True)
        await asyncio.sleep(0.01)  # refusal C comes after the user's call was sent
        for detail, now in (("C, the latest", datetime.now(UTC)), ("A, stored late", late)):
            async with runtime.sessions() as session:
                await waits.account_refused(
                    session, owner_id=LOCAL_USER_ID, provider="anthropic", detail=detail, now=now
                )
                await session.commit()

    fake_llm.evaluation.while_answering(refused_meanwhile_then_late)

    assert (await evaluate(api, ids["by_the_user"])).status_code == 201
    await run_queued_tasks()

    # The user's call, sent before refusal C, lifted nothing: no automatic work called
    assert evaluated(fake_llm) == ["newest", "by_the_user"]
    assert await statuses(api, ids["by_the_user"]) == ["done"]
    assert [await statuses(api, ids[title]) for title in ("newest", "newer", "old")] == [
        ["waiting"]
    ] * 3
    [wait] = await waiting(api)
    assert (wait["detail"], wait["waiting_postings"]) == ("C, the latest", 3)
    assert datetime.fromisoformat(wait["next_try_at"]) > datetime.now(UTC) + timedelta(minutes=14)


async def test_a_waiting_posting_can_be_evaluated_now(
    api: httpx.AsyncClient, runtime: Runtime, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    ids = await refused(api, runtime, fake_llm, run_queued_tasks)
    fake_llm.evaluation.respond_with(NO_DEAL_BREAKERS_JUDGED)

    assert (await evaluate(api, ids["newer"])).status_code == 201
    await run_queued_tasks()

    assert await statuses(api, ids["newer"]) == ["done", "skipped"]


# Trying again


async def test_one_call_is_tried_every_fifteen_minutes_until_one_goes_through(
    api: httpx.AsyncClient,
    runtime: Runtime,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
    settings: Settings,
) -> None:
    ids = await refused(api, runtime, fake_llm, run_queued_tasks)

    await waits.try_soon(runtime.task_queue)
    await run_queued_tasks()  # not yet due
    assert evaluated(fake_llm) == ["newest"]

    await fifteen_minutes_pass(settings, runtime)
    await run_queued_tasks()

    # One call, the newest published first, refused again
    assert evaluated(fake_llm) == ["newest", "newest"]
    assert [await statuses(api, posting_id) for posting_id in ids.values()] == [["waiting"]] * 3
    assert await next_try_at(api) > datetime.now(UTC) + timedelta(minutes=14)

    fake_llm.evaluation.respond_with(NO_DEAL_BREAKERS_JUDGED)
    await fifteen_minutes_pass(settings, runtime)
    await run_queued_tasks()

    assert evaluated(fake_llm) == ["newest", "newest", "newest", "newer", "old"]
    for posting_id in ids.values():
        assert await statuses(api, posting_id) == ["done"]
    assert await waiting(api) == []


async def test_try_again_tries_one_call_at_once(
    api: httpx.AsyncClient, runtime: Runtime, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    ids = await refused(api, runtime, fake_llm, run_queued_tasks)
    [wait] = await waiting(api)

    response = await api.post(f"/api/waits/{wait['id']}/try-again")
    assert response.status_code == 200
    assert response.json()["waiting_postings"] == 3
    await run_queued_tasks()

    assert evaluated(fake_llm) == ["newest", "newest"]  # refused again
    [still] = await waiting(api)
    assert still["id"] == wait["id"]

    fake_llm.evaluation.respond_with(NO_DEAL_BREAKERS_JUDGED)
    assert (await api.post(f"/api/waits/{wait['id']}/try-again")).status_code == 200
    await run_queued_tasks()

    assert evaluated(fake_llm) == ["newest", "newest", "newest", "newer", "old"]
    for posting_id in ids.values():
        assert await statuses(api, posting_id) == ["done"]
    assert await waiting(api) == []
    lifted = await api.post(f"/api/waits/{wait['id']}/try-again")
    assert lifted.status_code == 404


async def test_a_try_due_while_the_call_tried_is_still_under_way_tries_no_second_one(
    api: httpx.AsyncClient,
    runtime: Runtime,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
    settings: Settings,
) -> None:
    ids = await refused(api, runtime, fake_llm, run_queued_tasks)
    look = the_look_every_minute(runtime, fake_llm)

    tries_come_due(settings)
    await look()  # the newest queued as the call tried, not run yet
    tries_come_due(settings)
    await look()  # its next try comes while it still waits its turn

    assert [await statuses(api, ids[title]) for title in ("newest", "newer", "old")] == [
        ["queued"],
        ["waiting"],
        ["waiting"],
    ]
    [wait] = await waiting(api)
    assert wait["waiting_postings"] == 3
    # Still due, for once the call tried is refused
    assert await next_try_at(api) <= datetime.now(UTC)


async def test_a_try_the_worker_was_not_told_of_is_found_by_its_look_every_minute(
    api: httpx.AsyncClient,
    runtime: Runtime,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
    settings: Settings,
) -> None:
    [every_minute] = [
        periodic
        for periodic in runtime.task_queue.periodic_registry.periodic_tasks.values()
        if periodic.task.name == waits.TRY_TASK
    ]
    assert every_minute.cron == "* * * * *"
    ids = await refused(api, runtime, fake_llm, run_queued_tasks)
    fake_llm.evaluation.respond_with(NO_DEAL_BREAKERS_JUDGED)
    tries_come_due(settings)  # the look asked for at once could not be queued, say
    assert looks_queued(settings) == 0

    await the_look_every_minute(runtime, fake_llm)()
    await run_queued_tasks()

    assert evaluated(fake_llm) == ["newest", "newest", "newer", "old"]
    for posting_id in ids.values():
        assert await statuses(api, posting_id) == ["done"]
    assert await waiting(api) == []


async def test_the_call_tried_is_not_retried_for_a_rate_limit(
    api: httpx.AsyncClient, runtime: Runtime, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    ids = await refused(api, runtime, fake_llm, run_queued_tasks)
    fake_llm.evaluation.respond_with(RATE_LIMITED)
    [wait] = await waiting(api)

    assert (await api.post(f"/api/waits/{wait['id']}/try-again")).status_code == 200
    await run_queued_tasks()

    assert evaluated(fake_llm) == ["newest", "newest"]  # one call, put off once
    assert [await statuses(api, posting_id) for posting_id in ids.values()] == [["waiting"]] * 3
    [still] = await waiting(api)
    assert (still["id"], still["detail"]) == (wait["id"], RATE_LIMITED.reason)
    assert datetime.fromisoformat(still["next_try_at"]) > datetime.now(UTC) + timedelta(minutes=14)


async def test_saving_a_key_for_the_provider_tries_one_call_at_once(
    api: httpx.AsyncClient, runtime: Runtime, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    ids = await refused(api, runtime, fake_llm, run_queued_tasks)
    fake_llm.evaluation.respond_with(NO_DEAL_BREAKERS_JUDGED)

    saved = await api.put("/api/settings/providers/anthropic/key", json={"api_key": "sk-ant-new"})
    assert saved.status_code == 200
    await run_queued_tasks()

    assert evaluated(fake_llm) == ["newest", "newest", "newer", "old"]
    assert fake_llm.connections[-1][1] == "sk-ant-new"
    for posting_id in ids.values():
        assert await statuses(api, posting_id) == ["done"]
    assert await waiting(api) == []


async def test_a_key_saved_while_the_call_tried_is_under_way_is_tried_once_it_is_refused(
    api: httpx.AsyncClient, runtime: Runtime, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    ids = await refused(api, runtime, fake_llm, run_queued_tasks)
    # The call tried with the old key is refused; the next, with the new one, goes through
    fake_llm.evaluation.respond_with(NO_CREDIT, NO_DEAL_BREAKERS_JUDGED)
    saved: list[httpx.Response] = []

    async def save_a_key_once(_: object) -> None:
        if not saved:
            saved.append(
                await api.put(
                    "/api/settings/providers/anthropic/key", json={"api_key": "sk-ant-new"}
                )
            )

    fake_llm.evaluation.while_answering(save_a_key_once)
    [wait] = await waiting(api)

    await api.post(f"/api/waits/{wait['id']}/try-again")
    await run_queued_tasks()

    assert saved[0].status_code == 200
    assert evaluated(fake_llm) == ["newest", "newest", "newest", "newer", "old"]
    keys = [key for _, key in fake_llm.connections]
    assert keys[-4:] == [keys[0], "sk-ant-new", "sk-ant-new", "sk-ant-new"]
    for posting_id in ids.values():
        assert await statuses(api, posting_id) == ["done"]
    assert await waiting(api) == []


async def test_a_try_asked_for_just_after_a_refusal_under_way_took_its_time_is_kept(
    api: httpx.AsyncClient, runtime: Runtime, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    await refused(api, runtime, fake_llm, run_queued_tasks)
    refused_at = datetime.now(UTC)  # the time a refusal under way took, before the key is saved

    saved = await api.put("/api/settings/providers/anthropic/key", json={"api_key": "sk-ant-new"})
    assert saved.status_code == 200
    async with runtime.sessions() as session:  # the refusal stored only now
        _, due = await waits.account_refused(
            session,
            owner_id=LOCAL_USER_ID,
            provider="anthropic",
            detail=NO_CREDIT.reason,
            now=refused_at,
        )
        await session.commit()

    assert due
    assert await next_try_at(api) <= datetime.now(UTC)


async def test_saving_a_key_with_nothing_waiting_queues_no_try(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    saved = await api.put("/api/settings/providers/anthropic/key", json={"api_key": "sk-ant-new"})

    assert saved.status_code == 200
    assert looks_queued(settings) == 0


async def test_a_try_takes_the_newest_of_the_work_held_and_the_work_still_on_the_queue(
    api: httpx.AsyncClient, runtime: Runtime, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    ids = await board(api, old=OLD, newer=NEWER, newest=NEWEST)
    await queue_automatic(runtime, ids["old"])
    fake_llm.evaluation.respond_with(NO_CREDIT)
    await run_queued_tasks()  # the old one held
    await queue_automatic(runtime, ids["newer"], ids["newest"])  # still waiting their turn
    fake_llm.evaluation.respond_with(NO_DEAL_BREAKERS_JUDGED)
    [wait] = await waiting(api)

    await api.post(f"/api/waits/{wait['id']}/try-again")
    await run_queued_tasks()

    assert evaluated(fake_llm) == ["old", "newest", "newer", "old"]
    for posting_id in ids.values():
        assert await statuses(api, posting_id) == ["done"]
    assert await waiting(api) == []


async def test_a_try_due_while_the_wait_holds_nothing_yet_takes_work_still_on_the_queue(
    api: httpx.AsyncClient, runtime: Runtime, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    ids = await board(api, by_the_user=NEWEST, newer=NEWER, old=OLD)
    fake_llm.evaluation.respond_with(NO_CREDIT)
    await evaluate(api, ids["by_the_user"])
    await run_queued_tasks()  # the wait placed, holding nothing yet
    await queue_automatic(runtime, ids["old"], ids["newer"])
    [wait] = await waiting(api)

    assert (await api.post(f"/api/waits/{wait['id']}/try-again")).status_code == 200
    await run_queued_tasks()

    # One call tried, the newest, refused again: the wait stays, holding both
    assert evaluated(fake_llm) == ["by_the_user", "newer"]
    assert await statuses(api, ids["newer"]) == await statuses(api, ids["old"]) == ["waiting"]
    [still] = await waiting(api)
    assert (still["id"], still["waiting_postings"]) == (wait["id"], 2)

    fake_llm.evaluation.respond_with(NO_DEAL_BREAKERS_JUDGED)
    await api.post(f"/api/waits/{wait['id']}/try-again")
    await run_queued_tasks()

    assert evaluated(fake_llm) == ["by_the_user", "newer", "newer", "old"]
    assert await statuses(api, ids["newer"]) == await statuses(api, ids["old"]) == ["done"]
    assert await waiting(api) == []


async def test_a_try_that_finds_nothing_to_call_leaves_the_wait_in_place_unshown(
    api: httpx.AsyncClient,
    runtime: Runtime,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
    settings: Settings,
) -> None:
    ids = await board(api, by_the_user=NEWEST, automatic=OLD)
    fake_llm.evaluation.respond_with(NO_CREDIT)
    await evaluate(api, ids["by_the_user"])
    await run_queued_tasks()
    [wait] = await waiting(api)
    assert wait["waiting_postings"] == 0

    await fifteen_minutes_pass(settings, runtime)
    await run_queued_tasks()

    # Still in place, for the work to come, but with nothing to tell until it comes
    assert wait_ids(settings) == [wait["id"]]
    assert await waiting(api) == []
    assert evaluated(fake_llm) == ["by_the_user"]

    await queue_automatic(runtime, ids["automatic"])
    await run_queued_tasks()

    assert evaluated(fake_llm) == ["by_the_user"]  # held, not called
    [shown] = await waiting(api)
    assert (shown["id"], shown["waiting_postings"]) == (wait["id"], 1)


async def test_work_queued_after_a_try_found_nothing_waits_for_the_next_try(
    api: httpx.AsyncClient,
    runtime: Runtime,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
    settings: Settings,
) -> None:
    ids = await board(api, by_the_user=NEWEST, newer=NEWER, old=OLD, oldest="2026-09-01T09:30:00Z")
    fake_llm.evaluation.respond_with(NO_CREDIT)
    await evaluate(api, ids["by_the_user"])
    await run_queued_tasks()
    await fifteen_minutes_pass(settings, runtime)
    await run_queued_tasks()  # the try found nothing to call
    fake_llm.evaluation.respond_with(RATE_LIMITED)  # the Provider still puts every call off
    four_at_once = settings.model_copy(update={"worker_concurrency": 4})

    await queue_automatic(runtime, ids["newer"], ids["old"], ids["oldest"])
    await worker.run(four_at_once, connect=fake_llm.connect, wait=False)

    assert evaluated(fake_llm) == ["by_the_user"]  # every one held, none called
    [wait] = await waiting(api)
    assert wait["waiting_postings"] == 3

    await the_look_every_minute(runtime, fake_llm)()
    await worker.run(four_at_once, connect=fake_llm.connect, wait=False)

    assert evaluated(fake_llm) == ["by_the_user", "newer"]  # one call tried, put off once
    assert [await statuses(api, ids[title]) for title in ("newer", "old", "oldest")] == [
        ["waiting"]
    ] * 3


async def test_a_try_whose_posting_closes_before_its_call_goes_to_the_next_posting(
    api: httpx.AsyncClient,
    runtime: Runtime,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
    settings: Settings,
) -> None:
    ids = await refused(api, runtime, fake_llm, run_queued_tasks)
    fake_llm.evaluation.respond_with(NO_DEAL_BREAKERS_JUDGED)
    look = the_look_every_minute(runtime, fake_llm)
    tries_come_due(settings)
    await look()  # the newest is queued as the call tried
    await ingested(
        api, *[pulled(name, title=name, ats_published_at=at) for name, at in REMAINING.items()]
    )
    await run_queued_tasks()
    assert evaluated(fake_llm) == ["newest"]  # only the call refused
    assert await statuses(api, ids["newest"]) == ["skipped"]

    await look()
    await run_queued_tasks()

    assert evaluated(fake_llm) == ["newest", "newer", "old"]
    assert await waiting(api) == []


async def test_a_try_refused_before_its_call_for_a_missing_input_goes_to_the_next_posting(
    api: httpx.AsyncClient,
    runtime: Runtime,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
    settings: Settings,
) -> None:
    ids = await refused(api, runtime, fake_llm, run_queued_tasks)
    await write_career_profile(api, "")
    look = the_look_every_minute(runtime, fake_llm)
    tries_come_due(settings)

    for _ in range(2):
        await look()
        await run_queued_tasks()

    assert evaluated(fake_llm) == ["newest"]  # only the call refused
    assert await statuses(api, ids["newest"]) == ["failed"]
    assert await statuses(api, ids["newer"]) == ["failed"]
    assert await statuses(api, ids["old"]) == ["waiting"]


async def test_a_try_never_made_does_not_come_sooner_once_another_call_was_refused(
    api: httpx.AsyncClient,
    runtime: Runtime,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
    settings: Settings,
) -> None:
    ids = await refused(api, runtime, fake_llm, run_queued_tasks, by_the_user=OLD)
    look = the_look_every_minute(runtime, fake_llm)
    tries_come_due(settings)
    await look()
    await ingested(
        api,
        *[
            pulled(name, title=name, ats_published_at=at)
            for name, at in {**REMAINING, "by_the_user": OLD}.items()
        ],
    )
    assert (await evaluate(api, ids["by_the_user"])).status_code == 201
    await run_queued_tasks()  # the user's is refused, and the newest skipped

    await look()
    await run_queued_tasks()

    assert evaluated(fake_llm) == ["newest", "by_the_user"]


async def test_a_try_the_pacing_put_off_does_not_come_sooner_once_another_call_was_refused(
    api: httpx.AsyncClient,
    runtime: Runtime,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
    settings: Settings,
) -> None:
    await refused(api, runtime, fake_llm, run_queued_tasks)
    fake_llm.evaluation.respond_with(
        Failure("rate_limited", "Held back for the pacing", put_off_for=0.0)
    )

    async def refuse_another_and_close(prompt: Any) -> None:
        async with runtime.sessions.begin() as session:
            await waits.account_refused(
                session,
                owner_id=LOCAL_USER_ID,
                provider="anthropic",
                detail=NO_CREDIT.reason,
                now=datetime.now(UTC),
            )
        await ingested(
            api, *[pulled(name, title=name, ats_published_at=at) for name, at in REMAINING.items()]
        )

    fake_llm.evaluation.while_answering(refuse_another_and_close)
    look = the_look_every_minute(runtime, fake_llm)
    tries_come_due(settings)
    await look()  # the newest is tried, put off, and skipped as its turn comes again
    await run_queued_tasks()

    await look()
    await run_queued_tasks()

    assert evaluated(fake_llm) == ["newest", "newest"]
    [wait] = await waiting(api)
    assert datetime.fromisoformat(wait["next_try_at"]) > datetime.now(UTC) + timedelta(minutes=14)


async def test_a_try_never_made_is_forgotten_once_another_is_picked(
    api: httpx.AsyncClient,
    runtime: Runtime,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await refused(api, runtime, fake_llm, run_queued_tasks)
    look = the_look_every_minute(runtime, fake_llm)
    tries_come_due(settings)
    await look()  # the newest is queued as the call tried
    tries_come_due(settings)  # the user saves a key
    find_due = waits.due

    async def after_the_newest_closed(session: AsyncSession) -> list[int]:
        """Once the look has found no try to give back."""
        monkeypatch.undo()
        await ingested(
            api, *[pulled(name, title=name, ats_published_at=at) for name, at in REMAINING.items()]
        )
        await run_queued_tasks()
        return await find_due(session)

    monkeypatch.setattr(waits, "due", after_the_newest_closed)
    await look()  # the newer is queued as the call tried

    async def look_meanwhile(prompt: Any) -> None:
        await look()

    fake_llm.evaluation.while_answering(look_meanwhile)
    await run_queued_tasks()  # refused
    await look()
    await run_queued_tasks()

    assert evaluated(fake_llm) == ["newest", "newer"]
    assert await next_try_at(api) > datetime.now(UTC) + timedelta(minutes=14)


async def test_a_waiting_posting_that_closed_is_skipped_when_work_resumes(
    api: httpx.AsyncClient, runtime: Runtime, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    ids = await refused(api, runtime, fake_llm, run_queued_tasks)
    # The board's next pull no longer has the newer posting
    await ingested(
        api,
        pulled("old", title="old", ats_published_at=OLD),
        pulled("newest", title="newest", ats_published_at=NEWEST),
    )
    fake_llm.evaluation.respond_with(NO_DEAL_BREAKERS_JUDGED)
    [wait] = await waiting(api)

    await api.post(f"/api/waits/{wait['id']}/try-again")
    await run_queued_tasks()

    assert evaluated(fake_llm) == ["newest", "newest", "old"]
    assert await statuses(api, ids["newer"]) == ["skipped"]


async def test_a_waiting_run_is_never_stuck_however_long_it_waits(
    api: httpx.AsyncClient,
    runtime: Runtime,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
    settings: Settings,
) -> None:
    ids = await refused(api, runtime, fake_llm, run_queued_tasks)
    with psycopg.connect(settings.database_url) as conn:
        conn.execute("UPDATE evaluations SET queued_at = now() - interval '2 days'")

    for posting_id in ids.values():
        [run] = (await api.get(f"/api/job-postings/{posting_id}/evaluations")).json()
        assert (run["status"], run["stuck"]) == ("waiting", False)


# The queue failing for a moment


def queue_fails_once(monkeypatch: pytest.MonkeyPatch, *, at: int) -> None:
    """Putting the `at`-th Evaluation on the queue from now on fails, as a queue down for a
    moment would; every other goes on it."""
    original = JobManager.defer_job_async
    deferred = 0

    async def defer(self: JobManager, job: Job, **options: Any) -> Job:
        nonlocal deferred
        if job.task_name == EVALUATION.run_type.task_name:
            deferred += 1
            if deferred == at:
                raise ConnectionError("The queue is down for a moment")
        return await original(self, job, **options)

    monkeypatch.setattr(JobManager, "defer_job_async", defer)


async def test_a_call_tried_the_queue_did_not_take_is_tried_at_the_next_look_never_failed(
    api: httpx.AsyncClient,
    runtime: Runtime,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ids = await refused(api, runtime, fake_llm, run_queued_tasks)
    fake_llm.evaluation.respond_with(NO_DEAL_BREAKERS_JUDGED)
    queue_fails_once(monkeypatch, at=1)
    [wait] = await waiting(api)

    await api.post(f"/api/waits/{wait['id']}/try-again")
    await run_queued_tasks()

    assert evaluated(fake_llm) == ["newest"]
    assert [await statuses(api, posting_id) for posting_id in ids.values()] == [["waiting"]] * 3
    assert await next_try_at(api) <= datetime.now(UTC)  # still due

    await the_look_every_minute(runtime, fake_llm)()
    await run_queued_tasks()

    assert evaluated(fake_llm) == ["newest", "newest", "newer", "old"]  # each called once
    for posting_id in ids.values():
        assert await statuses(api, posting_id) == ["done"]
    assert await waiting(api) == []


async def test_work_the_queue_did_not_take_back_stays_waiting_until_the_next_call_lifts_it(
    api: httpx.AsyncClient,
    runtime: Runtime,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ids = await refused(api, runtime, fake_llm, run_queued_tasks)
    fake_llm.evaluation.respond_with(NO_DEAL_BREAKERS_JUDGED)
    queue_fails_once(monkeypatch, at=2)  # the call tried goes on, the first run resumed not
    [wait] = await waiting(api)

    await api.post(f"/api/waits/{wait['id']}/try-again")
    await run_queued_tasks()

    # The wait stayed, its try due at once: the call tried then, newer, lifted it
    assert evaluated(fake_llm) == ["newest", "newest", "newer", "old"]  # each called once
    for posting_id in ids.values():
        assert await statuses(api, posting_id) == ["done"]
    assert await waiting(api) == []


async def test_a_refusal_while_a_lift_the_queue_did_not_take_rolls_back_keeps_its_delay(
    api: httpx.AsyncClient,
    runtime: Runtime,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ids = await refused(api, runtime, fake_llm, run_queued_tasks)
    fake_llm.evaluation.respond_with(NO_DEAL_BREAKERS_JUDGED)
    [wait] = await waiting(api)
    await api.post(f"/api/waits/{wait['id']}/try-again")
    queue_fails_once(monkeypatch, at=2)  # the call tried goes on, the first run resumed not
    owned = waits.owned

    async def refused_meanwhile(session: Any, *, owner_id: Any, wait_id: int) -> Wait | None:
        async with runtime.sessions() as other:  # another call, refused once the lift rolled back
            await waits.account_refused(
                other,
                owner_id=LOCAL_USER_ID,
                provider="anthropic",
                detail=NO_CREDIT.reason,
                now=datetime.now(UTC),
            )
            await other.commit()
        return await owned(session, owner_id=owner_id, wait_id=wait_id)

    monkeypatch.setattr(waits, "owned", refused_meanwhile)

    await run_queued_tasks()

    # The newer refusal stands: no call is tried before its next try
    assert evaluated(fake_llm) == ["newest", "newest"]
    assert await statuses(api, ids["newest"]) == ["done"]
    assert await statuses(api, ids["newer"]) == await statuses(api, ids["old"]) == ["waiting"]
    assert await next_try_at(api) > datetime.now(UTC) + timedelta(minutes=14)


async def test_a_run_a_try_took_while_its_first_enqueue_failed_is_tried_not_failed(
    api: httpx.AsyncClient,
    runtime: Runtime,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ids = await board(api, by_the_user=NEWEST, automatic=NEWER)
    fake_llm.evaluation.respond_with(NO_CREDIT)
    await evaluate(api, ids["by_the_user"])
    await run_queued_tasks()  # the wait placed, holding nothing yet
    [wait] = await waiting(api)
    await api.post(f"/api/waits/{wait['id']}/try-again")
    fake_llm.evaluation.respond_with(NO_DEAL_BREAKERS_JUDGED)
    original = JobManager.defer_job_async
    deferred = 0

    async def defer(self: JobManager, job: Job, **options: Any) -> Job:
        nonlocal deferred
        if job.task_name == EVALUATION.run_type.task_name:
            deferred += 1
            if deferred == 1:  # the run's first enqueue, slow then failing
                await the_look_every_minute(runtime, fake_llm)()  # meanwhile, a try takes it
                raise ConnectionError("The queue is down for a moment")
        return await original(self, job, **options)

    monkeypatch.setattr(JobManager, "defer_job_async", defer)

    await queue_automatic(runtime, ids["automatic"])
    await run_queued_tasks()

    assert evaluated(fake_llm) == ["by_the_user", "automatic"]
    assert await statuses(api, ids["automatic"]) == ["done"]
    assert await waiting(api) == []


async def test_a_try_due_while_older_automatic_work_calls_the_provider_is_tried_at_once(
    api: httpx.AsyncClient,
    runtime: Runtime,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
    settings: Settings,
) -> None:
    ids = await board(api, newest=NEWEST, old=OLD)
    await queue_automatic(runtime, ids["newest"], ids["old"])
    fake_llm.evaluation.respond_with(NO_DEAL_BREAKERS_JUDGED)
    meanwhile: list[bool] = []

    async def another_worker_refused_then_looks(_: object) -> None:
        if meanwhile:
            return
        meanwhile.append(True)  # while the newest's call, sent first, is under way
        async with runtime.sessions() as session:
            await waits.account_refused(
                session,
                owner_id=LOCAL_USER_ID,
                provider="anthropic",
                detail=NO_CREDIT.reason,
                now=datetime.now(UTC),
            )
            await session.commit()
        tries_come_due(settings)  # asked for, say
        await the_look_every_minute(runtime, fake_llm)()  # on another worker, the only look

    fake_llm.evaluation.while_answering(another_worker_refused_then_looks)

    await run_queued_tasks()

    # The newest's call, sent before the refusal, lifted nothing; the old one was tried at once
    assert evaluated(fake_llm) == ["newest", "old"]
    assert await statuses(api, ids["newest"]) == await statuses(api, ids["old"]) == ["done"]
    assert await waiting(api) == []


async def test_a_call_falling_back_to_the_queue_during_a_try_keeps_the_wait_in_place(
    api: httpx.AsyncClient,
    runtime: Runtime,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ids = await board(api, posting=NEWEST)
    await queue_automatic(runtime, ids["posting"])
    fake_llm.evaluation.respond_with(NO_DEAL_BREAKERS_JUDGED)
    held_in_order = llm_runs._held_in_order
    after_the_look: list[list[int]] = []

    async def then_back_to_the_queue(*args: Any, **kwargs: Any) -> Any:
        found = await held_in_order(*args, **kwargs)
        # The call under way falls back to the queue for a retry, as a rate limit's would
        with psycopg.connect(settings.database_url) as conn:
            conn.execute("UPDATE evaluations SET status = 'queued' WHERE status = 'running'")
        return found

    async def another_worker_refused_then_looks(_: object) -> None:
        if after_the_look:
            return
        async with runtime.sessions() as session:
            await waits.account_refused(
                session,
                owner_id=LOCAL_USER_ID,
                provider="anthropic",
                detail=NO_CREDIT.reason,
                now=datetime.now(UTC),
            )
            await session.commit()
        tries_come_due(settings)
        monkeypatch.setattr(llm_runs, "_held_in_order", then_back_to_the_queue)
        await the_look_every_minute(runtime, fake_llm)()
        monkeypatch.setattr(llm_runs, "_held_in_order", held_in_order)
        after_the_look.append(wait_ids(settings))
        with psycopg.connect(settings.database_url) as conn:  # the call goes on, as it was
            conn.execute("UPDATE evaluations SET status = 'running' WHERE status = 'queued'")

    fake_llm.evaluation.while_answering(another_worker_refused_then_looks)

    await run_queued_tasks()

    # The look lifted nothing; it was the only call made
    [placed] = after_the_look
    assert evaluated(fake_llm) == ["posting"]
    assert wait_ids(settings) == placed


async def test_work_that_started_before_the_wait_was_placed_never_sees_it_lifted_by_a_try(
    api: httpx.AsyncClient,
    runtime: Runtime,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ids = await board(api, posting=NEWEST)
    await queue_automatic(runtime, ids["posting"])
    fake_llm.evaluation.respond_with(RATE_LIMITED)  # each retry would call the Provider again
    gather = WORKER_EVALUATION.gather
    looks: list[asyncio.Task[None]] = []
    placed: list[int] = []

    async def gather_while_another_worker_is_refused(session: Any, run: Any) -> Any:
        if not looks:
            # This start found no wait; another worker's call is refused now, placing one,
            # and a try comes due before this start commits the run as calling
            async with runtime.sessions() as other:
                wait, _ = await waits.account_refused(
                    other,
                    owner_id=LOCAL_USER_ID,
                    provider="anthropic",
                    detail=NO_CREDIT.reason,
                    now=datetime.now(UTC),
                )
                placed.append(wait.id)
                await other.commit()
            tries_come_due(settings)
            looks.append(asyncio.create_task(the_look_every_minute(runtime, fake_llm)()))
            await asyncio.sleep(0.2)  # the look waits for this run's lock
        return await gather(session, run)

    monkeypatch.setattr(WORKER_EVALUATION, "gather", gather_while_another_worker_is_refused)

    await run_queued_tasks()
    await looks[0]

    # The look lifted nothing: once put off, the run's retry is held, not called again
    assert evaluated(fake_llm) == ["posting"]
    assert wait_ids(settings) == placed
    assert await statuses(api, ids["posting"]) == ["waiting"]


# Other reasons to wait


async def place(runtime: Runtime, reason: Any, provider: Any) -> int:
    async with runtime.sessions() as session:
        wait = Wait(
            owner_id=LOCAL_USER_ID,
            reason=reason,
            provider=provider,
            since=datetime.now(UTC),
        )
        session.add(wait)
        await session.commit()
        return wait.id


async def test_a_wait_of_another_reason_holds_automatic_work_but_cannot_be_tried_again(
    api: httpx.AsyncClient, runtime: Runtime, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    wait_id = await place(runtime, "monthly_cap", "anthropic")
    ids = await board(api, automatic=NEWEST, by_the_user=OLD)
    await queue_automatic(runtime, ids["automatic"])
    await evaluate(api, ids["by_the_user"])

    await run_queued_tasks()

    assert evaluated(fake_llm) == ["by_the_user"]  # user-started work is never held
    assert await statuses(api, ids["automatic"]) == ["waiting"]
    [wait] = await waiting(api)
    assert (wait["id"], wait["reason"], wait["provider"]) == (wait_id, "monthly_cap", "anthropic")
    assert (wait["detail"], wait["next_try_at"], wait["waiting_postings"]) == (None, None, 1)
    assert (await api.post(f"/api/waits/{wait_id}/try-again")).status_code == 409


def a_wait(reason: Any, provider: Any, model: str | None = None) -> Wait:
    return Wait(
        owner_id=LOCAL_USER_ID,
        reason=reason,
        provider=provider,
        model=model,
        since=datetime.now(UTC),
    )


@pytest.mark.parametrize(
    ("wait", "provider", "first_run", "covered"),
    [
        (a_wait("account", "anthropic"), "anthropic", False, True),
        (a_wait("account", "anthropic"), "anthropic", True, True),
        (a_wait("account", "anthropic"), "openai", False, False),
        (a_wait("monthly_cap", "anthropic"), "anthropic", False, True),
        # A First Run's calls do not count toward a Monthly Cap
        (a_wait("monthly_cap", "anthropic"), "anthropic", True, False),
        (a_wait("first_run_budget", None), "openai", True, True),
        (a_wait("first_run_budget", None), "openai", False, False),
        # A missing price covers its model alone
        (a_wait("no_price", "anthropic", "claude-opus-5-5"), "anthropic", False, True),
        (a_wait("no_price", "anthropic", "claude-opus-5-5"), "anthropic", True, True),
        (a_wait("no_price", "anthropic", "claude-sonnet-5-5"), "anthropic", False, False),
        (a_wait("no_price", "openai", "claude-opus-5-5"), "anthropic", False, False),
    ],
)
def test_what_each_reason_holds(wait: Wait, provider: Any, first_run: bool, covered: bool) -> None:
    held = waits.covers(wait, provider=provider, model="claude-opus-5-5", first_run=first_run)
    assert held == covered
