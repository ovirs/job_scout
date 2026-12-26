"""Whether the background work can move at all: the worker's heartbeat, the slots it has taken, and
when each look for due work last ran. These belong to no owner."""

from datetime import datetime, timedelta
from typing import get_args

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from job_scout import queue
from job_scout.activity.procrastinate_tables import DOING, EVENTS, JOBS, SUCCEEDED, WORKERS
from job_scout.activity.schemas import Look, LookRead, WorkerRead

# A look runs every minute: one that last ran longer ago than this missed its turn
LOOK_LATE_AFTER = timedelta(minutes=2)

# Two looks may overlap, and end in another order than they were queued in: the last of these many
# to end is the last one. Far more than can overlap within the time a look is late after
LATEST_JOBS = 10

LOOKS: tuple[Look, ...] = get_args(Look.__value__)


async def worker(session: AsyncSession, *, slots: int, now: datetime) -> WorkerRead:
    last_heartbeat = await session.scalar(select(func.max(WORKERS.c.last_heartbeat)))
    alive_since = now - queue.WORKER_DEAD_AFTER
    busy = await session.scalar(
        select(func.count())
        .select_from(JOBS.join(WORKERS, WORKERS.c.id == JOBS.c.worker_id))
        .where(JOBS.c.status == DOING, WORKERS.c.last_heartbeat >= alive_since)
    )
    return WorkerRead(
        last_heartbeat=last_heartbeat,
        running=last_heartbeat is not None and last_heartbeat >= alive_since,
        busy=busy or 0,
        slots=slots,
    )


async def looks(session: AsyncSession, *, now: datetime) -> list[LookRead]:
    """When each look last ran, whether at its minute or asked for in between. Found among
    the newest jobs, since Procrastinate keeps only the last job it queued for the minute, which
    may still wait its turn."""
    found = []
    for look in LOOKS:
        latest = (
            select(JOBS.c.id)
            .where(JOBS.c.task_name == look, JOBS.c.status == SUCCEEDED)
            .order_by(JOBS.c.id.desc())
            .limit(LATEST_JOBS)
        )
        ran_at = await session.scalar(
            select(func.max(EVENTS.c.at)).where(
                EVENTS.c.job_id.in_(latest), EVENTS.c.type == SUCCEEDED
            )
        )
        late = ran_at is None or ran_at < now - LOOK_LATE_AFTER
        found.append(LookRead(look=look, last_ran_at=ran_at, late=late))
    return found
