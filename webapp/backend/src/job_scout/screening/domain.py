"""Screening: every open Pipeline posting is screened automatically on Google's Gemini
Decisions API against the current Screening Rules, so that only those that screen in go on
to the costly extraction and Evaluation (ADR 0002). Manual Entries and closed postings are
never screened.

A posting needs Screening when it has none yet, or when what its latest one read has changed
since: its text (its content hash), or what Screening reads of the Screening Rules (see
`questions.Rules.hash`). So saving Screening Rules re-screens every open Pipeline posting,
unless the save changes nothing Screening reads, such as Discovery's search words.

What needs Screening is looked for every minute, and at once when it may have changed: a
board snapshot stored, Screening Rules saved, a Google key saved. Each look queues a
Screening run (see `llm_runs`) for each posting that needs one, the newest published first,
up to `QUEUED_AT_MOST` under way at once, so that a First Run's tens of thousands of
postings never flood the queue. A run is automatic work: it waits behind every user-started
run, and waits off the queue while Google refuses calls because of the account (see
`waits`). Its calls are recorded with their tokens.

Without a Google key, or without a Target Title and an Acceptable Location, nothing is
screened: the postings are stored unscreened, and wait. No keyword rule stands in.

A posting is never looked for while one of its runs is under way, so its runs come one at a
time, and one that read what has changed since leaves it needing Screening again for the
next look. A run that failed is not queued again for the same posting text, Screening
Rules and model until Google's key is saved again, since the same request would fail the
same way; except that a call that failed for no reason of its own is tried again an hour on.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, get_args

import procrastinate
from sqlalchemy import ColumnElement, and_, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from job_scout import queue
from job_scout.job_postings.models import JobPosting
from job_scout.llm.interface import FailureKind, ModelChoice
from job_scout.llm_runs import domain as llm_runs
from job_scout.screening.models import ScreeningRun
from job_scout.screening.questions import (
    Focus,
    Posting,
    Rules,
    ScreeningScores,
    TargetTitle,
    thresholds,
)
from job_scout.screening_rules import domain as screening_rules
from job_scout.screening_rules.models import ScreeningRulesVersion
from job_scout.settings import domain as provider_settings
from job_scout.settings.models import ProviderKey

# The most Screening runs one owner has under way at once: well above what the pacing calls
# in the minute until the next look
QUEUED_AT_MOST = 200

# A run whose call failed for no reason of its own (Google's servers, a timeout, its rate
# limit) after every retry is tried again once this long has passed
RETRY_ERRORS_AFTER = timedelta(hours=1)

# The ways a Decisions call fails; a run failed for another reason (`missing_input`,
# `locked`, `stuck`) never reached Google
CALL_FAILURES: tuple[FailureKind, ...] = get_args(FailureKind)
PASSING_FAILURES: tuple[FailureKind, ...] = ("error", "rate_limited")

# How often the worker looks for postings to screen
LOOK_CRON = "* * * * *"


def rules_of(version: ScreeningRulesVersion) -> Rules:
    """What Screening reads of a version of the Screening Rules."""
    return Rules(
        target_titles=[
            TargetTitle(
                title=entry.title,
                focuses=[Focus(focus.centres_on, focus.is_not) for focus in entry.focuses],
            )
            for entry in version.target_titles
        ],
        acceptable_locations=[entry.location for entry in version.acceptable_locations],
    )


def posting_of(posting: JobPosting) -> Posting:
    return Posting(
        title=posting.title,
        location_text=posting.location_text,
        description=posting.description or None,
    )


@dataclass(frozen=True)
class Basis:
    """What the owner's Postings are screened against now: the current Screening Rules, and
    the model and key that call Google; None while one of them is missing."""

    version: ScreeningRulesVersion
    rules: Rules
    rules_hash: str
    model: str
    key_saved_at: datetime


async def basis(session: AsyncSession, *, owner_id: uuid.UUID) -> Basis | None:
    key = await _google_key(session, owner_id)
    version = await screening_rules.current_version(session, owner_id=owner_id)
    if key is None or version is None:
        return None
    rules = rules_of(version)
    if not rules.usable():
        return None
    return Basis(
        version=version,
        rules=rules,
        rules_hash=rules.hash(),
        model=await provider_settings.screening_model(session, owner_id=owner_id),
        key_saved_at=key.saved_at,
    )


async def _google_key(session: AsyncSession, owner_id: uuid.UUID) -> ProviderKey | None:
    keys = await provider_settings.keys(session, owner_id=owner_id)
    return keys.get(provider_settings.SCREENING_PROVIDER)


def _screenable(owner_id: uuid.UUID) -> ColumnElement[bool]:
    """The owner's open Pipeline postings: the only ones ever screened."""
    return and_(
        JobPosting.owner_id == owner_id,
        JobPosting.ats.is_not(None),
        JobPosting.closed_at.is_(None),
    )


def _needs_screening(rules_hash: str | None) -> ColumnElement[bool]:
    """A posting with no Screening yet, or whose latest read text or rules since changed;
    with no rules to screen against, only one with no Screening yet."""
    never = JobPosting.screening_rules_version_id.is_(None)
    if rules_hash is None:
        return never
    return or_(
        never,
        JobPosting.screened_content_hash.is_distinct_from(JobPosting.content_hash),
        JobPosting.screened_rules_hash.is_distinct_from(rules_hash),
    )


def _run_under_way() -> ColumnElement[bool]:
    return exists().where(
        ScreeningRun.job_posting_id == JobPosting.id,
        ScreeningRun.status.in_(llm_runs.UNDER_WAY),
    )


def _failed_the_same_way(now: datetime, found: Basis) -> ColumnElement[bool]:
    """A run of the posting whose Decisions call failed on what it would be screened with
    now, since the key was saved; one that failed for no reason of its own only within the
    hour. A run failed before its call (its rules unusable at the time, say, or its worker
    gone) never counts: nothing was asked."""
    return exists().where(
        ScreeningRun.job_posting_id == JobPosting.id,
        ScreeningRun.status == "failed",
        ScreeningRun.failure_kind.in_(CALL_FAILURES),
        ScreeningRun.content_hash == JobPosting.content_hash,
        ScreeningRun.rules_hash == found.rules_hash,
        ScreeningRun.requested_model == found.model,
        ScreeningRun.finished_at > found.key_saved_at,
        or_(
            ScreeningRun.failure_kind.notin_(PASSING_FAILURES),
            ScreeningRun.finished_at > now - RETRY_ERRORS_AFTER,
        ),
    )


async def to_screen(
    session: AsyncSession, *, owner_id: uuid.UUID, now: datetime
) -> list[ScreeningRun]:
    """Queue a Screening run for each of the owner's postings that needs one and has none
    under way, the newest published first, up to `QUEUED_AT_MOST` under way, and return them
    for the caller to commit and enqueue. Gives up on runs that are stuck first, so that
    their postings are screened again. Locked for the owner until the transaction ends, so
    that two looks never queue the same posting twice."""
    await _lock(session, owner_id)
    found = await basis(session, owner_id=owner_id)
    if found is None:
        return []
    await _give_up_on_stuck(session, owner_id)
    under_way = await session.scalar(
        select(func.count())
        .select_from(ScreeningRun)
        .where(ScreeningRun.owner_id == owner_id, ScreeningRun.status.in_(llm_runs.UNDER_WAY))
    )
    room = QUEUED_AT_MOST - (under_way or 0)
    if room <= 0:
        return []
    postings = await session.scalars(
        select(JobPosting)
        .where(
            _screenable(owner_id),
            _needs_screening(found.rules_hash),
            ~_run_under_way(),
            ~_failed_the_same_way(now, found),
        )
        .order_by(
            func.coalesce(JobPosting.ats_published_at, JobPosting.created_at).desc(),
            JobPosting.id.desc(),
        )
        .limit(room)
    )
    runs = [
        ScreeningRun(
            owner_id=owner_id,
            job_posting_id=posting.id,
            status="queued",
            automatic=True,  # every Screening is the app's own work
            requested=ModelChoice(
                provider=provider_settings.SCREENING_PROVIDER, model=found.model, effort=None
            ),
            content_hash=posting.content_hash,
            screening_rules_version_id=found.version.id,
            rules_hash=found.rules_hash,
        )
        for posting in postings
    ]
    session.add_all(runs)
    return runs


async def _give_up_on_stuck(session: AsyncSession, owner_id: uuid.UUID) -> None:
    """Fail the owner's Screening runs that are stuck: their worker died, say."""
    overdue = await session.scalars(
        select(ScreeningRun).where(
            ScreeningRun.owner_id == owner_id,
            ScreeningRun.status.in_(llm_runs.ON_THE_QUEUE),
            func.coalesce(ScreeningRun.started_at, ScreeningRun.queued_at)
            < _now() - llm_runs.STUCK_AFTER,
        )
    )
    for run in overdue:
        await llm_runs.give_up_if_stuck(session, run)


async def _lock(session: AsyncSession, owner_id: uuid.UUID) -> None:
    key = func.hashtextextended(f"screening:{owner_id}", 0)
    await session.execute(select(func.pg_advisory_xact_lock(key)))


@dataclass(frozen=True)
class Backlog:
    """How Screening stands for the owner: what it calls, whether it can run, and how many
    open Pipeline postings wait for it."""

    model: str
    has_google_key: bool
    has_rules: bool  # a Target Title and an Acceptable Location to screen against
    waiting: int  # with no Screening yet, or one out of date
    unscreened: int  # with no Screening yet


async def backlog(session: AsyncSession, *, owner_id: uuid.UUID) -> Backlog:
    version = await screening_rules.current_version(session, owner_id=owner_id)
    rules = None if version is None else rules_of(version)
    usable = rules is not None and rules.usable()
    waiting = await _count(
        session, owner_id, _needs_screening(rules.hash() if rules and usable else None)
    )
    unscreened = await _count(session, owner_id, _needs_screening(None))
    return Backlog(
        model=await provider_settings.screening_model(session, owner_id=owner_id),
        has_google_key=await _google_key(session, owner_id) is not None,
        has_rules=usable,
        waiting=waiting,
        unscreened=unscreened,
    )


async def _count(session: AsyncSession, owner_id: uuid.UUID, needs: ColumnElement[bool]) -> int:
    found = await session.scalar(
        select(func.count()).select_from(JobPosting).where(_screenable(owner_id), needs)
    )
    return found or 0


@dataclass(frozen=True)
class Inputs:
    """What a run screens, read as it starts."""

    rules: Rules
    posting: Posting
    model: str


async def gather(session: AsyncSession, run: ScreeningRun) -> Inputs | llm_runs.Refusal:
    """The posting and the current Screening Rules, as they are now, recorded on the run;
    or why it cannot run."""
    posting = await session.get_one(JobPosting, run.job_posting_id)
    if posting.ats is None:
        return llm_runs.Refusal("locked", "A Manual Entry is never screened")
    version = await screening_rules.current_version(session, owner_id=run.owner_id)
    rules = None if version is None else rules_of(version)
    if version is None or rules is None or not rules.usable():
        return llm_runs.Refusal(
            "missing_input",
            "Screening needs a Target Title and an Acceptable Location in the Screening Rules",
        )
    run.content_hash = posting.content_hash
    run.screening_rules_version_id = version.id
    run.rules_hash = rules.hash()
    assert run.requested is not None  # queued with its choice
    return Inputs(rules=rules, posting=posting_of(posting), model=run.requested.model)


async def record(session: AsyncSession, run: ScreeningRun, scores: ScreeningScores) -> None:
    """Store the run's scores, and what they came to by its model's thresholds, on the run
    and on the posting, as its latest Screening, with what it read."""
    screened_in = scores.screened_in(thresholds(run.requested_model or ""))
    stored: dict[str, Any] = scores.model_dump(mode="json")
    run.screening_scores = stored
    run.screened_in = screened_in
    run.matched_target_title = scores.matched_target_title()
    posting = await session.get_one(
        JobPosting, run.job_posting_id, with_for_update=True, populate_existing=True
    )
    posting.screening_scores = stored
    posting.screened_in = screened_in
    posting.matched_target_title = run.matched_target_title
    posting.screening_rules_version_id = run.screening_rules_version_id
    posting.screened_content_hash = run.content_hash
    posting.screened_rules_hash = run.rules_hash


def _now() -> datetime:
    return datetime.now(UTC)


def register(task_queue: procrastinate.App, task: llm_runs.AnyTask) -> None:
    """Register the look for postings to screen, every minute and when asked (see
    `queue.screen_soon`), which queues runs of `task`."""

    async def look(context: procrastinate.JobContext, timestamp: int) -> None:
        sessions: async_sessionmaker[AsyncSession] = context.additional_context["sessions"]
        assert context.app is not None
        await queue_screening(sessions, context.app, task)

    registered = task_queue.task(
        name=queue.SCREENING_TASK, pass_context=True, queueing_lock=queue.SCREENING_TASK
    )(look)
    task_queue.periodic(cron=LOOK_CRON, priority=queue.USER_STARTED_PRIORITY)(registered)


async def queue_screening(
    sessions: async_sessionmaker[AsyncSession],
    task_queue: procrastinate.App,
    task: llm_runs.AnyTask,
) -> None:
    """Queue Screening for every owner's postings that need it."""
    async with sessions() as session:
        owners: Sequence[uuid.UUID] = (
            await session.scalars(
                select(ProviderKey.owner_id)
                .where(ProviderKey.provider == provider_settings.SCREENING_PROVIDER)
                .distinct()
            )
        ).all()
    for owner_id in owners:
        async with sessions() as session:
            runs = await to_screen(session, owner_id=owner_id, now=_now())
            await llm_runs.commit_and_enqueue_chosen(session, task_queue, task, *runs)
