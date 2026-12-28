"""How a Job Posting appears in lists and on its page: with its Triage, its Evaluations,
its live Application, and the Screening questions it failed.

The lists are views over the user's postings, decided by the Triage, whether the
posting is closed, its Evaluations and its Screening. An untriaged Pipeline posting that
screened out, unless the user asked to evaluate it anyway, is on the Screened out list
alone, rather than waiting to be evaluated or on the inbox or skip list by an Evaluation
of a text, or Screening Rules, it no longer screens in on: near misses first, by how far
below the owner's Screening thresholds it scored. A triaged one stays on its
Triage's list.
"""

import uuid
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import ColumnElement, and_, exists
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer, undefer

from job_scout.applications import domain as applications
from job_scout.applications.models import Application
from job_scout.evaluations import domain as evaluations
from job_scout.evaluations.models import Evaluation
from job_scout.evaluations.prompt import Recommendation
from job_scout.job_postings import domain as job_postings
from job_scout.job_postings.models import JobPosting
from job_scout.pipeline_extraction import domain as pipeline_extraction
from job_scout.posting_view.schemas import (
    JobPostingCommonRead,
    JobPostingDetailRead,
    JobPostingListItemRead,
    JobPostingRead,
    WaitingStep,
)
from job_scout.screening import domain as screening
from job_scout.screening.questions import ScreeningScores
from job_scout.screening.schemas import ScreeningTodayRead
from job_scout.settings import screening as screening_settings
from job_scout.settings.screening import PostingThresholds, ScreeningQuestion
from job_scout.triage import domain as triage
from job_scout.triage.models import Triage
from job_scout.waits import domain as waits
from job_scout.watchlist import logos

ListName = Literal[
    "inbox", "screened-out", "skip", "not-evaluated", "shortlist", "later", "ignored"
]
Sort = Literal["score", "age", "near-miss"]

# How a query loads postings for a list: without their long texts, which it does not show.
# Nothing `entries`, `listing` or `list_item` does may read one of them: that raises
FOR_A_LIST = (
    defer(JobPosting.description, raiseload=True),
    defer(JobPosting.pasted_text, raiseload=True),
    defer(JobPosting.raw_ats_payload, raiseload=True),
    undefer(JobPosting.has_description),
)


@dataclass(frozen=True)
class Entry:
    """A posting as a list shows it."""

    posting: JobPosting
    triage: Triage | None
    latest_evaluation: Evaluation | None  # done or not
    current_evaluation: Evaluation | None  # the latest done one
    application: Application | None  # the live one
    thresholds: PostingThresholds  # the owner's, which its scores are shown against
    waits_for: WaitingStep | None  # of its automatic work, off the queue

    def screening_scores(self) -> ScreeningScores | None:
        scores = self.posting.screening_scores
        return None if scores is None else ScreeningScores.model_validate(scores)

    def screening_failed(self) -> dict[ScreeningQuestion, float]:
        """The score of each Screening question the posting failed; none before it is
        screened."""
        scores = self.screening_scores()
        return {} if scores is None else scores.failed(self.thresholds)

    def screened_out(self) -> bool:
        """Whether it is a Pipeline posting that screened out, which the user has not asked
        to evaluate anyway."""
        posting = self.posting
        return (
            posting.ats is not None and posting.screened_in is False and not posting.evaluate_anyway
        )


async def entries(
    session: AsyncSession, *, owner_id: uuid.UUID, postings: list[JobPosting]
) -> list[Entry]:
    ids = [posting.id for posting in postings]
    triages = await triage.triages_by_posting(session, owner_id=owner_id, job_posting_ids=ids)
    latest = await evaluations.latest_by_posting(session, owner_id=owner_id, job_posting_ids=ids)
    current = await evaluations.current_by_posting(session, owner_id=owner_id, job_posting_ids=ids)
    live_applications = await applications.live_by_posting(
        session, owner_id=owner_id, job_posting_ids=ids
    )
    thresholds = (await screening_settings.read(session, owner_id=owner_id)).posting
    acted_on = {*triages, *live_applications}
    steps = await _waiting_steps(session, owner_id, postings, latest, acted_on)
    return [
        Entry(
            posting,
            triages.get(posting.id),
            latest.get(posting.id),
            current.get(posting.id),
            live_applications.get(posting.id),
            thresholds,
            steps.get(posting.id),
        )
        for posting in postings
    ]


async def _waiting_steps(
    session: AsyncSession,
    owner_id: uuid.UUID,
    postings: list[JobPosting],
    latest: dict[int, Evaluation],
    acted_on: set[int],
) -> dict[int, WaitingStep]:
    """The step each posting waits for, of those on their way to an Evaluation of their current
    text that a wait holds."""
    in_place = await waits.listed(session, owner_id=owner_id)
    if not in_place:
        return {}
    screening_held = await screening.held(session, owner_id=owner_id, now_waiting=in_place)
    extractions_waiting = await pipeline_extraction.waiting(
        session, owner_id=owner_id, job_posting_ids=[posting.id for posting in postings]
    )

    def step(posting: JobPosting) -> WaitingStep | None:
        # Only work still due as its turn comes (see `pipeline_extraction.still_wanted`): a run
        # held for an earlier text, or a Screening since withdrawn, is skipped then
        if posting.id in acted_on:
            return None
        cleared = job_postings.is_cleared_for_evaluation(posting)
        run = latest.get(posting.id)
        if run is not None:
            if run.status in ("queued", "running"):
                return None
            of_its_text = (run.content_hash, run.content_version) == (
                posting.content_hash,
                posting.content_version,
            )
            if of_its_text and run.status != "waiting":
                return None  # its text was evaluated, or failed to be
            if of_its_text and cleared:
                return "evaluation"
        if cleared:
            return "extraction" if posting.id in extractions_waiting else None
        return "screening" if screening_held.holds(posting) else None

    return {
        posting.id: found
        for posting in postings
        # A closed posting gets no more automatic work
        if posting.closed_at is None and (found := step(posting)) is not None
    }


async def reads(
    session: AsyncSession, *, owner_id: uuid.UUID, postings: list[JobPosting]
) -> list[JobPostingRead]:
    """The postings as the API returns them, with their full text."""
    found = await entries(session, owner_id=owner_id, postings=postings)
    return [_read_as(JobPostingRead, entry) for entry in found]


async def read(session: AsyncSession, posting: JobPosting) -> JobPostingDetailRead:
    """The posting by itself, as the API returns it."""
    [found] = await reads(session, owner_id=posting.owner_id, postings=[posting])
    logo_url = (
        None
        if posting.ats is None or posting.ats_board is None
        else await logos.url_of_board(
            session, owner_id=posting.owner_id, ats=posting.ats, ats_board=posting.ats_board
        )
    )
    settings = await screening_settings.read(session, owner_id=posting.owner_id)
    return JobPostingDetailRead(
        **dict(found),
        company_logo_url=logo_url,
        screening_today=ScreeningTodayRead.of(
            posting, settings, await screening.latest_status(session, posting)
        ),
    )


def list_item(entry: Entry) -> JobPostingListItemRead:
    """The posting as a list returns it, loaded with `FOR_A_LIST`."""
    return _read_as(JobPostingListItemRead, entry)


def _read_as[R: JobPostingCommonRead](schema: type[R], entry: Entry) -> R:
    return schema.of(
        entry.posting,
        entry.latest_evaluation,
        current_evaluation=entry.current_evaluation,
        triage=entry.triage,
        application=entry.application,
        thresholds=entry.thresholds,
        waits_for=entry.waits_for,
    )


def routed(entry: Entry) -> Recommendation | None:
    """What the posting is routed by: the stored (gated) recommendation, except for a
    disqualified but recommended posting, which goes by the LLM's own."""
    run = entry.current_evaluation
    if run is None:
        return None
    if run.disqualified_but_recommended:
        return run.llm_recommendation
    return run.recommendation


def may_be_in_list(name: ListName) -> ColumnElement[bool]:
    """Whether a posting can be on the list, in a query: what is cheap to tell there of
    `in_list`, the exact rule, so that only these postings are loaded for it. It must hold for
    every posting `in_list` keeps, and may hold for others: change the two together."""
    its_triage = exists().where(
        Triage.job_posting_id == JobPosting.id, Triage.owner_id == JobPosting.owner_id
    )
    open_ = JobPosting.closed_at.is_(None)
    match name:
        case "inbox" | "skip":
            evaluated = exists().where(
                Evaluation.job_posting_id == JobPosting.id,
                Evaluation.owner_id == JobPosting.owner_id,
                Evaluation.status == "done",
            )
            return and_(~its_triage, open_, evaluated)
        case "screened-out":
            return and_(
                ~its_triage,
                open_,
                JobPosting.ats.is_not(None),
                JobPosting.screened_in.is_(False),
                JobPosting.evaluate_anyway.is_(False),
            )
        case "not-evaluated":
            return and_(~its_triage, open_)
        case "shortlist":
            return its_triage.where(Triage.value == "interested")
        case "later":
            return and_(its_triage.where(Triage.value == "maybe"), open_)
        case "ignored":
            return and_(its_triage.where(Triage.value == "ignored"), open_)


def in_list(entry: Entry, name: ListName) -> bool:
    """Whether the posting is on the list (see `may_be_in_list`, which goes with it)."""
    triage = entry.triage.value if entry.triage else None
    open_ = entry.posting.closed_at is None
    match name:
        case "inbox":
            return (
                triage is None
                and open_
                and not entry.screened_out()
                and routed(entry) in ("apply", "maybe")
            )
        case "screened-out":
            return triage is None and open_ and entry.screened_out()
        case "skip":
            return triage is None and open_ and not entry.screened_out() and routed(entry) == "skip"
        case "not-evaluated":
            return (
                triage is None
                and open_
                and entry.current_evaluation is None
                and not entry.screened_out()
            )
        case "shortlist":
            return triage == "interested"
        case "later":
            return triage == "maybe" and open_
        case "ignored":
            return triage == "ignored" and open_


DEFAULT_SORT: dict[ListName, Sort] = {
    "inbox": "score",
    "screened-out": "near-miss",
    "skip": "score",
    "not-evaluated": "age",
    "shortlist": "age",
    "later": "age",
    "ignored": "age",
}


def listing(
    all_entries: list[Entry],
    name: ListName,
    sort: Sort | None,
    failing: ScreeningQuestion | None = None,
) -> list[Entry]:
    """The entries on a list, only those that failed the Screening question `failing` if
    given: by score, highest first and unscored last; by age, newest first; or near misses
    first, by how far below the thresholds they scored, unscreened last. Equal ones keep the
    newest first."""
    members = [entry for entry in all_entries if in_list(entry, name)]
    if failing is not None:
        members = [entry for entry in members if failing in entry.screening_failed()]
    members.sort(key=lambda e: (e.posting.created_at, e.posting.id), reverse=True)
    match sort or DEFAULT_SORT[name]:
        case "score":
            members.sort(key=_score_desc)
        case "near-miss":
            members.sort(key=_shortfall)
        case "age":
            pass
    return members


def _shortfall(entry: Entry) -> tuple[bool, float]:
    return near_miss(entry.screening_scores(), entry.thresholds)


def near_miss(scores: ScreeningScores | None, thresholds: PostingThresholds) -> tuple[bool, float]:
    """What postings sort by for near misses to come first: how far below the thresholds they
    scored, unscreened last."""
    return (scores is None, 0.0 if scores is None else scores.shortfall(thresholds))


def _score_desc(entry: Entry) -> tuple[bool, int]:
    run = entry.current_evaluation
    score = None if run is None or run.result is None else run.result["score"]
    return (score is None, 0 if score is None else -score)
