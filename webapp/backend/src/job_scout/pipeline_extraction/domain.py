"""Pipeline Extraction, and the automatic work that takes a Pipeline posting that screened in
to the Triage inbox: its extraction, then its Evaluation.

A Pipeline posting is due this work while it is open, screened in on its current text
(ADR 0002) and unacted (see `applications`). Screened-out and unscreened postings never are,
nor Manual Entries, which are extracted from their Clipping. An acted-on posting keeps the
extraction and the Evaluation it has, outdated once its text changed, so that past Triage
and Applications stay anchored to what the user judged; a re-run is the user's to ask for.

It needs its extraction while none has read its current text since that text last changed,
and its Evaluation once that extraction ended, done or failed (the facts are for display,
never an input to the Evaluation, ADR 0003), while no Evaluation has judged that text since.
So every substantive edit runs both again, even one back to an earlier text. A run that
failed counts as read: its failure is shown, and the user re-runs the Evaluation, since the
same call would likely fail the same way. One whose worker died does not count, nor one
skipped. A posting queued for its extraction again loses the facts of its earlier text, which
its earlier runs keep.

What is due is looked for every minute, and at once when it may have changed: whenever a
Screening or an extraction run ends. Each look queues the runs due, the newest published
posting first, up to `QUEUED_PER_LOOK` of each step, and the next look the rest: work under
way, waiting or not, never keeps a newer posting's off the queue, where it goes ahead of
every older one. Each run is automatic work: it waits behind every user-started run, starts
with the newest published posting, and waits off the queue while its Provider refuses calls
because of the account (see `llm_runs` and `waits`). As its turn comes it is skipped, without
a call, once no longer wanted: its posting closed, its text changed since it was queued, it
screened out, or the user acted on it. Its calls are recorded with their tokens. A run takes
its step's default model choice, the extraction step's being the one a Manual Entry is read
with.
"""

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

import procrastinate
from sqlalchemy import ColumnElement, and_, exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from job_scout import queue
from job_scout.applications import domain as applications
from job_scout.evaluations import domain as evaluations
from job_scout.evaluations.models import Evaluation
from job_scout.job_postings.extraction import ExtractedFields
from job_scout.job_postings.models import JobPosting
from job_scout.llm.interface import ModelLister
from job_scout.llm_runs import domain as llm_runs
from job_scout.llm_runs.domain import Refusal
from job_scout.pipeline_extraction.models import PipelineExtraction
from job_scout.posting_text import PostingText

# The most runs of each step one look queues for one owner: well above what the worker gets
# through in the minute until the next look
QUEUED_PER_LOOK = 500

# Before any posting's text was known to change
_NEVER = datetime(1970, 1, 1, tzinfo=UTC)

# How often the worker looks for postings due their extraction or Evaluation
LOOK_CRON = "* * * * *"


def _due_work(owner_id: uuid.UUID | None = None) -> ColumnElement[bool]:
    """The open Pipeline postings, of the owner if given, that screened in on their current
    text and are unacted: the only ones automatic extraction and Evaluation are for."""
    clauses = [
        JobPosting.ats.is_not(None),
        JobPosting.closed_at.is_(None),
        JobPosting.screened_in.is_(True),
        JobPosting.screened_content_hash == JobPosting.content_hash,
        applications.unacted(),
    ]
    if owner_id is not None:
        clauses.append(JobPosting.owner_id == owner_id)
    return and_(*clauses)


def _under_way(run_type: type[PipelineExtraction] | type[Evaluation]) -> ColumnElement[bool]:
    """Whether a run of the posting is under way: queued, running or held by a wait."""
    return exists().where(
        run_type.job_posting_id == JobPosting.id, run_type.status.in_(llm_runs.UNDER_WAY)
    )


def _read_its_text(run_type: type[PipelineExtraction] | type[Evaluation]) -> ColumnElement[bool]:
    """Whether a run of the posting ended, done or failed, on its current text since that last
    changed. A run replaced as stuck, or skipped, never ended its work."""
    return exists().where(
        run_type.job_posting_id == JobPosting.id,
        run_type.status.in_(("done", "failed")),
        run_type.failure_kind.is_distinct_from("stuck"),
        run_type.content_hash == JobPosting.content_hash,
        run_type.finished_at >= func.coalesce(JobPosting.content_changed_at, _NEVER),
    )


def _needs_extraction() -> ColumnElement[bool]:
    return and_(~_under_way(PipelineExtraction), ~_read_its_text(PipelineExtraction))


def _needs_evaluation() -> ColumnElement[bool]:
    """Its extraction ended on its current text, and no Evaluation judged that text yet."""
    return and_(
        ~_under_way(PipelineExtraction),
        _read_its_text(PipelineExtraction),
        ~_under_way(Evaluation),
        ~_read_its_text(Evaluation),
    )


async def due_extraction(session: AsyncSession, *, owner_id: uuid.UUID) -> list[PipelineExtraction]:
    """Queue a Pipeline Extraction of each of the owner's postings that needs one, in the
    session, and return them for the caller to commit and enqueue. A posting read before
    loses the facts of its earlier text until then."""
    postings = await _due(session, owner_id, PipelineExtraction, _needs_extraction())
    for posting in postings:
        posting.extracted_fields = None
    runs = [
        PipelineExtraction(
            owner_id=owner_id,
            job_posting_id=posting.id,
            status="queued",
            automatic=True,  # every Pipeline Extraction is the app's own work
            content_hash=posting.content_hash,
        )
        for posting in postings
    ]
    session.add_all(runs)
    return runs


async def due_evaluation(session: AsyncSession, *, owner_id: uuid.UUID) -> list[Evaluation]:
    """Queue an automatic Evaluation of each of the owner's postings that needs one, in the
    session, and return them for the caller to commit and enqueue."""
    postings = await _due(session, owner_id, Evaluation, _needs_evaluation())
    runs = []
    for posting in postings:
        run = evaluations.queued(posting, automatic=True)
        # The text it is queued for, until it reads the posting as it starts: one failed
        # before then still counts as having judged that text
        run.content_hash = posting.content_hash
        runs.append(run)
    session.add_all(runs)
    return runs


async def _due(
    session: AsyncSession,
    owner_id: uuid.UUID,
    run_type: type[PipelineExtraction] | type[Evaluation],
    needs: ColumnElement[bool],
) -> list[JobPosting]:
    """The owner's postings that need a run of the table, the newest published first, up to
    `QUEUED_PER_LOOK`, locked until the transaction ends. Gives up on the owner's automatic
    runs that are stuck first, so that their postings get new ones.

    A posting the user is acting on at the same time, which locks it, is left to the next
    look. Those found are read again once locked, so that a run, a Triage or an Application
    committed in the meantime counts."""
    await llm_runs.give_up_on_stuck(session, run_type, owner_id=owner_id)
    wanted = and_(_due_work(owner_id), needs)
    newest_first = (
        func.coalesce(JobPosting.ats_published_at, JobPosting.created_at).desc(),
        JobPosting.id.desc(),
    )
    locked = (
        await session.scalars(
            select(JobPosting.id)
            .where(wanted)
            .order_by(*newest_first)
            .limit(QUEUED_PER_LOOK)
            .with_for_update(skip_locked=True)
        )
    ).all()
    if not locked:
        return []
    found = await session.scalars(
        select(JobPosting)
        .where(JobPosting.id.in_(locked), wanted)
        .order_by(*newest_first)
        .execution_options(populate_existing=True)
    )
    return list(found)


async def _lock(session: AsyncSession, owner_id: uuid.UUID) -> None:
    """Lock the owner's look until the transaction ends, so that two looks never queue the
    same posting twice."""
    key = func.hashtextextended(f"pipeline-work:{owner_id}", 0)
    await session.execute(select(func.pg_advisory_xact_lock(key)))


def register(
    task_queue: procrastinate.App, extraction: llm_runs.AnyTask, evaluation: llm_runs.AnyTask
) -> None:
    """Register the look for postings due their extraction or Evaluation, every minute and
    when asked (see `queue.look_soon`), which queues runs of these tasks."""

    async def look(context: procrastinate.JobContext, timestamp: int) -> None:
        sessions: async_sessionmaker[AsyncSession] = context.additional_context["sessions"]
        lister: ModelLister = context.additional_context["lister"]
        assert context.app is not None
        await queue_work(sessions, context.app, lister, extraction, evaluation)

    registered = task_queue.task(
        name=queue.PIPELINE_WORK_TASK, pass_context=True, queueing_lock=queue.PIPELINE_WORK_TASK
    )(look)
    task_queue.periodic(cron=LOOK_CRON, priority=queue.USER_STARTED_PRIORITY)(registered)


async def queue_work(
    sessions: async_sessionmaker[AsyncSession],
    task_queue: procrastinate.App,
    lister: ModelLister,
    extraction: llm_runs.AnyTask,
    evaluation: llm_runs.AnyTask,
) -> None:
    """Queue the extraction and Evaluation due for every owner's postings."""
    async with sessions() as session:
        owners: Sequence[uuid.UUID] = (
            await session.scalars(select(JobPosting.owner_id).where(_due_work()).distinct())
        ).all()
    for owner_id in owners:
        async with sessions() as session:
            await _lock(session, owner_id)
            extractions = await due_extraction(session, owner_id=owner_id)
            await llm_runs.commit_and_enqueue(session, task_queue, lister, extraction, *extractions)
        async with sessions() as session:
            await _lock(session, owner_id)
            runs = await due_evaluation(session, owner_id=owner_id)
            await llm_runs.commit_and_enqueue(session, task_queue, lister, evaluation, *runs)


async def still_wanted(session: AsyncSession, run: PipelineExtraction | Evaluation) -> bool:
    """Whether an automatic extraction or Evaluation of a Pipeline posting is still wanted
    as its turn comes: not once the posting's text changed since it was queued (its new text
    is screened, and a run for it follows), it screened out, or the user acted on it."""
    posting = await session.get_one(JobPosting, run.job_posting_id)
    if posting.ats is None:
        return True  # a Manual Entry's
    if run.content_hash is not None and run.content_hash != posting.content_hash:
        return False
    if posting.screened_in is False:
        return False
    return not await applications.acted_on(session, posting)


async def gather(session: AsyncSession, run: PipelineExtraction) -> PostingText | Refusal:
    """The posting's text as it is now, recorded on the run; or why it cannot run."""
    posting = await session.get_one(JobPosting, run.job_posting_id)
    if posting.ats is None:
        return Refusal("locked", "A Manual Entry is read from its Clipping")
    run.content_hash = posting.content_hash
    return PostingText.of(posting)


async def record(session: AsyncSession, run: PipelineExtraction, result: ExtractedFields) -> None:
    """Store the facts read on the run, and on the posting if its text is still the one read:
    one that changed since needs its extraction again. The posting's workplace type is filled
    in from them only when its ATS gave none, so the ATS's own never is overwritten."""
    stored: dict[str, Any] = result.model_dump(mode="json")
    run.extracted_fields = stored
    posting = await session.get_one(
        JobPosting, run.job_posting_id, with_for_update=True, populate_existing=True
    )
    if posting.content_hash != run.content_hash:
        return
    posting.extracted_fields = stored
    if posting.workplace_type is None:
        posting.workplace_type = result.workplace_type
