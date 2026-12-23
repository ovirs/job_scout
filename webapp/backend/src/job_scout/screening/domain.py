"""Screening: every open Pipeline posting is screened automatically on Google's Gemini
Decisions API against the current Screening Rules, so that only those that screen in go on
to the costly extraction and Evaluation (ADR 0002). Manual Entries and closed postings are
never screened.

A posting needs Screening when it has none yet, or when what its latest one read has changed
since: its text (its content hash), what Screening reads of the Screening Rules (see
`questions.Rules.hash`), or the screening model. So saving Screening Rules re-screens every
open Pipeline posting, unless the save changes nothing Screening reads, such as Discovery's
search words; and so does switching the model. Either withdraws every Screening there and
then (see `job_postings.withdraw_screenings`), so no posting goes on by an earlier one.

Changing the thresholds screens nothing again: the stored scores are judged afresh (see
`tuning`). Only a posting that passes title and location since, and was never asked the
Focuses it then needs, is due that check: a run of it asks the Focuses alone.

What needs Screening is looked for every minute, and at once when it may have changed: a
board snapshot stored; Screening Rules, thresholds, the model or a Google key saved. Each look
queues a Screening run (see `llm_runs`) for each posting that needs one, the newest published
first, up to `QUEUED_AT_MOST` under way at once, so that a First Run's tens of thousands of
postings never flood the queue. A run is automatic work: it waits behind every user-started
run, and waits off the queue while Google refuses calls because of the account (see
`waits`). Its calls are recorded with their tokens.

Without a Google key, or without a Target Title and an Acceptable Location, nothing is
screened: the postings are stored unscreened, and wait. No keyword rule stands in.

A posting is never looked for while one of its runs is under way, so its runs come one at a
time. Whether it still needs its run is asked again as each attempt starts and before its
second request, and what the run read as it stores its scores: those of a text, Screening
Rules or a model changed since stay on the run alone, never on the posting, which needs
Screening again for the next look, even once they are the same again (see
`JobPosting.screening_version`). A run that failed is not queued again until one of them
changed or Google's key is saved again, since the same request would fail the same way;
except that a call that failed for no reason of its own is tried again an hour on.
"""

import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, get_args

import procrastinate
from sqlalchemy import ColumnElement, and_, exists, func, not_, or_, select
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
    judge,
)
from job_scout.screening_rules import domain as screening_rules
from job_scout.screening_rules.models import ScreeningRulesVersion
from job_scout.settings import domain as provider_settings
from job_scout.settings import screening as screening_settings
from job_scout.settings.models import ProviderKey
from job_scout.settings.screening import PostingThresholds, ScreeningSettings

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
    settings: ScreeningSettings
    key_saved_at: datetime

    @property
    def model(self) -> str:
        return self.settings.model


async def basis(session: AsyncSession, *, owner_id: uuid.UUID) -> Basis | None:
    key = await _google_key(session, owner_id)
    version = await screening_rules.current_version(session, owner_id=owner_id)
    if key is None or version is None:
        return None
    rules = rules_of(version)
    if not rules.usable():
        return None
    settings = await screening_settings.read(session, owner_id=owner_id)
    return Basis(
        version=version,
        rules=rules,
        rules_hash=rules.hash(),
        settings=settings,
        key_saved_at=key.saved_at,
    )


async def _google_key(session: AsyncSession, owner_id: uuid.UUID) -> ProviderKey | None:
    keys = await provider_settings.keys(session, owner_id=owner_id)
    return keys.get(provider_settings.SCREENING_PROVIDER)


def screenable(owner_id: uuid.UUID) -> ColumnElement[bool]:
    """The owner's open Pipeline postings: the only ones ever screened."""
    return and_(
        JobPosting.owner_id == owner_id,
        JobPosting.ats.is_not(None),
        JobPosting.closed_at.is_(None),
    )


def up_to_date(rules_hash: str, model: str) -> ColumnElement[bool]:
    """A posting whose scores are of its current text, against these rules, by this model."""
    return and_(
        JobPosting.screened_content_hash.is_not_distinct_from(JobPosting.content_hash),
        JobPosting.screened_rules_hash.is_not_distinct_from(rules_hash),
        JobPosting.screened_model.is_not_distinct_from(model),
    )


def _is_up_to_date(posting: JobPosting, rules_hash: str, model: str) -> bool:
    """`up_to_date`, of a posting read."""
    return (posting.screened_content_hash, posting.screened_rules_hash, posting.screened_model) == (
        posting.content_hash,
        rules_hash,
        model,
    )


def _never_screened() -> ColumnElement[bool]:
    return JobPosting.screening_rules_version_id.is_(None)


def _needs_screening(rules_hash: str, model: str) -> ColumnElement[bool]:
    """A posting whose scores are not up to date, if it has any, or that is due the Focus
    check it was never asked."""
    return or_(not_(up_to_date(rules_hash, model)), JobPosting.focus_check_due)


def _run_under_way() -> ColumnElement[bool]:
    return exists().where(
        ScreeningRun.job_posting_id == JobPosting.id,
        ScreeningRun.status.in_(llm_runs.UNDER_WAY),
    )


def _failed_the_same_way(now: datetime, found: Basis) -> ColumnElement[bool]:
    """A run of the posting whose Decisions call failed on what it would be screened with
    now, since the key was saved and none of it changed; one that failed for no reason of its
    own only within the hour. A run failed before its call (its rules unusable at the time,
    say, or its worker gone) never counts: nothing was asked; nor does a Screening of it all
    against the Focus check it is due now, whose title and location were asked since; nor does
    one that failed on Focuses the thresholds no longer have it ask."""
    thresholds = found.settings.posting
    scores = ScreeningRun.screening_scores
    return exists().where(
        ScreeningRun.job_posting_id == JobPosting.id,
        ScreeningRun.status == "failed",
        ScreeningRun.failure_kind.in_(CALL_FAILURES),
        ScreeningRun.screening_version == JobPosting.screening_version,
        # Runs from before versions were kept all have the first
        ScreeningRun.content_hash == JobPosting.content_hash,
        ScreeningRun.rules_hash == found.rules_hash,
        ScreeningRun.requested_model == found.model,
        ScreeningRun.focus_only == up_to_date(found.rules_hash, found.model),
        ScreeningRun.started_at > found.key_saved_at,
        func.coalesce(scores["title"].as_float() >= thresholds.title, True),
        func.coalesce(scores["location"].as_float() >= thresholds.location, True),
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
    for the caller to commit and enqueue. Gives up first on runs that are stuck, and on those
    still waiting to call a model switched away from, held for its price say, so that their
    postings are screened again. Locked for the owner until the transaction ends, so
    that two looks never queue the same posting twice."""
    await _lock(session, owner_id)
    found = await basis(session, owner_id=owner_id)
    if found is None:
        return []
    await llm_runs.give_up_on_stuck(session, ScreeningRun, owner_id=owner_id)
    await llm_runs.skip_not_started(
        session,
        ScreeningRun,
        and_(ScreeningRun.owner_id == owner_id, ScreeningRun.requested_model != found.model),
    )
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
            screenable(owner_id),
            _needs_screening(found.rules_hash, found.model),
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
            screening_version=posting.screening_version,
            screening_rules_version_id=found.version.id,
            rules_hash=found.rules_hash,
            focus_only=_is_up_to_date(posting, found.rules_hash, found.model),
        )
        for posting in postings
    ]
    session.add_all(runs)
    return runs


async def _lock(session: AsyncSession, owner_id: uuid.UUID) -> None:
    key = func.hashtextextended(f"screening:{owner_id}", 0)
    await session.execute(select(func.pg_advisory_xact_lock(key)))


@dataclass(frozen=True)
class Backlog:
    """How Screening stands for the owner: its model and thresholds, whether it can run, and
    how many open Pipeline postings wait for it."""

    settings: ScreeningSettings
    has_google_key: bool
    has_rules: bool  # a Target Title and an Acceptable Location to screen against
    waiting: int  # with no Screening yet, or one out of date, or due a Focus check
    unscreened: int  # with no Screening yet


async def backlog(session: AsyncSession, *, owner_id: uuid.UUID) -> Backlog:
    version = await screening_rules.current_version(session, owner_id=owner_id)
    rules = None if version is None else rules_of(version)
    usable = rules is not None and rules.usable()
    settings = await screening_settings.read(session, owner_id=owner_id)
    # With no rules to screen against, only those with no Screening yet
    needs = (
        _needs_screening(rules.hash(), settings.model) if rules and usable else _never_screened()
    )
    waiting = await _count(session, owner_id, needs)
    unscreened = await _count(session, owner_id, _never_screened())
    return Backlog(
        settings=settings,
        has_google_key=await _google_key(session, owner_id) is not None,
        has_rules=usable,
        waiting=waiting,
        unscreened=unscreened,
    )


async def _count(session: AsyncSession, owner_id: uuid.UUID, needs: ColumnElement[bool]) -> int:
    found = await session.scalar(
        select(func.count()).select_from(JobPosting).where(screenable(owner_id), needs)
    )
    return found or 0


@dataclass(frozen=True)
class Inputs:
    """What a run screens, read as it starts."""

    run_id: int
    rules: Rules
    posting: Posting
    version: int  # the posting's `screening_version`
    model: str
    thresholds: PostingThresholds
    # The posting's scores, when only the Focuses its Target Title has are left to ask
    scored: ScreeningScores | None
    # Asked between a run's two requests: see `focuses_still_wanted`
    focuses_still_wanted: Callable[[ScreeningScores], Awaitable[bool]]


async def still_wanted(session: AsyncSession, run: ScreeningRun) -> bool:
    """Whether the posting still needs the run as its turn comes, on each attempt: not once
    the model was switched, nor once the posting closed, or has every score it needs,
    thresholds tightened since having taken its Focus check away, say. Without Screening Rules
    to screen against it is wanted, for `gather` to say why it cannot run."""
    settings = await screening_settings.read(session, owner_id=run.owner_id, lock=True)
    # Read again, for `gather` too: it may have closed or changed while a save held the lock
    posting = await session.get_one(JobPosting, run.job_posting_id, populate_existing=True)
    if run.requested_model != settings.model or posting.closed_at is not None:
        return False
    rules = await _current_rules(session, run.owner_id)
    if rules is None or not rules.usable():
        return True
    if not _is_up_to_date(posting, rules.hash(), settings.model):
        return True
    return _to_ask_focuses(rules, posting, settings.posting) is not None


async def _current_rules(session: AsyncSession, owner_id: uuid.UUID) -> Rules | None:
    version = await screening_rules.current_version(session, owner_id=owner_id)
    return None if version is None else rules_of(version)


def _to_ask_focuses(
    rules: Rules, posting: JobPosting, thresholds: PostingThresholds
) -> ScreeningScores | None:
    """The up-to-date scores of a posting that needs only its Focuses asked; None when it
    does not."""
    scores = ScreeningScores.model_validate(posting.screening_scores)
    verdict = judge(rules, scores, thresholds, has_description=bool(posting.description))
    return scores if verdict == "needs_focus_check" else None


async def focuses_still_wanted(session: AsyncSession, run_id: int, scores: ScreeningScores) -> bool:
    """Whether the run, whose first request gave these scores, is still to ask the Focuses:
    not once its posting closed, or its text, the Screening Rules or the model changed, nor once
    the thresholds now make the scores enough without them. Keeps the scores on the run, so that
    if its Focus request fails, what it was about is known."""
    run = await session.get_one(ScreeningRun, run_id)
    run.screening_scores = scores.model_dump(mode="json")
    settings = await screening_settings.read(session, owner_id=run.owner_id, lock=True)
    rules = await _current_rules(session, run.owner_id)
    posting = await session.get_one(JobPosting, run.job_posting_id)
    if (
        rules is None
        or posting.closed_at is not None
        or run.screening_version != posting.screening_version
    ):
        return False
    verdict = judge(rules, scores, settings.posting, has_description=bool(posting.description))
    return verdict == "needs_focus_check"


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
    run.screening_version = posting.screening_version
    run.screening_rules_version_id = version.id
    run.rules_hash = rules.hash()
    assert run.requested is not None  # queued with its choice
    model = run.requested.model
    thresholds = (await screening_settings.read(session, owner_id=run.owner_id, lock=True)).posting
    scored = (
        _to_ask_focuses(rules, posting, thresholds)
        if _is_up_to_date(posting, run.rules_hash, model)
        else None
    )
    run.focus_only = scored is not None
    run.screening_scores = None  # an earlier attempt's, of what it read then
    run_id = run.id
    sessions = async_sessionmaker(session.bind)

    async def still_wanted_between(scores: ScreeningScores) -> bool:
        async with sessions.begin() as later:
            return await focuses_still_wanted(later, run_id, scores)

    return Inputs(
        run_id=run_id,
        rules=rules,
        posting=posting_of(posting),
        version=run.screening_version,
        model=model,
        thresholds=thresholds,
        scored=scored,
        focuses_still_wanted=still_wanted_between,
    )


async def record(session: AsyncSession, run: ScreeningRun, scores: ScreeningScores) -> None:
    """Store the run's scores, and on the posting too, as its latest Screening, with what
    they come to by the thresholds now, which may have changed while Google answered. The
    scores of a text, Screening Rules or a model changed since are kept on the run alone: the
    posting is still to be screened on what it is now."""
    stored: dict[str, Any] = scores.model_dump(mode="json")
    run.screening_scores = stored
    run.matched_target_title = scores.matched_target_title()
    settings = await screening_settings.read(session, owner_id=run.owner_id, lock=True)
    rules = await _current_rules(session, run.owner_id)
    posting = await session.get_one(
        JobPosting, run.job_posting_id, with_for_update=True, populate_existing=True
    )
    if rules is None or run.screening_version != posting.screening_version:
        return
    verdict = judge(rules, scores, settings.posting, has_description=bool(posting.description))
    run.screened_in = verdict == "in"
    posting.screening_scores = stored
    posting.screened_in = run.screened_in
    posting.focus_check_due = verdict == "needs_focus_check"
    posting.matched_target_title = run.matched_target_title
    posting.screening_rules_version_id = run.screening_rules_version_id
    posting.screened_content_hash = run.content_hash
    posting.screened_rules_hash = run.rules_hash
    posting.screened_model = settings.model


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
