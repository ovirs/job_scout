"""The order LLM runs start in: several at once, user-started before automatic, and automatic
ones the newest published posting first, skipping those closed meanwhile.

These tests queue automatic Evaluations directly, to set up each order exactly, of postings
taken as screened in; `test_pipeline_extraction` follows the automatic work of screened-in
postings end to end."""

import asyncio
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import datetime, timedelta
from typing import Any

import httpx
import psycopg
import pytest
from board_helpers import board_postings, ingested, pulled
from clipping_helpers import PASTED_TEXT
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession
from test_etl_api import report_adapters
from test_evaluations import write_career_profile
from test_watchlist import WAVE_1, watched

from job_scout import queue, worker
from job_scout.config import Settings
from job_scout.evaluations import domain as evaluations
from job_scout.evaluations.models import Evaluation
from job_scout.evaluations.tasks import EVALUATION
from job_scout.job_postings.models import JobPosting
from job_scout.llm import Failure
from job_scout.llm.fake import NO_DEAL_BREAKERS_JUDGED, FakeLlm, FakeModelLister
from job_scout.llm_runs import domain as llm_runs
from job_scout.pipeline_extraction import domain as pipeline_extraction
from job_scout.runtime import Runtime, open_runtime

RunTasks = Callable[[], Awaitable[None]]

OLD = "2026-10-01T09:30:00Z"
NEWER = "2026-11-01T09:30:00Z"
NEWEST = "2026-12-01T09:30:00Z"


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


async def board(api: httpx.AsyncClient, **published: str | None) -> dict[str, int]:
    """Pull a board whose postings, by title, were published then; returns their ids."""
    await ingested(
        api, *[pulled(title, title=title, ats_published_at=at) for title, at in published.items()]
    )
    return {name: posting["id"] for name, posting in (await board_postings(api)).items()}


async def queue_automatic(runtime: Runtime, *posting_ids: int) -> None:
    """Queue an automatic Evaluation of each posting, one after the other."""
    for posting_id in posting_ids:
        await queue_automatic_together(runtime, posting_id)


async def queue_automatic_together(runtime: Runtime, *posting_ids: int) -> None:
    async with runtime.sessions() as session:
        runs = [await automatic_evaluation(session, posting_id) for posting_id in posting_ids]
        session.add_all(runs)
        await llm_runs.commit_and_enqueue(
            session, runtime.task_queue, FakeModelLister(), EVALUATION, *runs
        )


async def automatic_evaluation(session: AsyncSession, posting_id: int) -> Evaluation:
    """An automatic Evaluation of the posting, queued as the Pipeline look would, once it
    screened in, which it is taken to have."""
    posting = await session.get_one(JobPosting, posting_id)
    posting.screened_in = True
    posting.screened_content_hash = posting.content_hash
    return pipeline_extraction.automatic_evaluation(posting)


async def evaluate(api: httpx.AsyncClient, posting_id: int) -> httpx.Response:
    return await api.post(f"/api/job-postings/{posting_id}/evaluations")


async def statuses(api: httpx.AsyncClient, posting_id: int) -> list[str]:
    """The status of every Evaluation of the posting, the latest first."""
    runs = (await api.get(f"/api/job-postings/{posting_id}/evaluations")).json()
    return [run["status"] for run in runs]


def evaluated(fake_llm: FakeLlm) -> list[str]:
    """The titles of the postings evaluated, in the order the LLM was called."""
    titles = [re.search(r"^Title: (.*)$", p.posting, re.M) for p in fake_llm.evaluation.calls]
    return [title[1] if title else "no title" for title in titles]


@pytest.mark.parametrize(("concurrency", "at_once"), [(None, 4), (2, 2)])
async def test_the_worker_runs_as_many_tasks_at_once_as_configured_four_by_default(
    client: httpx.AsyncClient,
    settings: Settings,
    fake_llm: FakeLlm,
    monkeypatch: pytest.MonkeyPatch,
    concurrency: int | None,
    at_once: int,
) -> None:
    monkeypatch.delenv("WORKER_CONCURRENCY", raising=False)
    configured = Settings(database_url=settings.database_url)
    if concurrency is not None:
        configured.worker_concurrency = concurrency
    answering = most = 0
    all_answering = asyncio.Event()

    async def answer_together(_: str) -> None:
        nonlocal answering, most
        answering += 1
        most = max(most, answering)
        if answering == at_once:
            all_answering.set()
        await asyncio.wait_for(all_answering.wait(), timeout=10)
        await asyncio.sleep(0.1)  # long enough for one more to start, were it allowed
        answering -= 1

    fake_llm.manual_entry_extraction.while_answering(answer_together)
    ids = [
        (await client.post("/api/clippings", json={"pasted_text": PASTED_TEXT})).json()["id"]
        for _ in range(at_once + 2)
    ]

    await worker.run(configured, connect=fake_llm.connect, wait=False)

    assert most == at_once
    read = [(await client.get(f"/api/clippings/{id}")).json()["status"] for id in ids]
    assert read == ["done"] * len(ids)


def test_the_worker_must_run_at_least_one_task_at_once() -> None:
    with pytest.raises(ValidationError):
        Settings(database_url="postgresql://localhost/x", worker_concurrency=0)


async def test_user_started_runs_start_before_automatic_ones_queued_earlier(
    api: httpx.AsyncClient, runtime: Runtime, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    ids = await board(api, automatic=NEWEST, first=OLD, second=NEWER)
    await queue_automatic(runtime, ids["automatic"])
    assert (await evaluate(api, ids["first"])).status_code == 201
    assert (await evaluate(api, ids["second"])).status_code == 201

    await run_queued_tasks()

    # The user's own keep the order they were started in
    assert evaluated(fake_llm) == ["first", "second", "automatic"]


async def test_of_runs_queued_together_the_users_reach_the_queue_first(
    api: httpx.AsyncClient, runtime: Runtime
) -> None:
    ids = await board(api, automatic=NEWEST, first=OLD, second=NEWER)
    async with runtime.sessions() as session:
        runs = [
            evaluations.queued(
                await session.get_one(JobPosting, ids[title]), automatic=title == "automatic"
            )
            for title in ["automatic", "first", "second"]
        ]
        session.add_all(runs)
        await llm_runs.commit_and_enqueue(
            session, runtime.task_queue, FakeModelLister(), EVALUATION, *runs
        )

    # An idle worker takes each as soon as it is there
    tasks = await runtime.task_queue.job_manager.list_jobs_async(
        status="todo", task=Evaluation.task_name
    )
    automatic, first, second = [run.id for run in runs]
    assert [task.task_kwargs["run_id"] for task in sorted(tasks, key=lambda t: t.id or 0)] == [
        first,
        second,
        automatic,
    ]


async def test_automatic_runs_start_with_the_newest_published_posting(
    api: httpx.AsyncClient, runtime: Runtime, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    ids = await board(
        api,
        newer=NEWER,
        ancient="1999-05-01T00:00:00Z",
        undated=None,  # taken as published when it was first seen: now
        newest=NEWEST,
        older=OLD,
        a_second_later="2026-11-01T09:30:01Z",
    )
    await queue_automatic(runtime, *ids.values())

    await run_queued_tasks()

    assert evaluated(fake_llm) == [
        "undated",
        "newest",
        "a_second_later",
        "newer",
        "older",
        "ancient",
    ]


async def test_automatic_runs_queued_together_are_in_order_within_a_second_too(
    api: httpx.AsyncClient, runtime: Runtime, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    ids = await board(
        api,
        first="2026-11-01T09:00:00.100Z",
        last="2026-11-01T09:00:00.900Z",
        middle="2026-11-01T09:00:00.500Z",
    )
    await queue_automatic_together(runtime, *ids.values())

    await run_queued_tasks()

    assert evaluated(fake_llm) == ["last", "middle", "first"]


async def test_a_retried_automatic_run_still_waits_behind_user_started_ones(
    api: httpx.AsyncClient, runtime: Runtime, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    ids = await board(api, automatic=NEWEST, by_the_user=OLD)
    await queue_automatic(runtime, ids["automatic"])
    fake_llm.evaluation.respond_with(Failure("error", "Overloaded"), NO_DEAL_BREAKERS_JUDGED)

    async def start_another(_: Any) -> None:
        if len(fake_llm.evaluation.calls) == 1:
            assert (await evaluate(api, ids["by_the_user"])).status_code == 201

    fake_llm.evaluation.while_answering(start_another)

    await run_queued_tasks()

    assert evaluated(fake_llm) == ["automatic", "by_the_user", "automatic"]
    assert await statuses(api, ids["automatic"]) == ["done"]


async def test_an_automatic_run_of_a_posting_closed_while_it_waited_is_skipped(
    api: httpx.AsyncClient, runtime: Runtime, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    ids = await board(api, stays=OLD, closes=NEWEST)
    await queue_automatic(runtime, *ids.values())
    await ingested(api, pulled("stays", title="stays", ats_published_at=OLD))

    await run_queued_tasks()

    assert evaluated(fake_llm) == ["stays"]
    [skipped] = (await api.get(f"/api/job-postings/{ids['closes']}/evaluations")).json()
    assert (skipped["status"], skipped["failure"], skipped["stuck"]) == ("skipped", None, False)
    posting = (await api.get(f"/api/job-postings/{ids['closes']}")).json()
    assert (posting["evaluation_status"], posting["evaluation_failure"]) == (None, None)


async def test_a_skipped_run_leaves_the_earlier_evaluation_as_the_latest(
    api: httpx.AsyncClient, runtime: Runtime, run_queued_tasks: RunTasks
) -> None:
    ids = await board(api, closes=OLD)
    await evaluate(api, ids["closes"])
    await run_queued_tasks()
    await queue_automatic(runtime, ids["closes"])
    await api.post(f"/api/job-postings/{ids['closes']}/close")

    await run_queued_tasks()

    assert await statuses(api, ids["closes"]) == ["skipped", "done"]
    posting = (await api.get(f"/api/job-postings/{ids['closes']}")).json()
    assert posting["evaluation_status"] == "done"


async def test_a_run_the_user_starts_on_a_closed_posting_is_not_skipped(
    api: httpx.AsyncClient, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    ids = await board(api, closed=OLD)
    await evaluate(api, ids["closed"])
    await api.post(f"/api/job-postings/{ids['closed']}/close")

    await run_queued_tasks()

    assert await statuses(api, ids["closed"]) == ["done"]


async def test_a_run_the_user_starts_replaces_an_automatic_one_still_waiting(
    api: httpx.AsyncClient, runtime: Runtime, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    ids = await board(api, wanted_now=OLD, waiting=NEWEST)
    await queue_automatic(runtime, *ids.values())

    assert (await evaluate(api, ids["wanted_now"])).status_code == 201
    await run_queued_tasks()

    assert evaluated(fake_llm) == ["wanted_now", "waiting"]  # each once
    assert await statuses(api, ids["wanted_now"]) == ["done", "skipped"]


async def test_a_run_the_user_starts_is_refused_once_the_automatic_one_is_running(
    api: httpx.AsyncClient, runtime: Runtime, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    ids = await board(api, running=OLD)
    await queue_automatic(runtime, ids["running"])
    answers = []

    async def start_it_too(_: Any) -> None:
        answers.append((await evaluate(api, ids["running"])).status_code)

    fake_llm.evaluation.while_answering(start_it_too)

    await run_queued_tasks()

    assert answers == [409]
    assert await statuses(api, ids["running"]) == ["done"]


async def test_a_run_the_user_starts_while_the_worker_starts_the_automatic_one_is_refused(
    api: httpx.AsyncClient,
    runtime: Runtime,
    run_queued_tasks: RunTasks,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ids = await board(api, starting=OLD)
    await queue_automatic(runtime, ids["starting"])
    gather = evaluations.gather
    requests: list[asyncio.Task[httpx.Response]] = []

    async def gather_while_the_user_asks(
        session: AsyncSession, run: Evaluation
    ) -> evaluations.Inputs:
        await session.flush()  # the worker holds the run, not yet committed as running
        requests.append(asyncio.create_task(evaluate(api, ids["starting"])))
        await asyncio.sleep(0.5)  # the request gets as far as it can
        return await gather(session, run)

    monkeypatch.setattr(evaluations, "gather", gather_while_the_user_asks)

    await run_queued_tasks()

    assert [(await request).status_code for request in requests] == [409]  # and no deadlock
    assert await statuses(api, ids["starting"]) == ["done"]


def any_wait_is_long(monkeypatch: pytest.MonkeyPatch) -> None:
    """As if more time than any attempt takes had passed since every run was queued."""
    monkeypatch.setattr(llm_runs, "STUCK_AFTER", timedelta(0))


async def test_a_run_waiting_in_the_queue_is_never_stuck_however_long_it_waits(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = await board(api, waiting=OLD)
    await evaluate(api, ids["waiting"])
    clipping = (await api.post("/api/clippings", json={"pasted_text": PASTED_TEXT})).json()
    any_wait_is_long(monkeypatch)

    [waiting] = (await api.get(f"/api/job-postings/{ids['waiting']}/evaluations")).json()
    assert (waiting["status"], waiting["stuck"]) == ("queued", False)
    assert (await evaluate(api, ids["waiting"])).status_code == 409
    read = (await api.get(f"/api/clippings/{clipping['id']}")).json()
    assert (read["status"], read["stuck"]) == ("queued", False)
    assert (await api.post(f"/api/clippings/{clipping['id']}/retry")).status_code == 409

    await run_queued_tasks()
    assert await statuses(api, ids["waiting"]) == ["done"]


async def test_a_run_that_finishes_while_it_is_read_is_not_taken_for_stuck(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = await board(api, finishing=OLD)
    await evaluate(api, ids["finishing"])
    any_wait_is_long(monkeypatch)
    holds = queue.holds

    async def holds_once_it_finished(
        session: AsyncSession, task_name: str, run_id: int, queued_at: datetime
    ) -> bool:
        await run_queued_tasks()
        return await holds(session, task_name, run_id, queued_at)

    monkeypatch.setattr(queue, "holds", holds_once_it_finished)

    [run] = (await api.get(f"/api/job-postings/{ids['finishing']}/evaluations")).json()

    assert (run["status"], run["stuck"]) == ("done", False)


async def test_a_queued_run_whose_worker_died_before_starting_it_is_recovered(
    api: httpx.AsyncClient,
    settings: Settings,
    run_queued_tasks: RunTasks,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ids = await board(api, lost=OLD)
    await evaluate(api, ids["lost"])
    with psycopg.connect(settings.database_url) as conn:
        # A worker took the task from the queue, then died: its heartbeat stopped
        conn.execute(
            "WITH dead AS (INSERT INTO procrastinate_workers (last_heartbeat)"
            " VALUES (now() - interval '2 hours') RETURNING id)"
            " UPDATE procrastinate_jobs SET status = 'doing', worker_id = (SELECT id FROM dead)"
            " WHERE task_name = 'evaluate'"
        )
    assert (await evaluate(api, ids["lost"])).status_code == 409  # it may only just have died
    any_wait_is_long(monkeypatch)

    [lost] = (await api.get(f"/api/job-postings/{ids['lost']}/evaluations")).json()
    assert (lost["status"], lost["stuck"]) == ("queued", True)
    assert (await evaluate(api, ids["lost"])).status_code == 201

    await run_queued_tasks()
    assert await statuses(api, ids["lost"]) == ["done", "failed"]
