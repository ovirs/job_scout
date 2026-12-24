"""The background task queue: Procrastinate on the webapp's Postgres.

Request handlers only enqueue tasks and report their status; the worker runs
them, as many at once as `Settings.worker_concurrency`, in the order of their `priority`.
Each process builds its own task queue from its settings. The LLM runs register their
tasks with `llm_runs.register`.
"""

import logging
import time
from datetime import UTC, datetime, timedelta

import procrastinate
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from job_scout.config import Settings
from job_scout.llm.interface import Connect, ModelLister

# A task starts before every waiting one of a lower priority, and among equals in the order
# they were queued. User-started work has the queue's default priority, the highest used.
USER_STARTED_PRIORITY = 0

# Automatic work has the priorities below it, down to the lowest Postgres's integer holds:
# one for each second a posting may have been published at from this time on, for 68 years
_LOWEST = -(2**31)
_PUBLISHED_FROM = datetime(2000, 1, 1, tzinfo=UTC)

# A worker whose last heartbeat, sent every 10 seconds, is older than this has died
_WORKER_DEAD_AFTER = timedelta(seconds=30)

# The task that queues Screening for the open Pipeline postings that need it; what it does
# is `screening`'s, which registers it to run every minute. Named here, so that what changes
# what Screening needs (a Google key, say) can ask for it at once without depending on it.
SCREENING_TASK = "queue_screening"

# The task that queues the automatic extraction and Evaluation of the open Pipeline postings
# that screened in; what it does is `pipeline_extraction`'s, which registers it to run every
# minute. Named here, so that the runs it follows (see `llm_runs`) can ask for it at once.
PIPELINE_WORK_TASK = "queue_pipeline_work"

# The task that works out the costs left unknown, and resumes the automatic work held, for want
# of a model's price it has now; `llm_runs` registers it to run every minute. Named here, so
# that saving a price can ask for it at once.
PRICED_WORK_TASK = "resume_priced_work"

# The task that resumes the automatic work a Provider's Monthly Cap, or the First Run Budget,
# held once that is no longer reached: a month began, for a cap, or it was raised or turned off.
# `llm_runs` registers it to run every minute. Named here, so that saving either can ask for it
# at once.
CAPPED_WORK_TASK = "resume_capped_work"

logger = logging.getLogger(__name__)


def build(settings: Settings) -> procrastinate.App:
    """The task queue, with no tasks registered yet."""
    return procrastinate.App(
        connector=procrastinate.PsycopgConnector(conninfo=settings.database_url)
    )


def worker_context(
    sessions: async_sessionmaker[AsyncSession], connect: Connect, lister: ModelLister
) -> dict[str, object]:
    """What the worker hands every task, as `JobContext.additional_context`: the database
    sessions, how to connect to a Provider with a key, and the Providers' model lister, which
    automatic work takes its step's default with, and which never fetches a listing there."""
    return {"sessions": sessions, "connect": connect, "lister": lister}


def automatic_priority(published_at: datetime | None) -> int:
    """The priority of automatic work on a posting published then: behind all user-started
    work, and ahead of automatic work on a posting published a second or more earlier, or on
    none. The queue's priorities are too few to tell apart times within the same second."""
    if published_at is None:
        return _LOWEST
    seconds = int((published_at - _PUBLISHED_FROM).total_seconds())
    return min(max(_LOWEST + seconds, _LOWEST), USER_STARTED_PRIORITY - 1)


async def holds(session: AsyncSession, task_name: str, run_id: int, queued_at: datetime) -> bool:
    """Whether the queue still has the task of this run queued then: waiting for a worker,
    or taken by one that is alive. A task whose worker died never runs again, and one for an
    earlier queueing of the run leaves it alone."""
    found = await session.scalar(
        text(
            "SELECT EXISTS (SELECT FROM procrastinate_jobs AS job"
            " LEFT JOIN procrastinate_workers AS worker ON worker.id = job.worker_id"
            " WHERE job.task_name = :task_name"
            " AND job.args @> jsonb_build_object('run_id', CAST(:run_id AS bigint))"
            " AND CAST(job.args->>'queued_at' AS timestamptz) = :queued_at"
            " AND (job.status = 'todo' OR (job.status = 'doing'"
            " AND worker.last_heartbeat > now() - :dead_after)))"
        ),
        {
            "task_name": task_name,
            "run_id": run_id,
            "queued_at": queued_at,
            "dead_after": _WORKER_DEAD_AFTER,
        },
    )
    return bool(found)


async def screen_soon(task_queue: procrastinate.App) -> None:
    """Look for postings to screen at once, ahead of automatic work, rather than at the next
    minute. Only a convenience: when it cannot be queued, or one is queued already, the next
    minute's look finds them all the same."""
    await look_soon(task_queue, SCREENING_TASK)


async def look_soon(task_queue: procrastinate.App, look: str) -> None:
    """Queue the look, a task run every minute, at once, ahead of automatic work. Only a
    convenience: when it cannot be queued, or one is queued already, the next minute's look
    finds the same work."""
    try:
        await task_queue.configure_task(
            look, priority=USER_STARTED_PRIORITY, queueing_lock=look
        ).defer_async(timestamp=int(time.time()))
    except procrastinate.exceptions.AlreadyEnqueued:
        pass
    except Exception:
        logger.exception("Could not queue the look %s at once; the next minute's will", look)
