"""The LLM run: one lifecycle for every background task that calls the LLM.

A feature stores a queued run in its own table (with the `LlmRun` columns) and hands
it here with its `LlmRunTask`, which only gathers the inputs, calls the LLM and records
the result. This module owns the rest:

- queueing: a run the user starts takes the model choice they gave, or else the one it
  was queued with before (a run queued again in place) or its step's default, and is
  refused when that cannot be used; a run that starts on its own takes its step's
  default. It is enqueued after the commit that stores it; a run that starts on its own
  whose default cannot be used, or a run whose enqueue fails, is failed at once, so the
  user can fix Settings or retry it;
- the order: user-started runs start before every automatic one waiting, and automatic
  ones start with the check of a board, which a pull waits for, then with the newest
  published posting;
- skipping: a run is skipped, not failed, when its task no longer wants it as its turn
  comes (the posting changed, say), and an automatic one also when its posting closed
  before it started, or when the user starts a run of the same thing while it waits;
- the status, from queued to running to done, failed or skipped, and its timestamps;
- attempts: a failed call, or an unexpected error, is retried on the queue, the run queued
  again until then, and only the last attempt's failure is stored; a call the Provider
  rejected as invalid, or refused because of the account, is not retried, since the same
  request would be refused again; a call its adapter put off unmade, for its own pacing, is
  no attempt: the run is queued again for later, in its place;
- waiting (see `waits`): an automatic run that a wait covers is not called but waits, off the
  queue, held by that wait; one whose call the Provider refused because of the account, or
  put off for its rate limit past every retry, places a wait on the Provider and waits too.
  A user-started run never waits: it is called, and fails with the Provider's reason, which
  places the wait all the same. Once the wait's try is due (every `TRY_EVERY`, or at once
  when asked), one run it covers, held or still waiting its turn, the newest published, is
  queued as the call tried, which is never retried for a rate limit; a try counts only once
  its call is made, so when that run ends before it, however it does, the next look tries
  another; the wait is lifted
  once a call to the Provider sent after its latest refusal goes through, and only then,
  and the runs it held are queued again in order. A run tried or queued again is put on the
  queue before the commit that queues it, so a queue failing for a moment leaves it held,
  never failed nor queued with no task;
- prices (see `model_prices`): an automatic run on a model with no price waits for it, since
  what its call would cost is unknown, while other models of the same Provider go on; the wait
  ends once the model has a price. A user-started run is called all the same;
- limits in dollars (see `settings.caps`): each attempt of an automatic run asks, in the
  transaction that marks it running, whether the limit its call counts toward is reached, and if
  so waits: the First Run Budget for a First Run's, else its Provider's Monthly Cap. The wait
  ends once the limit is reached no longer: raised, say, or, for a cap, the next month having
  begun. A user-started run is called all the same, and counts toward the cap;
- refusals: the task may refuse a run before the call (an input is missing) or after it
  (its target no longer takes the result), failing it without a retry;
- the Provider: every attempt calls the run's model choice with the run owner's key for
  its Provider, read afresh, so a replaced key takes effect on the next attempt; a run
  whose owner has no key is failed without a retry;
- what follows: once a run ends, done or failed, or is held or put off, the looks its task
  names for the work that follows it are queued at once, rather than at their next minute;
- usage: every call a Provider answered is recorded with the tokens it used and their cost at
  the model's price when it was sent, unknown without one (see `llm_usage`), whatever
  became of it: retried, refused, malformed, or answered after its run stopped being under
  way; an attempt that makes several calls, such as Screening's two Decisions requests,
  records each before it makes the next, which may not be made if its limit is reached;
- one policy for runs under way: a feature never starts a second run of the same thing
  while one is under way, unless that one is an automatic run still waiting, in the queue or
  held by a wait, which the user's replaces, or is stuck: its worker died, say. A run
  waiting in the queue, or held, is not stuck, however long it waits. A stuck run is failed
  and replaced, or requeued in place.

No transaction is held open while the LLM call runs. The owner's prices are always locked before
a wait, and a wait before the runs it may hold, so that holding, refusing and lifting never
deadlock.
"""

import logging
import uuid
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, Protocol, runtime_checkable

import procrastinate
from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from job_scout import queue
from job_scout.config import Settings
from job_scout.job_postings import domain as job_postings
from job_scout.job_postings.models import JobPosting
from job_scout.llm.interface import (
    STEPS,
    Connect,
    Failure,
    FailureKind,
    Llm,
    ModelChoice,
    ModelLister,
    Outcome,
    Provider,
    Step,
)
from job_scout.llm_runs.models import LlmRun, RunFailureKind
from job_scout.llm_usage import domain as llm_usage
from job_scout.llm_usage.domain import CallContext
from job_scout.llm_usage.models import CallStep
from job_scout.model_prices import domain as model_prices
from job_scout.model_prices.domain import Prices
from job_scout.settings import caps
from job_scout.settings import domain as provider_settings
from job_scout.waits import domain as waits
from job_scout.waits.models import Wait

logger = logging.getLogger(__name__)

# A failed call of these kinds fails the run at once: the Provider refused the request as
# invalid, or every call because of the account, and would refuse it again
NOT_RETRIED: frozenset[FailureKind] = frozenset({"rejected", "account"})

# The failures of a call the Provider answered, so that its account took the call
ANSWERED: frozenset[FailureKind] = frozenset({"refusal", "malformed"})

# A run calls the LLM at most this many times before it records the failure
ATTEMPTS = 3

# A run whose attempt has been running for longer than this is stuck: its worker died, say.
# Well above the longest an attempt takes. So is a run queued for longer than this that the
# queue no longer holds: well above the time it takes to enqueue one, or to start it.
STUCK_AFTER = timedelta(hours=1)

UNDER_WAY = ("queued", "running", "waiting")

# Under way on the queue: waiting for a worker, or at one
ON_THE_QUEUE = ("queued", "running")

# No longer under way
ENDED = ("done", "failed", "skipped")

# The priority of the call tried for a wait, and of a board's check: ahead of every other
# automatic run
TRY_PRIORITY = BOARD_PRIORITY = queue.USER_STARTED_PRIORITY - 1


@dataclass(frozen=True)
class Refusal:
    """Why a task will not run, or not store its result: the run fails, with no retry."""

    kind: RunFailureKind
    reason: str


class LlmRunTask[R: LlmRun, I, T](Protocol):
    """What a feature supplies for its runs: how to gather the inputs, call the LLM and
    record the result. The lifecycle does the rest."""

    @property
    def run_type(self) -> type[R]:
        """The table its runs are stored in."""
        ...

    @property
    def step(self) -> CallStep:
        """The step it calls: an LLM step, whose default model choice its runs take unless
        given one; or a Decisions step, whose runs are always queued with their choice."""
        ...

    @property
    def follow_ups(self) -> tuple[str, ...]:
        """The looks (see `queue.look_soon`) for the work that may follow one of its runs,
        queued at once each time an attempt of one ends without a retry."""
        ...

    async def posting(self, session: AsyncSession, run: R) -> JobPosting | None:
        """The Job Posting the run is about, if any: an automatic run waits its turn by when
        the posting was published, and is skipped once it closes."""
        ...

    async def still_wanted(self, session: AsyncSession, run: R) -> bool:
        """Whether the run is still wanted as its turn comes, user-started or automatic, or
        as the wait holding an automatic one resumes it; one that is not is skipped, without
        a call. Read in the transaction that would mark it running."""
        ...

    async def gather(self, session: AsyncSession, run: R) -> I | Refusal:
        """What the run is made from, read in the transaction that marks it running; or why
        it cannot run. Called afresh on every attempt."""
        ...

    async def call(self, llm: Llm, inputs: I) -> Outcome[T]:
        """The LLM call, with the answer checked: a result failing a check is a failure."""
        ...

    async def record(self, session: AsyncSession, run: R, inputs: I, result: T) -> Refusal | None:
        """Store the result on the run, in the transaction that marks it done; or why it no
        longer can, storing nothing."""
        ...


@dataclass(frozen=True)
class Unqueued:
    """Postings whose automatic work is due but not queued yet, since the look that queues it
    keeps to a number under way: the model choice their runs will call, and whether they belong
    to a First Run."""

    job_posting_ids: frozenset[int]
    choice: ModelChoice
    first_run: bool


@runtime_checkable
class QueuesUpToANumber(Protocol):
    """A task whose look queues runs only up to a number under way at once. Those a wait holds
    count among them, so the work due beyond them waits as well, with no run to show for it."""

    async def unqueued(self, session: AsyncSession, owner_id: uuid.UUID) -> list[Unqueued]:
        """The owner's work due and not queued yet."""
        ...


class RunUnderWay(Exception):
    """A run of the same thing is queued or running, and neither stuck nor to be replaced."""


class RunBusy(RunUnderWay):
    """A run of the same thing is locked: its worker is starting or ending it, or it is being
    queued again or held. What becomes of it shows within a moment, once that commits."""


class NotRetryable(Exception):
    """Only a failed or a stuck run can be requeued."""


class LlmCallFailed(Exception):
    """Raised to have the queue retry a run whose LLM call failed."""


# Any task, whatever its run, inputs and result
type AnyTask = LlmRunTask[Any, Any, Any]

# A task body: the queue's context for it, and what `commit_and_enqueue` queued it with; a
# run put off (see `_put_off`) is queued with the attempts it made before too
type TaskBody = Callable[[procrastinate.JobContext, int, str, int], Awaitable[None]]

# The body of a task run every minute: the queue's context for it, and the time it was queued
# for
type LookBody = Callable[[procrastinate.JobContext, int], Awaitable[None]]

# How often the worker looks for waits whose try is due, for models that got a price, and for
# Monthly Caps and First Run Budgets no longer reached
EVERY_MINUTE = "* * * * *"


def register(task_queue: procrastinate.App, settings: Settings, tasks: Iterable[AnyTask]) -> None:
    """Register each task on the queue, retried up to `ATTEMPTS` runs in all, and, every minute,
    the task that tries a call for each wait due, and those that resume what waited for a price
    and what a Monthly Cap or the First Run Budget held. Every run table is one of these tasks'."""
    retry = procrastinate.RetryStrategy(
        max_attempts=ATTEMPTS - 1,  # retries after the first run
        wait=settings.llm_retry_wait_seconds,
    )
    every = list(tasks)
    for task in every:
        task_queue.task(name=task.run_type.task_name, pass_context=True, retry=retry)(
            _task_body(task, every)
        )
    for name, look in (
        (waits.TRY_TASK, try_due_waits),
        (queue.PRICED_WORK_TASK, resume_priced_work),
        (queue.CAPPED_WORK_TASK, resume_capped_work),
    ):
        looks = task_queue.task(name=name, pass_context=True, queueing_lock=name)(
            _look_body(look, every)
        )
        task_queue.periodic(cron=EVERY_MINUTE, priority=queue.USER_STARTED_PRIORITY)(looks)


def _task_body(task: AnyTask, every: Sequence[AnyTask]) -> TaskBody:
    async def body(
        context: procrastinate.JobContext, run_id: int, queued_at: str, earlier_attempts: int = 0
    ) -> None:
        queued = datetime.fromisoformat(queued_at)
        await execute(context, task, run_id, queued, every, earlier_attempts=earlier_attempts)

    return body


def _look_body(
    look: Callable[[procrastinate.JobContext, Sequence[AnyTask]], Awaitable[None]],
    every: Sequence[AnyTask],
) -> LookBody:
    async def body(context: procrastinate.JobContext, timestamp: int) -> None:
        await look(context, every)

    return body


async def commit_and_enqueue(
    session: AsyncSession,
    task_queue: procrastinate.App,
    lister: ModelLister,
    task: AnyTask,
    *runs: LlmRun,
) -> None:
    """Give each queued run with no model choice its step's default, commit the session,
    which holds the runs, then put each on the queue. A run the user started has its
    choice already, from `choose`.

    A run whose default cannot be used is failed at once, pointing to Settings, and never
    queued: it never switches to another model. A run whose enqueue fails is failed with
    the reason, so the user can retry it rather than wait for it to count as stuck.

    An automatic run keeps its place by its posting's published date as it is now, to the
    second; those given together are in order within a second too, after any the user started.
    """
    for run in runs:
        if run.requested is None:
            await _choose_default(session, lister, task.step, run)
    await commit_and_enqueue_chosen(session, task_queue, task, *runs)


async def commit_and_enqueue_chosen(
    session: AsyncSession, task_queue: procrastinate.App, task: AnyTask, *runs: LlmRun
) -> None:
    """`commit_and_enqueue`, for runs that have their model choice already, as a Decisions
    step's always do: no default is taken, so no model lister is needed."""
    published = [await _published_at(session, task, run) for run in runs]
    await session.commit()
    in_order = sorted(
        zip(runs, published, strict=True),
        key=lambda entry: (
            not entry[0].automatic,
            entry[1] or datetime.min.replace(tzinfo=UTC),
        ),
        reverse=True,  # which leaves equals, such as every user-started run, in their order
    )
    for run, published_at in in_order:
        if run.status != "queued":
            continue
        await _defer(session, task_queue, run, _priority(run, published_at))


def _priority(run: LlmRun, published_at: datetime | None) -> int:
    """The run's place on the queue: an automatic one by its posting's published date,
    or a board's check ahead of those, behind every run the user started."""
    if not run.automatic:
        return queue.USER_STARTED_PRIORITY
    return BOARD_PRIORITY if run.board is not None else queue.automatic_priority(published_at)


async def _defer(
    session: AsyncSession,
    task_queue: procrastinate.App,
    run: LlmRun,
    priority: int,
    *,
    after_seconds: float | None = None,
    earlier_attempts: int = 0,
) -> None:
    """Put a queued run, committed, on the queue at the priority; fail it with the reason
    when that fails, so the user can retry it rather than wait for it to count as stuck. Only
    if it is still queued as it was: a try for a wait may have queued it again meanwhile,
    with a task of its own."""
    queued_at = run.queued_at
    try:
        await _enqueue(
            task_queue,
            run,
            priority,
            after_seconds=after_seconds,
            earlier_attempts=earlier_attempts,
        )
    except Exception as error:
        logger.exception("Could not queue run %s of %s", run.id, run.task_name)
        await session.refresh(run, with_for_update=True)
        if run.status == "queued" and run.queued_at == queued_at:
            _fail(run, "error", f"Could not queue the run: {error!r}")
        await session.commit()


async def _published_at(session: AsyncSession, task: AnyTask, run: LlmRun) -> datetime | None:
    """When an automatic run's posting was published, which its turn goes by."""
    posting = await task.posting(session, run) if run.automatic else None
    return None if posting is None else job_postings.published_at(posting)


async def choose(
    session: AsyncSession,
    lister: ModelLister,
    task: AnyTask,
    run: LlmRun,
    given: ModelChoice | None,
) -> None:
    """Store on a queued run the user started the model choice it calls, before
    `commit_and_enqueue`: the one given; without one, the one it was queued with before,
    for a run queued again in place; else its step's default.

    Raises `settings.NotUsable` when the choice given cannot be used, and
    `settings.NoUsableChoice` when the one taken without it cannot; the caller then
    commits nothing.
    """
    step = _llm_step(task.step)
    if step is None:
        raise provider_settings.NoUsableChoice("Only an LLM step's runs take a model choice")
    run.requested = await provider_settings.run_choice(
        session,
        lister,
        owner_id=run.owner_id,
        step=step,
        given=given,
        kept=run.requested,
    )


async def _choose_default(
    session: AsyncSession, lister: ModelLister, step: CallStep, run: LlmRun
) -> None:
    """Store the step's default on the run as its choice; fail it, without a call, when the
    default cannot be used, or the step is not an LLM step and so has none."""
    llm_step = _llm_step(step)
    if llm_step is None:
        _refuse(run, Refusal("missing_input", "The run was queued with no model chosen"))
        return
    default = await provider_settings.default(session, lister, owner_id=run.owner_id, step=llm_step)
    run.requested = default.choice
    if default.problem is not None:
        _refuse(
            run,
            Refusal(
                "missing_input",
                f"The default model for this step cannot be used: {default.problem}."
                " Choose another in Settings",
            ),
        )


def _llm_step(step: CallStep) -> Step | None:
    """The LLM step, if the step is one, which has a default model choice."""
    return next((each for each in STEPS if each == step), None)


async def execute[R: LlmRun, I, T](
    context: procrastinate.JobContext,
    task: LlmRunTask[R, I, T],
    run_id: int,
    queued_at: datetime,
    every: Sequence[AnyTask],
    *,
    earlier_attempts: int = 0,
) -> None:
    """One attempt of the run queued then: gather, call the LLM, record. A run no longer
    under way on the queue, done or failed or skipped or held or replaced as stuck, is left
    as it is, and so is one queued again since, which has a task of its own. `every` is
    every task registered, whose runs a wait lifted by this run's call may hold.

    An unexpected error anywhere (a bug, say) is retried like a failed call, and the last
    attempt's is stored, so it never leaves the run under way for good. Until its next
    attempt the run is queued again, since it may wait behind many others.
    """
    sessions: async_sessionmaker[AsyncSession] = context.additional_context["sessions"]
    connect: Connect = context.additional_context["connect"]
    attempts = _attempts_made(context, earlier_attempts)
    last_attempt = attempts >= ATTEMPTS - 1
    task_queue = _task_queue(context)
    try:
        attempt = await _start(sessions, task, run_id, queued_at)
        if isinstance(attempt, _Unmade):
            await _give_back_try(sessions, attempt.wait_id)
        elif attempt is not None:
            await _finish(
                sessions, connect, task_queue, task, run_id, queued_at, attempt, attempts, every
            )
    except Exception as error:
        async with sessions.begin() as session:
            run = await _locked_if_under_way(session, task, run_id, queued_at)
            if run is not None and not last_attempt:
                run.status = "queued"
                run.started_at = None
                retried = True
            else:
                if run is not None:
                    run.provider = run.model = run.prompt_version = None
                    _fail(run, "error", f"Unexpected error: {error!r}")
                retried = False
        if retried:
            raise
    await _follow_up(task_queue, task)


async def _follow_up(task_queue: procrastinate.App, task: AnyTask) -> None:
    """Ask for the looks for the work that may follow the task's run, which never fail."""
    for look in task.follow_ups:
        await queue.look_soon(task_queue, look)


@dataclass(frozen=True)
class _Attempt[I]:
    """An attempt under way: what it calls the LLM with, and what its call is made for."""

    inputs: I
    choice: ModelChoice
    api_key: str
    call: CallContext
    # The wait it is the call tried for, if it is
    tried_for: int | None


@dataclass(frozen=True)
class _Unmade:
    """The call tried for this wait was never made: another wait holds its run."""

    wait_id: int


@dataclass(frozen=True)
class _AtItsLimit:
    """The run may not start, the limit its call counts toward reached (see `caps.reached`), and
    no wait holds it yet."""

    owner_id: uuid.UUID
    provider: Provider
    first_run: bool


async def _start[R: LlmRun, I, T](
    sessions: async_sessionmaker[AsyncSession],
    task: LlmRunTask[R, I, T],
    run_id: int,
    queued_at: datetime,
) -> _Attempt[I] | _Unmade | None:
    """Mark the run running and gather what it needs; None when it ends without a call, is
    held by a wait, or is not this task's to run; `_Unmade` when it is held though it was the
    call tried for another wait.

    A limit found reached has its wait placed, and the start is then made again, to be held by
    it, or to go on when the limit was raised in between."""
    while isinstance(
        started := await _start_within_limits(sessions, task, run_id, queued_at), _AtItsLimit
    ):
        await _wait_at_the_limit(sessions, started)
    return started


async def _start_within_limits[R: LlmRun, I, T](
    sessions: async_sessionmaker[AsyncSession],
    task: LlmRunTask[R, I, T],
    run_id: int,
    queued_at: datetime,
) -> _Attempt[I] | _Unmade | _AtItsLimit | None:
    """`_start`, leaving the run as it is when the limit its call counts toward is reached with
    no wait for it in place. The limit is asked about here, once every lock is held, and nowhere
    before: so whatever this waited for, a cost filled in by a price saved or a wait lifted
    since, is counted."""
    async with sessions.begin() as session:
        unlocked = await session.get_one(task.run_type, run_id)
        # Before the waits, and those before the run
        prices = await model_prices.read(session, owner_id=unlocked.owner_id, lock=True)
        if _lacks_a_price(prices, unlocked):
            await _wait_for_a_price(session, unlocked)
        owner_waits = await waits.of_owner(session, unlocked.owner_id)
        run = await _locked_if_under_way(session, task, run_id, queued_at)
        if run is None:
            return None
        posting = await task.posting(session, run)
        closed = run.automatic and posting is not None and posting.closed_at is not None
        if closed or not await task.still_wanted(session, run):
            _skip(run)
            return None
        first_run = _in_first_run(run, posting)
        at_limit = await _limit_to_wait_for(session, owner_waits, run, first_run)
        if at_limit is not None:
            return at_limit
        wait = _held_by(owner_waits, run, first_run)
        if wait is not None:
            tried_for = run.wait_id
            _hold(run, wait)
            return None if tried_for is None else _Unmade(tried_for)
        run.started_at = _now()
        gathered = await task.gather(session, run)
        if isinstance(gathered, Refusal):
            _refuse(run, gathered)
            return None
        choice = run.requested
        if choice is None:
            _refuse(
                run, Refusal("missing_input", "The run has no model chosen: choose one in Settings")
            )
            return None
        # From here on a try counts as made: with no key, no other run could make it either
        run.status = "running"
        api_key = await _api_key(session, run.owner_id, choice.provider)
        if isinstance(api_key, Refusal):
            _refuse(run, api_key)
            return None
        call = call_context(task.step, run, posting)
        return _Attempt(gathered, choice, api_key, call, tried_for=run.wait_id)


def call_context(step: CallStep, run: LlmRun, posting: JobPosting | None) -> CallContext:
    """What the run's calls, about the posting if any, are made for."""
    board = run.board
    return CallContext(
        owner_id=run.owner_id,
        step=step,
        job_posting_id=None if posting is None else posting.id,
        automatic=run.automatic,
        first_run=_in_first_run(run, posting),
        watchlist_entry_id=None if board is None else board.watchlist_entry_id,
    )


def _in_first_run(run: LlmRun, posting: JobPosting | None) -> bool:
    """Whether the run, about the posting if any, belongs to a First Run: only automatic work
    does, on a posting or a board it brought in."""
    if not run.automatic:
        return False
    if run.board is not None:
        return run.board.in_first_run
    return posting is not None and posting.in_first_run


async def _limit_to_wait_for(
    session: AsyncSession, owner_waits: list[Wait], run: LlmRun, first_run: bool
) -> _AtItsLimit | None:
    """The limit an automatic run's call would count toward, if it is reached and no wait for it
    is in place yet."""
    choice = run.requested
    if not run.automatic or choice is None:
        return None
    if any(
        waits.for_limit(each)
        and waits.covers(each, provider=choice.provider, model=choice.model, first_run=first_run)
        for each in owner_waits
    ):
        return None
    if not await caps.reached(
        session, owner_id=run.owner_id, provider=choice.provider, first_run=first_run
    ):
        return None
    return _AtItsLimit(run.owner_id, choice.provider, first_run)


async def _wait_at_the_limit(sessions: async_sessionmaker[AsyncSession], at: _AtItsLimit) -> None:
    """Place the wait for the limit, unless one is in place or it is reached no longer. In a
    transaction of its own, since the one that found it reached has locked the run, and waits
    come before runs."""
    async with sessions.begin() as session:
        if await caps.reached(
            session, owner_id=at.owner_id, provider=at.provider, first_run=at.first_run
        ):
            await waits.at_limit(
                session,
                owner_id=at.owner_id,
                provider=at.provider,
                first_run=at.first_run,
                now=_now(),
            )


def _lacks_a_price(prices: Prices, run: LlmRun) -> bool:
    """Whether the run may not call its model for want of its price: only automatic work."""
    choice = run.requested
    return run.automatic and choice is not None and not prices.priced(choice.provider, choice.model)


async def _wait_for_a_price(session: AsyncSession, run: LlmRun) -> None:
    """Place the wait for the price of the run's model, unless one is in place."""
    choice = run.requested
    if choice is not None:
        await waits.without_price(
            session,
            owner_id=run.owner_id,
            provider=choice.provider,
            model=choice.model,
            now=_now(),
        )


def _held_by(owner_waits: list[Wait], run: LlmRun, first_run: bool) -> Wait | None:
    """The wait that holds the run, if it is automatic and one covers its call; never the
    wait it is the call tried for. One on an account refusal only when no other does, since it
    would otherwise try the run in vain."""
    choice = run.requested
    if not run.automatic or choice is None:
        return None
    others = [wait for wait in owner_waits if wait.id != run.wait_id]
    return _holding(others, choice, first_run)


def _holding(owner_waits: Iterable[Wait], choice: ModelChoice, first_run: bool) -> Wait | None:
    """The wait that holds an automatic call of the choice, for a First Run or not, if one
    does: the oldest, one on an account refusal last."""
    covering = [
        wait
        for wait in owner_waits
        if waits.covers(wait, provider=choice.provider, model=choice.model, first_run=first_run)
    ]
    return min(covering, key=lambda wait: wait.reason == "account", default=None)


async def _finish[R: LlmRun, I, T](
    sessions: async_sessionmaker[AsyncSession],
    connect: Connect,
    task_queue: procrastinate.App,
    task: LlmRunTask[R, I, T],
    run_id: int,
    queued_at: datetime,
    attempt: _Attempt[I],
    attempts: int,
    every: Sequence[AnyTask],
) -> None:
    """Call the LLM, record the call, and record what it answered on the run, `attempts`
    attempts having been made before this one. Raises
    `LlmCallFailed` for a failure to retry. A refusal because of the account places the
    wait on the Provider, which holds the run if it is automatic; a call that went through
    lifts it."""
    llm = connect(attempt.choice, attempt.api_key, attempt.call.owner_id)
    called_at = _now()
    outcome = await task.call(llm, attempt.inputs)
    # Before anything else, in a transaction of its own, so that nothing undoes it
    await record_call(sessions, attempt.call, attempt.choice, outcome, called_at)
    result = outcome.result
    if isinstance(result, Failure) and result.put_off_for is not None:
        await _put_off(sessions, task_queue, task, run_id, queued_at, result.put_off_for, attempts)
        return
    if isinstance(result, Failure) and _retried(result, attempt, attempts >= ATTEMPTS - 1):
        raise LlmCallFailed(result.reason)
    refused = _refused_for_the_account(result)
    async with sessions.begin() as session:
        wait = None
        due = False
        if refused is not None:  # locked before the run
            wait, due = await waits.account_refused(
                session,
                owner_id=attempt.call.owner_id,
                provider=attempt.choice.provider,
                detail=refused.reason,
                now=_now(),
            )
        run = await _locked_if_under_way(session, task, run_id, queued_at)
        if run is not None:
            await _store(session, task, run, attempt, outcome, wait)
    if due:
        await waits.try_soon(task_queue)  # asked for while this call was under way
    elif wait is None and _went_through(outcome):
        await _lift(sessions, task_queue, every, attempt, called_at)


async def _put_off[R: LlmRun](
    sessions: async_sessionmaker[AsyncSession],
    task_queue: procrastinate.App,
    task: LlmRunTask[R, Any, Any],
    run_id: int,
    queued_at: datetime,
    seconds: float,
    attempts: int,
) -> None:
    """Queue the run again, in its place, to start in `seconds`: its adapter put its call
    off, unmade, so the attempt counts for nothing, and the `attempts` made before it still
    count. Its task ends, freeing the worker's slot for other work meanwhile."""
    async with sessions() as session:
        run = await _locked_if_under_way(session, task, run_id, queued_at)
        if run is None:
            return
        priority = _priority(run, await _published_at(session, task, run))
        run.status = "queued"
        run.queued_at = _now()
        run.started_at = None
        await session.commit()
        await _defer(
            session, task_queue, run, priority, after_seconds=seconds, earlier_attempts=attempts
        )


def _retried(failure: Failure, attempt: _Attempt[Any], last_attempt: bool) -> bool:
    """Whether the failed call is tried again on the queue: not when no retry would help,
    nor after the last attempt; and the call tried for a wait is tried once for a rate
    limit, which keeps refusing it."""
    if failure.kind in NOT_RETRIED or last_attempt:
        return False
    return not (attempt.tried_for is not None and failure.kind == "rate_limited")


async def _store[R: LlmRun, I, T](
    session: AsyncSession,
    task: LlmRunTask[R, I, T],
    run: R,
    attempt: _Attempt[I],
    outcome: Outcome[T],
    wait: Wait | None,
) -> None:
    """Store what the call answered on the run: its result, its failure, or, for an
    automatic run whose call `wait` was placed for, the wait holding it."""
    run.provider = outcome.provider
    run.model = outcome.model
    run.prompt_version = outcome.prompt_version
    result = outcome.result
    if isinstance(result, Failure):
        if wait is not None and run.automatic:
            _hold(run, wait)
        else:
            _fail(run, result.kind, result.reason)
        return
    refusal = await task.record(session, run, attempt.inputs, result)
    if refusal is not None:
        _fail(run, refusal.kind, refusal.reason)
        return
    _end(run, "done")
    run.failure_kind = run.failure_reason = None


def _refused_for_the_account(result: object) -> Failure | None:
    """The failure, if the Provider refused the call because of the account, or kept putting
    it off for its rate limit until no attempt was left: a rate limit is retried first,
    unless the call is the one tried for a wait (see `_retried`)."""
    if isinstance(result, Failure) and result.kind in ("account", "rate_limited"):
        return result
    return None


def _went_through(outcome: Outcome[Any]) -> bool:
    """Whether the Provider answered the call, or an earlier one of the attempt, so that its
    account takes calls."""
    result = outcome.result
    answered = not isinstance(result, Failure) or result.kind in ANSWERED
    return outcome.earlier_answered or (answered and outcome.usage is not None)


async def record_call(
    sessions: async_sessionmaker[AsyncSession],
    context: CallContext,
    choice: ModelChoice,
    outcome: Outcome[Any],
    called_at: datetime,
) -> None:
    """Record a call the Provider answered, committed, so that it counts for every worker at
    once; without an answer there is no usage to record. It was sent at `called_at`, unless its
    outcome says when. The lifecycle records the last call of each attempt; a task that goes on
    to another call in the same attempt records the one before itself, before it goes on."""
    if outcome.usage is None:
        return
    result = outcome.result
    async with sessions.begin() as session:
        await llm_usage.record(
            session,
            context,
            choice=choice,
            model=outcome.model,
            called_at=outcome.called_at or called_at,
            outcome=result.kind if isinstance(result, Failure) else "ok",
            usage=outcome.usage,
        )


async def _api_key(session: AsyncSession, owner_id: uuid.UUID, provider: Provider) -> str | Refusal:
    """The owner's key for the Provider, read afresh for each attempt; or a refusal
    pointing to Settings when they have none."""
    api_key = await provider_settings.api_key(session, owner_id=owner_id, provider=provider)
    if api_key is None:
        name = provider_settings.PROVIDER_NAMES[provider]
        return Refusal("missing_input", f"There is no API key for {name}: add one in Settings")
    return api_key


async def _locked_if_under_way[R: LlmRun](
    session: AsyncSession,
    task: LlmRunTask[R, Any, Any],
    run_id: int,
    queued_at: datetime,
) -> R | None:
    """The run queued then, locked until the transaction ends; None once it is no longer
    under way on the queue (a held run has no task), or was queued again since."""
    run = await session.get_one(task.run_type, run_id, with_for_update=True, populate_existing=True)
    if run.status not in ON_THE_QUEUE or run.queued_at != queued_at:
        return None
    return run


@dataclass(frozen=True)
class _Held:
    """A run a wait holds, when its posting was published, which its turn goes by, and whether
    it belongs to a First Run."""

    run: LlmRun
    published_at: datetime | None
    first_run: bool


async def try_due_waits(context: procrastinate.JobContext, every: Sequence[AnyTask]) -> None:
    """Try a call for each wait on an account refusal whose try is due (see `_try`), or was
    never made (see `_give_back`). One that cannot be tried now stays due, for the next look."""
    sessions: async_sessionmaker[AsyncSession] = context.additional_context["sessions"]
    task_queue = _task_queue(context)
    for run_type in _run_types(every):
        try:
            await _give_back(sessions, run_type)
        except Exception:
            logger.exception("Could not make due the tries %s left unmade", run_type.task_name)
    async with sessions() as session:
        due = await waits.due(session)
    for wait_id in due:
        try:
            await _try(sessions, task_queue, every, wait_id)
        except Exception:
            logger.exception("Could not try a call for wait %s; the next look tries again", wait_id)


async def _give_back(sessions: async_sessionmaker[AsyncSession], run_type: type[LlmRun]) -> None:
    """Make due again each try whose run, of the table, ended while waiting its turn, with no
    call made for it, or one that got no answer: skipped as its turn came, say. Not when the
    Provider refused another call since: that one counts."""
    unmade = run_type.wait_id.is_not(None) & run_type.status.in_(ENDED)
    async with sessions() as session:
        wait_ids = list(await session.scalars(select(run_type.wait_id).where(unmade).distinct()))
    for wait_id in wait_ids:
        async with sessions.begin() as session:
            # Before its runs, as always
            wait = await session.get(Wait, wait_id, with_for_update=True)
            runs = list(
                await session.scalars(
                    select(run_type).where(unmade, run_type.wait_id == wait_id).with_for_update()
                )
            )
            for run in runs:
                run.wait_id = None
            # With none left, another look gave the try back, and may have made it since
            if runs and wait is not None and not waits.refused_since_its_try(wait):
                await waits.ask_for_a_try(session, wait)


async def _give_back_try(sessions: async_sessionmaker[AsyncSession], wait_id: int) -> None:
    """Make the wait's try due again, its run held by another wait before the call was made,
    unless the Provider refused another call since: the next look picks another run."""
    async with sessions.begin() as session:
        wait = await session.get(Wait, wait_id, with_for_update=True)
        if wait is not None and not waits.refused_since_its_try(wait):
            await waits.ask_for_a_try(session, wait)


async def _try(
    sessions: async_sessionmaker[AsyncSession],
    task_queue: procrastinate.App,
    every: Sequence[AnyTask],
    wait_id: int,
) -> None:
    """Try a call for the wait, if its try is still due: queue one run it covers as the call
    tried, ahead of every other automatic run, and try again `TRY_EVERY` later. The run is
    the first in order (see `_in_order`) of those it holds and of the automatic work it covers
    still waiting its turn on the queue, which it would hold as it starts; one of those is
    taken off its task, which then finds it queued again since, and does nothing. One that may
    not call its model whatever the Provider answers, since that has no price or the limit its
    call counts toward is reached, is passed over, and one of those the wait holds queued again
    in its place, to wait for that instead as it starts. While the call tried last is under way,
    and not stuck, the try stays due, for once that call is refused. Whatever became of it
    otherwise, it is the wait's try no longer: a wait has one at most, so that `_give_back` never
    takes an earlier one for the one under way.

    A wait that covers nothing stays in place, its try due, for the next look to try what
    has come by then: a try never lifts a wait. Only `_lift` does, once a call sent after
    the Provider's latest refusal went through, since finding nothing to try says nothing
    of whether the Provider takes calls again.

    The run is put on the queue before the commit that queues it, so that it is never left
    queued with no task. Its task, if it starts before the commit, waits for the wait's
    lock (see `_start`) until the commit, or the rollback after which it finds the run held
    and does nothing; the try is then still due, for the next look."""
    async with sessions() as session:
        wait = await waits.locked_if_due(session, wait_id)
        if wait is None or await _trying(session, every, wait):
            return
        await _free_tried(session, every, wait)
        prices = await model_prices.read(session, owner_id=wait.owner_id)
        assert wait.provider is not None  # an account refusal's
        at_limit = {
            first_run: await caps.reached(
                session, owner_id=wait.owner_id, provider=wait.provider, first_run=first_run
            )
            for first_run in (False, True)
        }
        covered = []
        for each in await _held_in_order(session, every, wait, queued_too=True):
            if not _lacks_a_price(prices, each.run) and not at_limit[each.first_run]:
                covered.append(each.run)
            elif each.run.status == "waiting":
                _queue_again(each.run)
                await _enqueue(task_queue, each.run, _priority(each.run, each.published_at))
        if covered:
            run = covered[0]
            run.status = "queued"
            run.queued_at = _now()
            run.wait_id = wait.id
            wait.next_try_at = run.queued_at + waits.TRY_EVERY
            await _enqueue(task_queue, run, TRY_PRIORITY)
        await session.commit()


async def held(session: AsyncSession, every: Sequence[AnyTask], wait: Wait) -> int:
    """How many postings the wait holds work on (see `_held_postings`)."""
    in_place = await waits.listed(session, owner_id=wait.owner_id)
    return await _held_postings(
        session, every, wait, await _unqueued(session, every, wait.owner_id), in_place
    )


async def _unqueued(
    session: AsyncSession, every: Sequence[AnyTask], owner_id: uuid.UUID
) -> list[Unqueued]:
    """The owner's work due that the tasks queueing up to a number have not queued yet."""
    found: list[Unqueued] = []
    for task in every:
        if isinstance(task, QueuesUpToANumber):
            found += await task.unqueued(session, owner_id)
    return found


async def _held_postings(
    session: AsyncSession,
    every: Sequence[AnyTask],
    wait: Wait,
    unqueued: Sequence[Unqueued],
    in_place: Sequence[Wait],
) -> int:
    """How many postings the wait holds work on, the call tried for it included, and those
    whose work is not queued yet but which it, of the owner's waits in place, would hold. Each
    run held is automatic work on one Job Posting, and a posting may have more than one: work for
    an earlier version of its text, which is skipped as its turn comes, and its current one's."""
    postings: set[int] = set()
    for each in unqueued:
        holding = _holding(in_place, each.choice, each.first_run)
        if holding is not None and holding.id == wait.id:
            postings |= each.job_posting_ids
    others = 0
    for task in {task.run_type: task for task in every}.values():
        run_type = task.run_type
        runs = await session.scalars(
            select(run_type).where(run_type.wait_id == wait.id, run_type.status.in_(UNDER_WAY))
        )
        for run in runs:
            posting = await task.posting(session, run)
            if posting is None:
                others += 1
            else:
                postings.add(posting.id)
    return len(postings) + others


async def shown(
    session: AsyncSession, every: Sequence[AnyTask], *, owner_id: uuid.UUID, now: datetime
) -> list[tuple[Wait, int]]:
    """The owner's waits to show, the oldest first, each with how many postings it holds.
    Two that hold nothing are left out, though they stay in place, for the work to come: one
    on an account refusal whose try is due, since the Provider may well take calls again by
    then; and one for a model's price, since nothing may use that model any more."""
    in_place = await waits.listed(session, owner_id=owner_id)
    unqueued = await _unqueued(session, every, owner_id) if in_place else []
    listed = [
        (wait, await _held_postings(session, every, wait, unqueued, in_place)) for wait in in_place
    ]
    return [
        (wait, count)
        for wait, count in listed
        if count or not (wait.reason == "no_price" or waits.due_by(wait, now))
    ]


async def resume_priced_work(context: procrastinate.JobContext, every: Sequence[AnyTask]) -> None:
    """Do what was left undone for want of a model's price it has now, whether the owner saved
    it or a new version of the app ships it: work out the costs left unknown, those of calls
    from before costs were kept included, and lift each wait for a price, resuming what it
    held. What cannot be done now is left for the next look."""
    sessions: async_sessionmaker[AsyncSession] = context.additional_context["sessions"]
    task_queue = _task_queue(context)
    async with sessions() as session:
        owners = await llm_usage.owners_with_unknown_costs(session)
        waiting = [(wait.id, wait.owner_id) for wait in await waits.for_a_price(session)]
    for owner_id in owners:
        try:
            async with sessions.begin() as session:
                await llm_usage.fill_unknown_costs(session, owner_id=owner_id)
        except Exception:
            logger.exception("Could not work out costs left unknown; the next look tries again")
    for wait_id, owner_id in waiting:
        try:
            await _lift_if_priced(sessions, task_queue, every, wait_id, owner_id)
        except Exception:
            logger.exception("Could not lift wait %s for a price; the next look tries", wait_id)


async def _lift_if_priced(
    sessions: async_sessionmaker[AsyncSession],
    task_queue: procrastinate.App,
    every: Sequence[AnyTask],
    wait_id: int,
    owner_id: uuid.UUID,
) -> None:
    """Lift the wait for a model's price once it has one, and resume the runs it held."""
    async with sessions() as session:
        prices = await model_prices.read(session, owner_id=owner_id, lock=True)
        wait = await waits.owned(session, owner_id=owner_id, wait_id=wait_id)
        if wait is None or wait.provider is None or wait.model is None:
            return
        if prices.priced(wait.provider, wait.model):
            await _resume(session, task_queue, every, wait)


async def resume_capped_work(context: procrastinate.JobContext, every: Sequence[AnyTask]) -> None:
    """Lift each wait for a Monthly Cap or the First Run Budget that is reached no longer, and
    resume the runs it held: the next month began, for a cap, or the owner raised the limit or
    turned it off. What cannot be done now is left for the next look."""
    sessions: async_sessionmaker[AsyncSession] = context.additional_context["sessions"]
    task_queue = _task_queue(context)
    async with sessions() as session:
        waiting = [(wait.id, wait.owner_id) for wait in await waits.for_a_limit(session)]
    for wait_id, owner_id in waiting:
        try:
            await _lift_if_within_limit(sessions, task_queue, every, wait_id, owner_id)
        except Exception:
            logger.exception("Could not lift wait %s for a limit; the next look tries", wait_id)


async def _lift_if_within_limit(
    sessions: async_sessionmaker[AsyncSession],
    task_queue: procrastinate.App,
    every: Sequence[AnyTask],
    wait_id: int,
    owner_id: uuid.UUID,
) -> None:
    async with sessions() as session:
        wait = await waits.owned(session, owner_id=owner_id, wait_id=wait_id)
        if wait is None:
            return
        if wait.provider is None:  # the First Run Budget's, which covers every Provider
            reached = (await caps.first_run_budget_use(session, owner_id=owner_id)).reached
        else:
            reached = await caps.reached(
                session, owner_id=owner_id, provider=wait.provider, first_run=False
            )
        if not reached:
            await _resume(session, task_queue, every, wait)


async def _lift(
    sessions: async_sessionmaker[AsyncSession],
    task_queue: procrastinate.App,
    every: Sequence[AnyTask],
    attempt: _Attempt[Any],
    called_at: datetime,
) -> None:
    """The attempt's call, sent then, went through: lift the wait on the Provider's refusal
    of the owner's account, if one is in place and refused only before the call was sent,
    and resume the runs it held. The only place a wait on an account refusal is lifted. When
    that fails, the wait stays, and unless the Provider refused again meanwhile, its try is
    due at once, and the call tried then lifts it."""
    owner_id, provider = attempt.call.owner_id, attempt.choice.provider
    wait_id = None
    try:
        async with sessions() as session:
            wait = await waits.account_wait(session, owner_id=owner_id, provider=provider)
            if wait is None or not waits.lifted_by(wait, called_at):
                return
            wait_id = wait.id
            await _resume(session, task_queue, every, wait)
    except Exception:
        logger.exception("Could not lift the wait on %s; trying a call again at once", provider)
        if wait_id is None:
            return
        async with sessions() as session:
            wait = await waits.owned(session, owner_id=owner_id, wait_id=wait_id)
            if wait is None or not waits.lifted_by(wait, called_at):
                return  # lifted, or refused again since: its own try stands
            await waits.try_again(session, task_queue, wait)


async def _resume(
    session: AsyncSession, task_queue: procrastinate.App, every: Sequence[AnyTask], wait: Wait
) -> None:
    """Delete the locked wait, queue the runs it held again, in order, and free the call tried
    for it, committed. Each is put on the queue before the commit that queues it (see `_try`);
    when that fails, the wait and what it holds stay as they were."""
    resumed = await _held_in_order(session, every, wait)
    for each in resumed:
        _queue_again(each.run)
    await _free_tried(session, every, wait)
    await session.delete(wait)
    for each in resumed:
        await _enqueue(task_queue, each.run, _priority(each.run, each.published_at))
    await session.commit()


async def _free_tried(session: AsyncSession, every: Sequence[AnyTask], wait: Wait) -> None:
    """Have the call tried for the locked wait, whatever became of it, be its try no longer."""
    for run_type in _run_types(every):
        tried = await session.scalars(
            select(run_type)
            .where(run_type.wait_id == wait.id, run_type.status != "waiting")
            .with_for_update()
        )
        for run in tried:
            run.wait_id = None


async def _held_in_order(
    session: AsyncSession, every: Sequence[AnyTask], wait: Wait, *, queued_too: bool = False
) -> list[_Held]:
    """The runs the locked wait holds, locked, in the order they start (see `_in_order`); and
    with `queued_too`, the automatic work on the wait's Provider still waiting its turn on the
    queue as well, which the wait would hold as it starts. One whose posting closed meanwhile,
    or that its task no longer wants, is skipped, and left out."""
    tasks = {task.run_type: task for task in every}
    found: list[_Held] = []
    for run_type, task in tasks.items():
        held = (run_type.wait_id == wait.id) & (run_type.status == "waiting")
        queued = (
            (run_type.owner_id == wait.owner_id)
            & run_type.automatic
            & (run_type.requested_provider == wait.provider)
            & run_type.wait_id.is_(None)
            & (run_type.status == "queued")
        )
        runs = await session.scalars(
            select(run_type)
            .where(held | queued if queued_too else held)
            .order_by(run_type.id)
            .with_for_update()
        )
        for run in runs:
            posting = await task.posting(session, run)
            closed = posting is not None and posting.closed_at is not None
            if closed or not await task.still_wanted(session, run):
                _skip(run)
                continue
            found.append(
                _Held(
                    run,
                    None if posting is None else job_postings.published_at(posting),
                    _in_first_run(run, posting),
                )
            )
    return _in_order(found)


def _in_order(runs: list[_Held]) -> list[_Held]:
    """Automatic runs in the order they start: the checks of boards, then the newest published
    posting first, and in the order given among equals."""
    return sorted(
        runs,
        key=lambda each: (
            each.run.board is not None,
            each.published_at or datetime.min.replace(tzinfo=UTC),
        ),
        reverse=True,
    )


async def _trying(session: AsyncSession, every: Sequence[AnyTask], wait: Wait) -> bool:
    """Whether the call tried for the wait last is still under way, and not stuck."""
    for run_type in _run_types(every):
        runs = await session.scalars(
            select(run_type).where(run_type.wait_id == wait.id, run_type.status.in_(ON_THE_QUEUE))
        )
        for run in runs:
            if not await stuck(session, run):
                return True
    return False


async def _enqueue(
    task_queue: procrastinate.App,
    run: LlmRun,
    priority: int,
    *,
    after_seconds: float | None = None,
    earlier_attempts: int = 0,
) -> None:
    """Put the run, queued in the session but not yet committed, on the queue at the
    priority, to start no sooner than `after_seconds` from now if given, counting the
    attempts it made on an earlier task. Raises when that fails, for the caller to roll
    back."""
    schedule_in = None if after_seconds is None else {"seconds": after_seconds}
    deferrer = task_queue.configure_task(run.task_name, priority=priority, schedule_in=schedule_in)
    earlier = {"earlier_attempts": earlier_attempts} if earlier_attempts else {}
    await deferrer.defer_async(run_id=run.id, queued_at=run.queued_at.isoformat(), **earlier)


def _run_types(every: Sequence[AnyTask]) -> list[type[LlmRun]]:
    return list(dict.fromkeys(task.run_type for task in every))


def under_way(run: LlmRun) -> bool:
    return run.status in UNDER_WAY


async def stuck(session: AsyncSession, run: LlmRun) -> bool:
    """Whether the run will never finish: its attempt has been running for longer than any
    takes, or it is queued but the queue lost its task. One waiting in the queue, or held by
    a wait, is not stuck, however long it waits. The run may be read again, so it is as it
    is now."""
    if not _overdue(run):
        return False
    if run.status == "running":
        return True
    if await queue.holds(session, run.task_name, run.id, run.queued_at):
        return False
    # Its task may have ended since the run was read, after storing what became of it
    await session.refresh(run)
    return _overdue(run)


def _overdue(run: LlmRun) -> bool:
    """Whether the run is on the queue, and was queued, or its attempt started, too long
    ago."""
    since = (run.started_at if run.status == "running" else None) or run.queued_at
    return run.status in ON_THE_QUEUE and since < _now() - STUCK_AFTER


async def give_up_on_stuck(
    session: AsyncSession,
    run_type: type[LlmRun],
    *,
    owner_id: uuid.UUID,
    including: ColumnElement[bool] | None = None,
) -> None:
    """Fail the owner's automatic runs of the table that are stuck: their worker died, say.
    For what queues automatic runs by itself, so that their work is queued again. Its
    user-started runs that match `including` too: those it would queue that work in place
    of, as the user starting it again would (see `clear_the_way`)."""
    overdue = await session.scalars(
        select(run_type).where(
            run_type.owner_id == owner_id,
            run_type.automatic if including is None else or_(run_type.automatic, including),
            run_type.status.in_(ON_THE_QUEUE),
            func.coalesce(run_type.started_at, run_type.queued_at) < _now() - STUCK_AFTER,
        )
    )
    for run in overdue:
        await give_up_if_stuck(session, run)


async def skip_not_started(
    session: AsyncSession,
    run_type: type[LlmRun],
    unwanted: ColumnElement[bool],
    *,
    wait: bool = False,
) -> None:
    """Skip the automatic runs of the table that match `unwanted` and wait their turn, in the
    queue or held by a wait, which may never be lifted for a model no longer used. For what
    queues automatic runs by itself, so that their work is queued again as it is wanted now.
    One another transaction is at, its worker starting it, say, is left as it is; or with `wait`,
    waited for, and skipped if it still has not started. Then to be called before the session
    locks any run, so that no two wait for each other."""
    runs = await session.scalars(
        select(run_type)
        .where(unwanted, run_type.automatic, run_type.status.in_(("queued", "waiting")))
        .order_by(run_type.id)  # as whatever locks several takes them
        .with_for_update(skip_locked=not wait)
        .execution_options(populate_existing=True)
    )
    for run in runs:
        _skip(run)


def withdraw(run: LlmRun) -> None:
    """Skip an automatic run that waits its turn, in the queue or held, locked by the caller,
    since nothing waits for it any longer. One at its worker is never ended but by it, unless
    it is stuck."""
    assert run.status in ("queued", "waiting")
    _skip(run)


async def give_up_if_stuck(session: AsyncSession, run: LlmRun) -> bool:
    """Fail the run if it is stuck, so that the work it was for can be queued again; whether
    it was. One its worker is at, or that is not under way, is left as it is."""
    if not under_way(run) or not await _take(session, run) or not await stuck(session, run):
        return False
    _fail(run, "stuck", "The run was stuck and was replaced by a new one")
    return True


async def clear_the_way(session: AsyncSession, runs: Sequence[LlmRun]) -> None:
    """Before a run the user starts of the same thing as `runs`: refused while one of them
    is under way, except that an automatic one still waiting, in the queue or held, is
    skipped, and a stuck one failed, so that it is replaced. The runs are read again: one
    may have finished since. `RunBusy`, a `RunUnderWay`, when one is locked, so whether it is
    to be replaced cannot be told."""
    replaced: list[LlmRun] = []
    lost: list[LlmRun] = []
    for run in runs:
        if not under_way(run):
            continue
        if not await _take(session, run):
            raise RunBusy
        if run.automatic and run.status in ("queued", "waiting"):
            replaced.append(run)
        elif await stuck(session, run):
            lost.append(run)
        elif under_way(run):
            raise RunUnderWay
    for run in replaced:
        _skip(run)
    for run in lost:
        _fail(run, "stuck", "The run was stuck and was replaced by a new one")


async def _take(session: AsyncSession, run: LlmRun) -> bool:
    """Lock the run until the transaction ends, reading it again, so its worker cannot start
    or finish it meanwhile; False when it is locked already: its worker is at it. Never
    waits, since the worker may in turn be waiting for what the caller has locked."""
    found = await session.scalar(
        select(type(run))
        .where(type(run).id == run.id)
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    )
    return found is not None


async def requeue(session: AsyncSession, run: LlmRun) -> None:
    """Make a failed or stuck run queued again for the user, as if new; the caller commits
    and enqueues it. A stuck run's worker may still be at it: what it finds is not recorded."""
    if under_way(run) and not await stuck(session, run):
        raise RunUnderWay
    if not under_way(run) and run.status != "failed":
        raise NotRetryable
    run.automatic = False
    run.status = "queued"
    run.queued_at = _now()
    run.started_at = run.finished_at = None
    run.failure_kind = run.failure_reason = None
    run.wait_id = None


def _refuse(run: LlmRun, refusal: Refusal) -> None:
    """Fail a run before its call; retrying would not help, as the feature or the Settings
    have to change first."""
    run.provider = run.model = run.prompt_version = None
    _fail(run, refusal.kind, refusal.reason)


def _fail(run: LlmRun, kind: RunFailureKind, reason: str) -> None:
    _end(run, "failed")
    run.failure_kind = kind
    run.failure_reason = reason


def _skip(run: LlmRun) -> None:
    """End an automatic run no longer wanted, without a failure."""
    _end(run, "skipped")
    run.started_at = None


def _end(run: LlmRun, status: Literal["done", "failed", "skipped"]) -> None:
    """End the run. One queued as the call tried for a wait, and never made, keeps the wait's
    id, by which the next look tries another (see `_give_back`): the wait is locked before the
    runs, so not from here."""
    if run.status != "queued":
        run.wait_id = None
    run.status = status
    run.finished_at = _now()
    run.let_go()


def _hold(run: LlmRun, wait: Wait) -> None:
    """Take an automatic run off the queue, held by the wait until it is lifted, as if it
    had never been called."""
    run.status = "waiting"
    run.started_at = None
    run.provider = run.model = run.prompt_version = None
    run.failure_kind = run.failure_reason = None
    run.wait_id = wait.id


def _queue_again(run: LlmRun) -> None:
    """Free a run from the wait that held it, for the caller to put on the queue."""
    run.status = "queued"
    run.queued_at = _now()
    run.wait_id = None


def _task_queue(context: procrastinate.JobContext) -> procrastinate.App:
    assert context.app is not None
    return context.app


def _attempts_made(context: procrastinate.JobContext, earlier_attempts: int) -> int:
    """The attempts the run made before this one: by this task (its job's attempts count its
    earlier runs), and by those it was put off from."""
    assert context.job is not None
    return earlier_attempts + context.job.attempts


def _now() -> datetime:
    return datetime.now(UTC)
