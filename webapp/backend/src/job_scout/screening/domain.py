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
`tuning`). Only a posting that passes title and location, and was never asked the Focuses it
then needs, is due that check: a run of it asks the Focuses alone. So is one between its two
requests, or whose second failed (see `keep_first`), so that a request answered is never made
again for the same posting text, Screening Rules and model.

What needs Screening is looked for every minute, and at once when it may have changed: a
board snapshot stored; Screening Rules, thresholds, the model or a Google key saved. Each look
queues a Screening run (see `llm_runs`) for each posting that needs one, the newest published
first, up to `QUEUED_AT_MOST` under way at once, so that a First Run's tens of thousands of
postings never flood the queue. First Runs' postings and the others are counted apart, since
Google's Monthly Cap may hold the others alone, for weeks, and the First Run Budget only theirs.
A run is automatic work: it waits behind every user-started run, and waits off the queue while
Google refuses calls because of the account, say (see `waits`). Its calls are recorded with their
tokens.

While the owner has Screening switched off (see `settings.switches`), no look queues a run, and
one that has not started is skipped as its turn comes: the postings wait, unscreened, and none
goes on without its Screening.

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
from itertools import takewhile
from typing import get_args

import procrastinate
from sqlalchemy import ColumnElement, and_, exists, func, not_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from job_scout import queue
from job_scout.job_postings import domain as job_postings
from job_scout.job_postings.models import JobPosting
from job_scout.llm.decisions import Answers
from job_scout.llm.interface import FailureKind, ModelChoice, Outcome
from job_scout.llm_runs import domain as llm_runs
from job_scout.screening.models import ScreeningRun
from job_scout.screening.questions import (
    Focus,
    Posting,
    Rules,
    ScreeningScores,
    TargetTitle,
    Verdict,
    judge,
)
from job_scout.screening_rules import domain as screening_rules
from job_scout.screening_rules.models import ScreeningRulesVersion
from job_scout.settings import caps, switches
from job_scout.settings import domain as provider_settings
from job_scout.settings import screening as screening_settings
from job_scout.settings.models import ProviderKey
from job_scout.settings.screening import PostingThresholds, ScreeningSettings
from job_scout.waits import domain as waits
from job_scout.waits.models import Wait

# The most Screening runs one owner has under way at once, for First Runs' postings and for the
# others each. On Google's free tier, well above what the pacing calls in the minute until the
# next look; on the paid tier the pacing allows more, so this is what limits Screening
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
        model=(await screening_settings.read(session, owner_id=owner_id)).model,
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
    one from before `screening_version` was kept, which does not say which request failed."""
    return exists().where(
        ScreeningRun.job_posting_id == JobPosting.id,
        ScreeningRun.status == "failed",
        ScreeningRun.failure_kind.in_(CALL_FAILURES),
        ScreeningRun.screening_version == JobPosting.screening_version,
        ScreeningRun.focus_only == up_to_date(found.rules_hash, found.model),
        ScreeningRun.started_at > found.key_saved_at,
        or_(
            ScreeningRun.failure_kind.notin_(PASSING_FAILURES),
            ScreeningRun.finished_at > now - RETRY_ERRORS_AFTER,
        ),
    )


async def to_screen(
    session: AsyncSession, *, owner_id: uuid.UUID, now: datetime
) -> list[ScreeningRun]:
    """Queue a Screening run for each of the owner's postings that needs one and has none
    under way, the newest published first, up to `QUEUED_AT_MOST` under way for First Runs'
    postings and as many for the others, so that a limit that holds one kind never keeps the
    other off the queue, and return them for the caller to commit and enqueue. Gives up first
    on runs that are stuck, and on those still waiting to call a model switched away from, held
    for its price say, so that their postings are screened again. None while the owner has
    Screening switched off. Locked for the owner until the transaction ends, so that two looks
    never queue the same posting twice."""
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
    if "screening" in await switches.switched_off(session, owner_id=owner_id, lock=True):
        return []
    under_way = await session.execute(
        select(JobPosting.in_first_run, func.count())
        .select_from(ScreeningRun)
        .join(JobPosting, JobPosting.id == ScreeningRun.job_posting_id)
        .where(ScreeningRun.owner_id == owner_id, ScreeningRun.status.in_(llm_runs.UNDER_WAY))
        .group_by(JobPosting.in_first_run)
    )
    counts = {in_first_run: count for in_first_run, count in under_way}
    postings: list[JobPosting] = []
    for in_first_run in (False, True):
        room = QUEUED_AT_MOST - counts.get(in_first_run, 0)
        if room <= 0:
            continue
        postings += await session.scalars(
            select(JobPosting)
            .where(_to_queue(owner_id, found, now), JobPosting.in_first_run.is_(in_first_run))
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


def _to_queue(owner_id: uuid.UUID, found: Basis, now: datetime) -> ColumnElement[bool]:
    """The owner's postings a look queues a Screening run for, room allowing."""
    return and_(
        screenable(owner_id),
        _needs_screening(found.rules_hash, found.model),
        ~_run_under_way(),
        ~_failed_the_same_way(now, found),
    )


async def unqueued(session: AsyncSession, *, owner_id: uuid.UUID) -> list[llm_runs.Unqueued]:
    """The owner's postings due a Screening run that no look has queued yet, for want of room
    (see `QUEUED_AT_MOST`), since none ran since, or while Screening is switched off: First Runs'
    apart from the others."""
    found = await basis(session, owner_id=owner_id)
    if found is None:
        return []
    rows = await session.execute(
        select(JobPosting.in_first_run, JobPosting.id).where(_to_queue(owner_id, found, _now()))
    )
    due: dict[bool, set[int]] = {False: set(), True: set()}
    for in_first_run, posting_id in rows:
        due[in_first_run].add(posting_id)
    choice = ModelChoice(
        provider=provider_settings.SCREENING_PROVIDER, model=found.model, effort=None
    )
    return [
        llm_runs.Unqueued(frozenset(ids), choice, first_run=in_first_run)
        for in_first_run, ids in due.items()
    ]


async def _lock(session: AsyncSession, owner_id: uuid.UUID) -> None:
    key = func.hashtextextended(f"screening:{owner_id}", 0)
    await session.execute(select(func.pg_advisory_xact_lock(key)))


@dataclass(frozen=True)
class Backlog:
    """How Screening stands for the owner: its model and thresholds, whether it can run, and
    how many open Pipeline postings wait for it."""

    settings: ScreeningSettings
    has_google_key: bool
    google_paid_tier: bool  # whether that key is on Google's paid tier; not without one
    has_rules: bool  # a Target Title and an Acceptable Location to screen against
    waiting: int  # with no Screening yet, or one out of date, or due a Focus check
    unscreened: int  # with no Screening yet


@dataclass(frozen=True)
class Held:
    """Whether Screening waits off the queue: of First Runs' postings, and of the others."""

    ongoing: bool
    first_run: bool

    def holds(self, posting: JobPosting) -> bool:
        """Whether the posting waits for its first Screening on its current text, or for the
        Focus check it is due, its run held or not yet queued: until then it goes on to nothing
        by itself."""
        return (
            (self.first_run if posting.in_first_run else self.ongoing)
            and posting.ats is not None
            and job_postings.is_awaiting_screening(posting)
        )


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
    google_key = await _google_key(session, owner_id)
    return Backlog(
        settings=settings,
        has_google_key=google_key is not None,
        google_paid_tier=google_key is not None and google_key.paid_tier,
        has_rules=usable,
        waiting=waiting,
        unscreened=unscreened,
    )


async def held(session: AsyncSession, *, owner_id: uuid.UUID, now_waiting: Sequence[Wait]) -> Held:
    """Which of the owner's postings wait for their Screening because of one of these waits:
    none while Screening is switched off, which holds them instead."""
    if "screening" in await switches.switched_off(session, owner_id=owner_id):
        return Held(ongoing=False, first_run=False)
    found = await basis(session, owner_id=owner_id) if now_waiting else None
    if found is None:  # there is nothing to screen with, whatever waits
        return Held(ongoing=False, first_run=False)
    provider = provider_settings.SCREENING_PROVIDER
    ongoing, first_run = (
        any(
            waits.covers(wait, provider=provider, model=found.model, first_run=each)
            for wait in now_waiting
        )
        for each in (False, True)
    )
    return Held(ongoing=ongoing, first_run=first_run)


async def _count(session: AsyncSession, owner_id: uuid.UUID, needs: ColumnElement[bool]) -> int:
    found = await session.scalar(
        select(func.count()).select_from(JobPosting).where(screenable(owner_id), needs)
    )
    return found or 0


@dataclass(frozen=True)
class Inputs:
    """What a run screens, read as it starts."""

    rules: Rules
    posting: Posting
    model: str
    thresholds: PostingThresholds
    # The posting's scores, when only the Focuses its Target Title has are left to ask
    scored: ScreeningScores | None
    # Called between a run's two requests, in this order: the first request, sent then, is
    # recorded, so that it counts toward its limit for every worker; then see `keep_first`
    record_first: Callable[[Outcome[Answers], datetime], Awaitable[None]]
    keep_first: Callable[[ScreeningScores], Awaitable[bool]]


async def still_wanted(session: AsyncSession, run: ScreeningRun) -> bool:
    """Whether the posting still needs the run as its turn comes, on each attempt: not once
    the model was switched, nor once the posting closed, or has every score it needs,
    thresholds tightened since having taken its Focus check away, say; nor while the owner has
    Screening switched off, which leaves the posting due. Without Screening Rules to screen
    against it is wanted, for `gather` to say why it cannot run."""
    if "screening" in await switches.switched_off(session, owner_id=run.owner_id, lock=True):
        return False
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


async def keep_first(
    session: AsyncSession, run_id: int, started_at: datetime, scores: ScreeningScores
) -> bool:
    """Store on the posting what the first request of the run's attempt started then gave, by
    the thresholds now, and say whether to go on to its Focuses. The posting is then due that
    check like any other, so whatever becomes of this one, its scores are never asked for
    again: they are judged afresh as thresholds change, and the run, if it is tried again,
    asks the Focuses alone. Not to go on once the thresholds no longer call for the check, the
    posting closed, or what the run read changed, whose scores are not the posting's; nor once
    the limit the check counts toward is reached (see `caps.reached`): it is then left to a run
    of its own, which waits. The first request was recorded before, so it counts toward it."""
    run = await session.get_one(ScreeningRun, run_id, with_for_update=True)
    if (run.status, run.started_at) != ("running", started_at):
        return False  # given up on as stuck meanwhile
    settings = await screening_settings.read(session, owner_id=run.owner_id, lock=True)
    posting, verdict = await _store(session, run, scores, settings)
    if verdict != "needs_focus_check":
        return False
    run.focus_only = True
    if posting.closed_at is not None:
        return False
    choice = run.requested
    assert choice is not None  # queued with its choice
    return not await caps.reached(
        session,
        owner_id=run.owner_id,
        provider=choice.provider,
        first_run=posting.in_first_run,
    )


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
    choice, model = run.requested, run.requested.model
    thresholds = (await screening_settings.read(session, owner_id=run.owner_id, lock=True)).posting
    scored = (
        _to_ask_focuses(rules, posting, thresholds)
        if _is_up_to_date(posting, run.rules_hash, model)
        else None
    )
    run.focus_only = scored is not None
    if scored is None:
        run.focuses_alone = False
    elif run.focuses_alone is None:  # else tried again, on the scores it had or gave itself
        run.focuses_alone = True
    run_id, started_at = run.id, run.started_at
    assert started_at is not None  # marked running
    context = llm_runs.call_context("screening", run, posting)
    sessions = async_sessionmaker(session.bind)

    async def record_first(first: Outcome[Answers], sent_at: datetime) -> None:
        await llm_runs.record_call(sessions, context, choice, first, sent_at)

    async def keep(scores: ScreeningScores) -> bool:
        async with sessions.begin() as between:
            return await keep_first(between, run_id, started_at, scores)

    return Inputs(
        rules=rules,
        posting=posting_of(posting),
        model=model,
        thresholds=thresholds,
        scored=scored,
        record_first=record_first,
        keep_first=keep,
    )


async def record(session: AsyncSession, run: ScreeningRun, scores: ScreeningScores) -> None:
    """Store the run's scores, and on the posting too, as its latest Screening, with what
    they come to by the thresholds now, which may have changed while Google answered. The
    scores of a text, Screening Rules or a model changed since are kept on the run alone: the
    posting is still to be screened on what it is now."""
    run.screening_scores = scores.model_dump(mode="json")
    run.matched_target_title = scores.matched_target_title()
    settings = await screening_settings.read(session, owner_id=run.owner_id, lock=True)
    _, verdict = await _store(session, run, scores, settings)
    run.screened_in = None if verdict is None else verdict == "in"


async def _store(
    session: AsyncSession, run: ScreeningRun, scores: ScreeningScores, settings: ScreeningSettings
) -> tuple[JobPosting, Verdict | None]:
    """Make the run's scores the posting's latest Screening, by the settings, read locked; the
    posting, locked, and what they come to: None, storing nothing, when what the run read has
    changed since."""
    rules = await _current_rules(session, run.owner_id)
    posting = await session.get_one(
        JobPosting, run.job_posting_id, with_for_update=True, populate_existing=True
    )
    if rules is None or run.screening_version != posting.screening_version:
        return posting, None
    verdict = judge(rules, scores, settings.posting, has_description=bool(posting.description))
    posting.screening_scores = scores.model_dump(mode="json")
    posting.screened_in = verdict == "in"
    posting.focus_check_due = verdict == "needs_focus_check"
    posting.matched_target_title = scores.matched_target_title()
    posting.screening_rules_version_id = run.screening_rules_version_id
    posting.screened_content_hash = run.content_hash
    posting.screened_rules_hash = run.rules_hash
    posting.screened_model = settings.model
    return posting, verdict


@dataclass(frozen=True)
class PostingScreenings:
    """The Screening runs of one posting, the latest first, beside the settings now. A run keeps
    what it came to by the thresholds it was judged by, which were never recorded: today's are
    only for the scores the posting has, and only while the same model gave them."""

    settings: ScreeningSettings
    scores_model: str | None  # that gave the scores the posting has; None before any
    outdated: bool  # whether what those scores are of changed since: it is to be screened again
    runs: list[ScreeningRun]
    # The runs that asked the Focuses alone, by id (see `_asked_focuses_alone`)
    focuses_alone: set[int]


async def of_posting(session: AsyncSession, posting: JobPosting) -> PostingScreenings:
    settings = await screening_settings.read(session, owner_id=posting.owner_id)
    found = await session.scalars(
        select(ScreeningRun)
        .where(ScreeningRun.owner_id == posting.owner_id, ScreeningRun.job_posting_id == posting.id)
        .order_by(ScreeningRun.id.desc())
    )
    runs = list(found)
    has_scores = posting.screening_scores is not None
    return PostingScreenings(
        settings=settings,
        scores_model=posting.screened_model if has_scores else None,
        outdated=has_scores and posting.screened_content_hash != posting.content_hash,
        runs=runs,
        focuses_alone={
            run.id
            for position, run in enumerate(runs)
            if _asked_focuses_alone(run, runs[position + 1 :])
        },
    )


def _asked_focuses_alone(run: ScreeningRun, earlier: Sequence[ScreeningRun]) -> bool:
    """Whether the run asked the Focuses alone, or is to once it starts. A run from before that
    was recorded does not say, `focus_only` being set too on one whose own first request was
    answered (see `keep_first`). That request is never made twice for what a posting is screened
    on, so it is taken for one when a run just before it (`earlier` has the latest first), on the
    same, was answered."""
    if run.focuses_alone is not None:
        return run.focuses_alone
    if run.started_at is None:
        return run.focus_only

    def on_the_same(other: ScreeningRun) -> bool:
        if other.screening_version is not None and run.screening_version is not None:
            return other.screening_version == run.screening_version
        # From before it was kept, or a failed one it was taken off (see the model)
        return (other.content_hash, other.rules_hash, other.requested_model) == (
            run.content_hash,
            run.rules_hash,
            run.requested_model,
        )

    return run.focus_only and any(
        each.status == "done" or each.focus_only for each in takewhile(on_the_same, earlier)
    )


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
