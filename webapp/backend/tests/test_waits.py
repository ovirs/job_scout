"""Automatic work waits, rather than failing, while a Provider refuses calls because of the
account: one call is tried every 15 minutes, or at once when asked, and once a call goes
through every waiting run resumes in order. User-started work is always tried.

Nothing queues automatic Evaluations yet, so these tests queue them directly."""

from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import httpx
import psycopg
import pytest
from board_helpers import ingested, pulled
from test_etl_api import report_adapters
from test_evaluations import write_career_profile
from test_run_order import NEWER, NEWEST, OLD, board, evaluate, evaluated, queue_automatic, statuses
from test_watchlist import WAVE_1, watched

from job_scout import queue
from job_scout.config import Settings
from job_scout.evaluations import domain as evaluations
from job_scout.evaluations.tasks import EVALUATION
from job_scout.job_postings.models import JobPosting
from job_scout.llm import Failure
from job_scout.llm.fake import NO_DEAL_BREAKERS_JUDGED, FakeLlm, FakeModelLister
from job_scout.llm.interface import ListedModel, ModelChoice
from job_scout.llm_runs import domain as llm_runs
from job_scout.owners import LOCAL_USER_ID
from job_scout.runtime import LLM_TASKS, Runtime, open_runtime
from job_scout.waits import domain as waits
from job_scout.waits.models import Wait

RunTasks = Callable[[], Awaitable[None]]

NO_CREDIT = Failure(
    "account", "Anthropic refuses calls for the account: Your credit balance is too low"
)
RATE_LIMITED = Failure("rate_limited", "Anthropic put the call off for its rate limit")

GPT = ListedModel(
    provider="openai", id="gpt-5", display_name="GPT-5", snapshot=False, efforts=("low",)
)


@pytest.fixture
async def runtime(settings: Settings) -> AsyncIterator[Runtime]:
    async with open_runtime(settings) as runtime:
        yield runtime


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


def tries(settings: Settings) -> list[tuple[str, datetime]]:
    """Each try still to come on the queue: the time it is for, and when it runs."""
    with psycopg.connect(settings.database_url) as conn:
        rows = conn.execute(
            "SELECT args->>'at', scheduled_at FROM procrastinate_jobs"
            " WHERE task_name = 'try_waiting_work' AND status = 'todo' ORDER BY id"
        ).fetchall()
    return [(at, scheduled_at) for at, scheduled_at in rows]


def fifteen_minutes_pass(settings: Settings) -> None:
    """Bring every try still to come forward to now, as if its time had come."""
    with psycopg.connect(settings.database_url) as conn:
        conn.execute(
            "UPDATE procrastinate_jobs SET scheduled_at = now()"
            " WHERE task_name = 'try_waiting_work' AND status = 'todo'"
        )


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
    [(at, scheduled_at)] = tries(settings)
    assert datetime.fromisoformat(at) == scheduled_at == next_try_at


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
        run = evaluations.queued(
            await session.get_one(JobPosting, ids["on_openai"]), automatic=True
        )
        run.requested = ModelChoice(provider="openai", model="gpt-5", effort=None)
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

    await run_queued_tasks()  # not yet due
    assert evaluated(fake_llm) == ["newest"]

    fifteen_minutes_pass(settings)
    await run_queued_tasks()

    # One call, the newest published first, refused again
    assert evaluated(fake_llm) == ["newest", "newest"]
    assert [await statuses(api, posting_id) for posting_id in ids.values()] == [["waiting"]] * 3
    [wait] = await waiting(api)
    next_try_at = datetime.fromisoformat(wait["next_try_at"])
    assert next_try_at > datetime.now(UTC) + timedelta(minutes=14)
    # The try for when the call was tried does nothing now that it moved
    assert next_try_at in [datetime.fromisoformat(at) for at, _ in tries(settings)]

    fake_llm.evaluation.respond_with(NO_DEAL_BREAKERS_JUDGED)
    fifteen_minutes_pass(settings)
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
) -> None:
    ids = await refused(api, runtime, fake_llm, run_queued_tasks)
    # What the worker hands the try task, without a worker
    context: Any = SimpleNamespace(
        app=runtime.task_queue,
        additional_context=queue.worker_context(runtime.sessions, fake_llm.connect),
    )

    async def try_when_due() -> None:
        [wait] = await waiting(api)
        at = datetime.fromisoformat(wait["next_try_at"])
        await llm_runs.try_waiting_work(context, LLM_TASKS, wait["id"], at)

    await try_when_due()  # the newest queued as the call tried, not run yet
    await try_when_due()  # its next try comes while it still waits its turn

    assert [await statuses(api, ids[title]) for title in ("newest", "newer", "old")] == [
        ["queued"],
        ["waiting"],
        ["waiting"],
    ]
    [wait] = await waiting(api)
    assert wait["waiting_postings"] == 3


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


async def test_saving_a_key_with_nothing_waiting_queues_no_try(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    saved = await api.put("/api/settings/providers/anthropic/key", json={"api_key": "sk-ant-new"})

    assert saved.status_code == 200
    assert tries(settings) == []


async def test_a_wait_that_holds_nothing_is_lifted_at_its_next_try(
    api: httpx.AsyncClient,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
    settings: Settings,
) -> None:
    ids = await board(api, by_the_user=NEWEST)
    fake_llm.evaluation.respond_with(NO_CREDIT)
    await evaluate(api, ids["by_the_user"])
    await run_queued_tasks()
    [wait] = await waiting(api)
    assert wait["waiting_postings"] == 0

    fifteen_minutes_pass(settings)
    await run_queued_tasks()

    assert await waiting(api) == []
    assert evaluated(fake_llm) == ["by_the_user"]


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


def a_wait(reason: Any, provider: Any) -> Wait:
    return Wait(owner_id=LOCAL_USER_ID, reason=reason, provider=provider, since=datetime.now(UTC))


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
    ],
)
def test_what_each_reason_holds(wait: Wait, provider: Any, first_run: bool, covered: bool) -> None:
    assert waits.covers(wait, provider=provider, first_run=first_run) == covered
