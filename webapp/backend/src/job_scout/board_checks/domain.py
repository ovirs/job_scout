"""Discovery's rejection gate: the check of a newly found company's board on its first pull,
before anything of it is stored, that keeps Aggregators, IT Services Firms and ATS test boards
off the Watchlist. A company the user pasted is never checked.

A board is rejected by the first rule it breaks (see `rules`), with no model asked, or else by
its scores on two questions about a summary of it (see `questions`), by the screening model and
Discovery thresholds in Settings as the check begins. It is decided once, and the decision kept
on its Watchlist entry (see `watchlist.gate`).

The questions are asked by the worker, like every call to a Provider, as an automatic LLM run
ahead of the others, with their pacing, waits, prices and record of use. Only the pull has the
board, which is not stored, so its snapshot waits for the answer: up to `ANSWER_WITHIN`. The
worker keeps the decision on the entry itself, so an answer is never lost with the snapshot's
request. A company has one check under way at most: a pull that comes meanwhile leaves the board
to it, and the earlier one, overtaken, stores nothing either. What a run holds of the board goes
as the run ends, or as its pull stops waiting for it, and a look every minute sees to those no
request is left to wait for (see `register`).

A board that cannot be checked now stays undecided, with nothing of it stored, and its next pull
tries again: with no Google key, while Google refuses calls for the account, the limit in dollars
the check counts toward is reached or the model has no price, when the call failed or came to no
answer in time, while an earlier pull's check is under way, or while it lists no postings, which
leaves nothing to judge.
"""

import asyncio
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Literal

import procrastinate
from sqlalchemy import exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from job_scout import queue
from job_scout.board_checks import questions, rules
from job_scout.board_checks.models import BoardCheckRun
from job_scout.job_postings import domain as job_postings
from job_scout.job_postings.domain import PulledPosting
from job_scout.llm.decisions import Answers
from job_scout.llm.interface import ModelChoice
from job_scout.llm_runs import domain as llm_runs
from job_scout.settings import domain as provider_settings
from job_scout.settings import screening as screening_settings
from job_scout.waits import domain as waits
from job_scout.waits.models import Wait
from job_scout.watchlist import gate, pulls
from job_scout.watchlist.gate import BoardDecision, BoardScores
from job_scout.watchlist.models import WatchlistEntry

# How long a pull waits for its board's check: time for a run put off to the next minute by
# the pacing, or tried again after an error, to be answered. Less than the ETL waits for an
# answer to a snapshot.
ANSWER_WITHIN = timedelta(seconds=120)
LOOK_EVERY_SECONDS = 0.2

# The task that ends the checks no pull waits for any longer
EXPIRED_TASK = "end_expired_board_checks"

NO_KEY = "Checking the board needs a Google key: add one in Settings"
NO_POSTINGS = "The board lists no postings yet, so there is nothing to check"
NO_ANSWER = "The board's check was not answered in time"
UNDER_WAY = "An earlier pull's check of the board was still under way"

# What a pulled board comes to: its postings may be taken in, its company is rejected, or it
# is still to be decided
type Verdict = Literal["take_in", "rejected", "undecided"]


@dataclass(frozen=True)
class Board:
    """A board as a pull read it."""

    ats: str
    ats_board: str
    name: str | None  # the company, as the ATS names it
    postings: Sequence[PulledPosting]


async def check(
    session: AsyncSession,
    task_queue: procrastinate.App,
    task: llm_runs.AnyTask,
    *,
    owner_id: uuid.UUID,
    pull_id: str,
    board: Board,
) -> Verdict:
    """What the pulled board comes to, checking it first, by a run of `task`, if it is still to
    be. Unless its postings may be taken in, how the pull went is recorded, and all is
    committed; if they may, the entry is left locked, for the caller to store them before
    anything about it changes. A pull that a later one overtook while it waited is `undecided`,
    and changes nothing: the later one is newer, whatever that came to.
    Raises `pulls.NotWatched`: the company may also be removed while the check is under way."""
    board = replace(board, postings=job_postings.distinct(board.postings))
    begun = await _begin(session, task_queue, task, owner_id, pull_id, board)
    if not isinstance(begun, BoardCheckRun):
        return begun
    unanswered = await _wait_for(session, task_queue, begun)
    if await pulls.overtaken(
        session, owner_id=owner_id, ats=board.ats, ats_board=board.ats_board, pull_id=pull_id
    ):
        return "undecided"
    entry = await _entry(session, owner_id, pull_id, board)
    settled = await _settled(session, entry, pull_id, board)
    return settled or await _undecided(session, entry, pull_id, unanswered)


async def _begin(
    session: AsyncSession,
    task_queue: procrastinate.App,
    task: llm_runs.AnyTask,
    owner_id: uuid.UUID,
    pull_id: str,
    board: Board,
) -> Verdict | BoardCheckRun:
    """What the board comes to with no answer to wait for; else the check the pull waits for,
    committed, with nothing held."""
    entry = await _entry(session, owner_id, pull_id, board)
    settled = await _settled(session, entry, pull_id, board)
    if settled in ("rejected", "undecided"):
        return settled
    pulls.record_board_read(entry, pull_id)
    if settled is not None:
        return settled
    run = await _run_of(session, entry, pull_id)
    if run is not None:
        await session.commit()
        return run
    if await _under_way(session, entry):
        return await _undecided(session, entry, pull_id, UNDER_WAY)
    broken = rules.broken_by(board.ats_board, board.postings)
    if broken is not None:
        made = BoardDecision.by_rule(
            broken.rule, broken.finding, pull_id=pull_id, decided_at=_now()
        )
        gate.decide(entry, made)
        return await _rejected(session, entry, board)
    if not board.postings:
        return await _undecided(session, entry, pull_id, NO_POSTINGS)
    google = provider_settings.SCREENING_PROVIDER
    if await provider_settings.api_key(session, owner_id=owner_id, provider=google) is None:
        return await _undecided(session, entry, pull_id, NO_KEY)
    return await _queue(session, task_queue, task, entry, pull_id, board)


async def _entry(
    session: AsyncSession, owner_id: uuid.UUID, pull_id: str, board: Board
) -> WatchlistEntry:
    return await pulls.entry_of_snapshot(
        session, owner_id=owner_id, ats=board.ats, ats_board=board.ats_board, pull_id=pull_id
    )


async def _settled(
    session: AsyncSession, entry: WatchlistEntry, pull_id: str, board: Board
) -> Verdict | None:
    """What the board comes to with no check to make; None while it is still to be checked.
    A pull that came to something already comes to the same when sent again, even if the user
    asked for the company since: only a pull made after that is taken in."""
    if entry.last_unchecked_pull_id == pull_id:
        return "undecided"  # even when its check was answered after all, too late for it
    if gate.rejected_on(entry, pull_id):
        return await _rejected(session, entry, board)
    return None if gate.applies(entry) else "take_in"


async def _rejected(session: AsyncSession, entry: WatchlistEntry, board: Board) -> Verdict:
    await pulls.record_rejected(session, entry, board_name=board.name, now=_now())
    await session.commit()
    return "rejected"


async def _undecided(
    session: AsyncSession, entry: WatchlistEntry, pull_id: str, reason: str
) -> Verdict:
    pulls.record_unchecked(entry, pull_id=pull_id, reason=reason, now=_now())
    await session.commit()
    return "undecided"


async def _run_of(
    session: AsyncSession, entry: WatchlistEntry, pull_id: str
) -> BoardCheckRun | None:
    """The check queued for this pull already, whose snapshot was sent again before what it
    came to was recorded."""
    return await session.scalar(
        select(BoardCheckRun)
        .where(BoardCheckRun.watchlist_entry_id == entry.id, BoardCheckRun.pull_id == pull_id)
        .order_by(BoardCheckRun.id.desc())
        .limit(1)
    )


async def _under_way(session: AsyncSession, entry: WatchlistEntry) -> bool:
    """Whether an earlier pull's check of the entry's board is under way: what it answers
    decides on the board, and a second would be paid for, and could answer otherwise. One no
    pull waits for any longer, whose turn never came, is ended."""
    of_entry = BoardCheckRun.watchlist_entry_id == entry.id
    await llm_runs.skip_not_started(
        session, BoardCheckRun, of_entry & (BoardCheckRun.wanted_until < _now())
    )
    under_way = select(BoardCheckRun.id).where(
        of_entry, BoardCheckRun.status.in_(llm_runs.UNDER_WAY)
    )
    return await session.scalar(under_way.limit(1)) is not None


async def _queue(
    session: AsyncSession,
    task_queue: procrastinate.App,
    task: llm_runs.AnyTask,
    entry: WatchlistEntry,
    pull_id: str,
    board: Board,
) -> BoardCheckRun:
    """Queue a check of the board, committed."""
    settings = await screening_settings.read(session, owner_id=entry.owner_id)
    run = BoardCheckRun(
        owner_id=entry.owner_id,
        watchlist_entry_id=entry.id,
        status="queued",
        automatic=True,
        requested=ModelChoice(
            provider=provider_settings.SCREENING_PROVIDER, model=settings.model, effort=None
        ),
        pull_id=pull_id,
        summary=questions.summary(
            board.ats, board.ats_board, board.name or entry.company_name, board.postings
        ),
        aggregator_threshold=settings.discovery.aggregator,
        it_services_threshold=settings.discovery.it_services,
        in_first_run=entry.in_first_run,
        wanted_until=_now() + ANSWER_WITHIN,
    )
    session.add(run)
    await session.flush()
    await llm_runs.commit_and_enqueue_chosen(session, task_queue, task, run)
    return run


async def _wait_for(
    session: AsyncSession, task_queue: procrastinate.App, run: BoardCheckRun
) -> str:
    """Wait until the run ends, or can bring no answer in time. Returns why it came to no
    decision, if it did not."""
    asked = False
    while True:
        await session.refresh(run)
        if not llm_runs.under_way(run):
            return run.failure_reason or NO_ANSWER
        wait = await _wait_of(session, run)
        if _now() >= run.wanted_until or (wait is not None and not waits.due_by(wait, _now())):
            given_up = await _give_up(session, run)
            if given_up is not None:
                return given_up
        elif wait is not None and not asked:
            # Its try may be this very run, when nothing else is left to try: a board check
            # only waits this long, so a later look would find none
            await waits.try_soon(task_queue)
            asked = True
        await session.commit()
        await asyncio.sleep(LOOK_EVERY_SECONDS)


async def _wait_of(session: AsyncSession, run: BoardCheckRun) -> Wait | None:
    """The wait holding the run, if one does."""
    if run.status != "waiting" or run.wait_id is None:
        return None
    return await session.get(Wait, run.wait_id, populate_existing=True)


async def _give_up(session: AsyncSession, run: BoardCheckRun) -> str | None:
    """End the run, committed, and return why it brings no answer; None when, once locked, it
    turns out to have ended, or to be the call its wait is tried with, which may bring one.
    One its worker is at is left to it, without what it held of the board, which its call has
    already: what that answers still decides on the board, for the next pull."""
    await session.refresh(run, with_for_update=True)
    if not llm_runs.under_way(run):
        return None
    late = _now() >= run.wanted_until
    wait = await _wait_of(session, run)
    if not late and (wait is None or waits.due_by(wait, _now())):
        return None
    if run.status == "running":
        run.let_go()
    else:
        llm_runs.withdraw(run)
    reason = NO_ANSWER if wait is None else _why(wait)
    await session.commit()
    return reason


def _why(wait: Wait) -> str:
    match wait.reason:
        case "account":
            return f"Google refuses calls because of your account: {wait.detail}"
        case "no_price":
            return f"{wait.model} has no price yet: add one in Settings"
        case "monthly_cap":
            return (
                "Google reached its Monthly Cap: raise it in Settings, or boards are checked"
                " again next month"
            )
        case "first_run_budget":
            return (
                "First Runs used up the First Run Budget: raise it in Settings to have this board"
                " checked on its next pull"
            )


def register(task_queue: procrastinate.App) -> None:
    """Register the look that ends the checks no pull waits for any longer, every minute."""

    async def look(context: procrastinate.JobContext, timestamp: int) -> None:
        await let_go_of_expired(context.additional_context["sessions"])

    task_queue.periodic(cron=llm_runs.EVERY_MINUTE, priority=queue.USER_STARTED_PRIORITY)(
        task_queue.task(name=EXPIRED_TASK, pass_context=True, queueing_lock=EXPIRED_TASK)(look)
    )


async def let_go_of_expired(sessions: async_sessionmaker[AsyncSession]) -> None:
    """End the checks whose pull no longer waits for them, as its request does for its own,
    unless the webapp stopped meanwhile. One its worker is at only lets go of what it held of
    the board, and is ended once it is stuck: its worker died, say."""
    expired = BoardCheckRun.wanted_until < _now()
    async with sessions.begin() as session:
        await llm_runs.skip_not_started(session, BoardCheckRun, expired)
        running = await session.scalars(
            select(BoardCheckRun)
            .where(expired, BoardCheckRun.status == "running")
            .with_for_update(skip_locked=True)
        )
        for run in running:
            await llm_runs.give_up_if_stuck(session, run)
            run.let_go()


async def due(session: AsyncSession, *, owner_id: uuid.UUID) -> dict[bool, int]:
    """How many of the owner's companies have a board still to be checked, with no check under
    way: their next pull that can read the board has it checked. By whether Discovery found them
    in a First Run."""
    found = await session.execute(
        select(WatchlistEntry.in_first_run, func.count())
        .where(
            WatchlistEntry.owner_id == owner_id,
            WatchlistEntry.status == "active",  # the only ones pulled
            gate.still_to_check(),
            ~exists().where(
                BoardCheckRun.watchlist_entry_id == WatchlistEntry.id,
                BoardCheckRun.status.in_(llm_runs.UNDER_WAY),
            ),
        )
        .group_by(WatchlistEntry.in_first_run)
    )
    return {in_first_run: count for in_first_run, count in found}


async def still_wanted(session: AsyncSession, run: BoardCheckRun) -> bool:
    """Whether the run's pull still waits for it, with what it asks about at hand, and its board
    is still to be checked: not once the user pasted or removed the company, say."""
    entry = await session.get_one(WatchlistEntry, run.watchlist_entry_id, populate_existing=True)
    return _now() < run.wanted_until and run.summary is not None and gate.applies(entry)


async def record(session: AsyncSession, run: BoardCheckRun, answers: Answers) -> None:
    """Decide on the board by the answers and the thresholds the check began with, unless it is
    no longer to be checked."""
    entry = await session.get_one(
        WatchlistEntry, run.watchlist_entry_id, with_for_update=True, populate_existing=True
    )
    assert run.requested is not None  # queued with its choice
    scores = BoardScores(
        model=run.requested.model,
        aggregator_score=questions.score(answers, questions.AGGREGATOR),
        aggregator_threshold=run.aggregator_threshold,
        it_services_score=questions.score(answers, questions.IT_SERVICES),
        it_services_threshold=run.it_services_threshold,
    )
    gate.decide(entry, BoardDecision.by_scores(scores, pull_id=run.pull_id, decided_at=_now()))


def _now() -> datetime:
    return datetime.now(UTC)
