"""Waits: why automatic work on a Provider or a model, or for First Runs, waits instead of
calling it.

Only automatic work waits: user-started work is always tried, and fails with the Provider's
reason when it refuses. Nothing waiting fails or is dropped; `llm_runs` holds its runs off
the queue while a wait covers them, and queues them again, in order, once it is lifted.

An account refusal (no credit, a spending limit, a bad key, or a rate limit that outlasts
every retry) places a wait on the Provider. One call it covers is tried once its next try is
due: `TRY_EVERY` after the last one, or at once when the user saves a key for the Provider
or asks to try again. The worker looks for tries due every minute, so a try is never lost.
The wait is lifted as soon as a call to the Provider that was sent after its latest refusal
goes through, whoever made it, and only then: a try that finds nothing to call leaves it in
place, for the work to come.
A model with no price places a wait on that model alone: its Provider's other models still
run. `llm_runs` places it as a run on the model would start, and lifts it once the model has a
price.
A Provider's Monthly Cap reached (see `settings.caps`) places a wait on the Provider, which
covers all its automatic calls but a First Run's. `llm_runs` places it as a run it covers would
start, and lifts it once the cap is reached no longer: the next month began, or the cap was
raised or turned off.
The First Run Budget spent (see `settings.caps` too) places a wait on no Provider, which covers
First Runs' calls on them all. It is placed and lifted the same way, but no month lifts it: only
the budget raised or turned off.
"""

import logging
import time
import uuid
from datetime import datetime, timedelta

import procrastinate
from sqlalchemy import case, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from job_scout import queue
from job_scout.llm.interface import Provider
from job_scout.waits.models import Wait, WaitReason

logger = logging.getLogger(__name__)

# How often one call is tried again while a Provider refuses calls because of the account
TRY_EVERY = timedelta(minutes=15)

# The task that tries one call for each wait on an account refusal whose try is due; what
# it tries is `llm_runs`'s, which registers it to run every minute, and at once when asked
TRY_TASK = "try_due_waits"

# The reasons that are a limit in dollars on what calls cost, reached (see `settings.caps`)
LIMITS: tuple[WaitReason, ...] = ("monthly_cap", "first_run_budget")


class NotTriedAgain(Exception):
    """Only a Provider refusing calls because of the account is tried again on request: the
    other reasons wait for a new month, a higher limit or a price."""


def covers(wait: Wait, *, provider: Provider, model: str, first_run: bool) -> bool:
    """Whether the wait holds an automatic call of the Provider's model, for a First Run or
    not. A First Run's calls do not count toward a Monthly Cap, but toward the First Run
    Budget."""
    match wait.reason:
        case "account":
            return wait.provider == provider
        case "monthly_cap":
            return wait.provider == provider and not first_run
        case "first_run_budget":
            return first_run
        case "no_price":
            return wait.provider == provider and wait.model == model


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
) -> tuple[Wait, bool]:
    """Place the wait for the Provider's refusal of the owner's account, or keep the one in
    place, refused now. Its next call is tried `TRY_EVERY` from now, unless a try is due
    already: one the user asked for, say, while this call was under way, which still comes
    at once. Whether it is due is read under the wait's lock, by the database's clock, which
    every try asked for is stamped with, so a try asked for a moment after `now` is never
    lost.

    A refusal stored after a later one (it took longer to reach the lock) changes nothing
    but keeps a due try due: the wait keeps the latest refusal's time, words and next try,
    so that a call sent before the latest refusal never lifts it (see `lifted_by`).

    Returns the wait, locked until the transaction ends, and whether its try is due; the
    caller commits."""
    due_now = Wait.next_try_at <= func.clock_timestamp()
    latest = Wait.refused_at.is_(None) | (Wait.refused_at < now)
    placed = await session.execute(
        insert(Wait)
        .values(
            owner_id=owner_id,
            reason="account",
            provider=provider,
            detail=detail,
            since=now,
            refused_at=now,
            next_try_at=now + TRY_EVERY,
        )
        .on_conflict_do_update(
            index_elements=[Wait.owner_id, Wait.reason, Wait.provider, Wait.model],
            set_={
                "detail": case((latest, detail), else_=Wait.detail),
                "refused_at": func.greatest(Wait.refused_at, now),
                "next_try_at": case(
                    (due_now, Wait.next_try_at),
                    (latest, now + TRY_EVERY),
                    else_=Wait.next_try_at,
                ),
            },
        )
        .returning(Wait.id, due_now)
    )
    wait_id, due = placed.one()
    wait = await session.get_one(Wait, wait_id, with_for_update=True, populate_existing=True)
    return wait, bool(due)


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


async def without_price(
    session: AsyncSession, *, owner_id: uuid.UUID, provider: Provider, model: str, now: datetime
) -> None:
    """Place the wait for the model's price, or keep the one in place; uncommitted. The caller
    has the owner's prices locked (see `model_prices`), so none is saved unseen meanwhile."""
    await session.execute(
        insert(Wait)
        .values(owner_id=owner_id, reason="no_price", provider=provider, model=model, since=now)
        .on_conflict_do_nothing()
    )


async def for_a_price(session: AsyncSession, owner_id: uuid.UUID | None = None) -> list[Wait]:
    """The waits for a model's price, the owner's or, with none given, every owner's; the
    oldest first, unlocked."""
    query = select(Wait).where(Wait.reason == "no_price").order_by(Wait.id)
    if owner_id is not None:
        query = query.where(Wait.owner_id == owner_id)
    return list(await session.scalars(query))


async def at_limit(
    session: AsyncSession,
    *,
    owner_id: uuid.UUID,
    provider: Provider,
    first_run: bool,
    now: datetime,
) -> None:
    """Place the wait for the limit in dollars that an automatic call of the Provider, for a
    First Run or not, counts toward, reached: the First Run Budget, or the Provider's Monthly
    Cap. Or keep the one in place; uncommitted."""
    reason: WaitReason = "first_run_budget" if first_run else "monthly_cap"
    await session.execute(
        insert(Wait)
        .values(
            owner_id=owner_id, reason=reason, provider=None if first_run else provider, since=now
        )
        .on_conflict_do_nothing()
    )


def for_limit(wait: Wait) -> bool:
    """Whether the wait is for a limit in dollars: a Monthly Cap or the First Run Budget."""
    return wait.reason in LIMITS


async def for_a_limit(session: AsyncSession) -> list[Wait]:
    """Every owner's waits for a Monthly Cap or the First Run Budget, the oldest first,
    unlocked."""
    return list(
        await session.scalars(select(Wait).where(Wait.reason.in_(LIMITS)).order_by(Wait.id))
    )


def lifted_by(wait: Wait, called_at: datetime) -> bool:
    """Whether a call sent then that went through lifts the wait: only one sent after the
    Provider last refused, which a slower call sent before cannot speak for."""
    return wait.reason == "account" and (wait.refused_at is None or wait.refused_at < called_at)


def due_by(wait: Wait, now: datetime) -> bool:
    """Whether the wait on an account refusal has its try due by then."""
    return wait.reason == "account" and wait.next_try_at is not None and wait.next_try_at <= now


def _is_due() -> ColumnElement[bool]:
    return (Wait.reason == "account") & (Wait.next_try_at <= func.clock_timestamp())


async def due(session: AsyncSession) -> list[int]:
    """Every owner's waits on an account refusal whose try is due, the oldest first, by
    the database's clock; unlocked, for `locked_if_due`."""
    return list(await session.scalars(select(Wait.id).where(_is_due()).order_by(Wait.id)))


async def locked_if_due(session: AsyncSession, wait_id: int) -> Wait | None:
    """The wait, locked until the transaction ends, if its try is still due once the lock
    is taken; None once it is not: another look tried it meanwhile, say."""
    return await session.scalar(
        select(Wait)
        .where(Wait.id == wait_id, _is_due())
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def refused_since_its_try(wait: Wait) -> bool:
    """Whether the wait on an account refusal was refused again after a call was last picked to
    try it with. Its next try is then `TRY_EVERY` from that refusal; else from the picking,
    which only comes later than the refusal before it."""
    return (
        wait.refused_at is not None
        and wait.next_try_at is not None
        and wait.next_try_at <= wait.refused_at + TRY_EVERY
    )


async def ask_for_a_try(session: AsyncSession, wait: Wait) -> None:
    """Make the locked wait's try due at once, stamped by the database's clock, which a
    refusal under way compares it with (see `account_refused`). Uncommitted."""
    wait.next_try_at = await session.scalar(select(func.clock_timestamp()))


async def try_again(session: AsyncSession, task_queue: procrastinate.App, wait: Wait) -> None:
    """Have the locked wait's call tried at once, as the user asked. Commits the session.
    Raises `NotTriedAgain` for a wait of another reason than an account refusal."""
    if wait.reason != "account":
        raise NotTriedAgain
    await ask_for_a_try(session, wait)
    await session.commit()
    await try_soon(task_queue)


async def key_saved(session: AsyncSession, *, owner_id: uuid.UUID, provider: Provider) -> bool:
    """The owner saved a key for the Provider: while it refuses calls because of the
    account, one call is tried at once, with the new key. Uncommitted; returns whether to
    call `try_soon` once the caller commits."""
    wait = await account_wait(session, owner_id=owner_id, provider=provider)
    if wait is None:
        return False
    await ask_for_a_try(session, wait)
    return True


async def try_soon(task_queue: procrastinate.App) -> None:
    """Look for tries due at once, ahead of automatic work, rather than at the next minute.
    Only a convenience: when it cannot be queued, or one is queued already, the next minute's
    look finds them all the same."""
    try:
        await task_queue.configure_task(
            TRY_TASK, priority=queue.USER_STARTED_PRIORITY, queueing_lock=TRY_TASK
        ).defer_async(timestamp=int(time.time()))
    except procrastinate.exceptions.AlreadyEnqueued:
        pass
    except Exception:
        logger.exception("Could not queue a look for tries due; the next minute's will look")


async def listed(session: AsyncSession, *, owner_id: uuid.UUID) -> list[Wait]:
    """The owner's waits in place, the oldest first."""
    found = await session.scalars(select(Wait).where(Wait.owner_id == owner_id).order_by(Wait.id))
    return list(found)


async def owned(session: AsyncSession, *, owner_id: uuid.UUID, wait_id: int) -> Wait | None:
    """One of the owner's waits, locked until the transaction ends; None once lifted."""
    wait = await session.get(Wait, wait_id, with_for_update=True, populate_existing=True)
    return wait if wait is not None and wait.owner_id == owner_id else None
