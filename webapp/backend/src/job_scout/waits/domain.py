"""Waits: why automatic work on a Provider, or for First Runs, waits instead of calling it.

Only automatic work waits: user-started work is always tried, and fails with the Provider's
reason when it refuses. Nothing waiting fails or is dropped; `llm_runs` holds its runs off
the queue while a wait covers them, and queues them again, in order, once it is lifted.

An account refusal (no credit, a spending limit, a bad key, or a rate limit that outlasts
every retry) places a wait on the Provider. One held call is tried every `TRY_EVERY`, and
at once when the user saves a key for the Provider or asks to try again; the wait is
lifted as soon as a call to the Provider goes through, whoever made it. The other reasons, a
Monthly Cap and the First Run Budget, are placed and lifted by what keeps those limits.
"""

import logging
import uuid
from datetime import datetime, timedelta

import procrastinate
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from job_scout import queue
from job_scout.llm.interface import Provider
from job_scout.waits.models import Wait

logger = logging.getLogger(__name__)

# How often one call is tried again while a Provider refuses calls because of the account
TRY_EVERY = timedelta(minutes=15)

# The task that tries one call for a wait on an account refusal once it is due, with the
# wait's id and the time it was due; what it tries is `llm_runs`'s, which registers it
TRY_TASK = "try_waiting_work"


def covers(wait: Wait, *, provider: Provider, first_run: bool) -> bool:
    """Whether the wait holds an automatic call to the Provider, for a First Run or not. A
    First Run's calls do not count toward a Monthly Cap, but toward the First Run Budget."""
    match wait.reason:
        case "account":
            return wait.provider == provider
        case "monthly_cap":
            return wait.provider == provider and not first_run
        case "first_run_budget":
            return first_run


async def of_owner(session: AsyncSession, owner_id: uuid.UUID) -> list[Wait]:
    """The owner's waits, the oldest first, locked against being lifted until the
    transaction ends. Taken before any run is locked, as every lock on a wait is."""
    return list(
        await session.scalars(
            select(Wait)
            .where(Wait.owner_id == owner_id)
            .order_by(Wait.id)
            .with_for_update(read=True)
            .execution_options(populate_existing=True)
        )
    )


async def account_refused(
    session: AsyncSession, *, owner_id: uuid.UUID, provider: Provider, detail: str, now: datetime
) -> Wait:
    """Place the wait for the Provider's refusal of the owner's account, or keep the one in
    place, with the Provider's latest words and the next call tried `TRY_EVERY` from now.
    Locked until the transaction ends; the caller commits, and schedules the next try."""
    wait_id = await session.scalar(
        insert(Wait)
        .values(
            owner_id=owner_id,
            reason="account",
            provider=provider,
            detail=detail,
            since=now,
            next_try_at=now + TRY_EVERY,
        )
        .on_conflict_do_update(
            index_elements=[Wait.owner_id, Wait.reason, Wait.provider],
            set_={"detail": detail, "next_try_at": now + TRY_EVERY},
        )
        .returning(Wait.id)
    )
    return await session.get_one(Wait, wait_id, with_for_update=True, populate_existing=True)


async def account_wait(
    session: AsyncSession, *, owner_id: uuid.UUID, provider: Provider
) -> Wait | None:
    """The wait on the Provider's refusal of the owner's account, if one is in place, locked
    until the transaction ends."""
    return await session.scalar(
        select(Wait)
        .where(Wait.owner_id == owner_id, Wait.reason == "account", Wait.provider == provider)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


async def locked(session: AsyncSession, wait_id: int) -> Wait | None:
    """The wait, locked until the transaction ends; None once it was lifted."""
    return await session.get(Wait, wait_id, with_for_update=True, populate_existing=True)


async def try_again(
    session: AsyncSession, task_queue: procrastinate.App, wait: Wait, now: datetime
) -> None:
    """Have the locked wait's call tried at once: the user asked to, or saved a key for the
    Provider. Commits the session."""
    wait.next_try_at = now
    await session.commit()
    await schedule_try(task_queue, wait)


async def schedule_try(task_queue: procrastinate.App, wait: Wait) -> None:
    """Put the wait's next try on the queue, for when it is due, ahead of automatic work. A
    try is for the time it was due: one whose time moved since does nothing."""
    at = wait.next_try_at
    if at is None:
        return
    try:
        await task_queue.configure_task(
            TRY_TASK, schedule_at=at, priority=queue.USER_STARTED_PRIORITY
        ).defer_async(wait_id=wait.id, at=at.isoformat())
    except Exception:
        # The next refusal, saved key or try the user asks for schedules it again
        logger.exception("Could not schedule the next try of wait %s", wait.id)


async def listed(session: AsyncSession, *, owner_id: uuid.UUID) -> list[Wait]:
    """The owner's waits in place, the oldest first."""
    found = await session.scalars(select(Wait).where(Wait.owner_id == owner_id).order_by(Wait.id))
    return list(found)


async def owned(session: AsyncSession, *, owner_id: uuid.UUID, wait_id: int) -> Wait | None:
    """One of the owner's waits, locked until the transaction ends; None once lifted."""
    wait = await locked(session, wait_id)
    return wait if wait is not None and wait.owner_id == owner_id else None
