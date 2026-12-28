"""Pipeline Extraction, and the automatic work that takes a Pipeline posting that screened in
to the Triage inbox: its extraction, then its Evaluation.

A Pipeline posting is due this work while it is open, screened in on its current text
(ADR 0002) and unacted (see `applications`). Screened-out and unscreened postings never are,
nor Manual Entries, which are extracted from their Clipping; except that the user can ask to
evaluate a posting anyway, whatever its Screening (see `evaluate_anyway`): it is then due
this work as if it screened in, through every later Screening and edit. An acted-on posting gets no
more automatic work: it keeps the Evaluation it has, outdated once its text changed, so that
past Triage and Applications stay anchored to what the user judged, and a re-run is the
user's to ask for. Its facts, like any Pipeline posting's, go as its text changes; its
extraction runs keep them.

Each change of a posting's text is a new version of it (see `job_postings.set_text`), and
each run is for the version current when it was queued. A posting needs its extraction while
none has read its current version, and its Evaluation once that extraction ended, done or
failed (the facts are for display, never an input to the Evaluation, ADR 0003), while no
Evaluation has judged that version. So every substantive edit runs both again, even one back
to an earlier text, and one at a time. A run that failed counts as read: its failure is
shown, and the user re-runs the Evaluation, since the same call would likely fail the same
way. One whose worker died does not count, nor one skipped. A posting loses the facts of its
earlier text as it changes, which its earlier runs keep. Work for an earlier version, still
under way, never holds up the current one's.

What is due is looked for every minute, and at once when it may have changed: whenever a
Screening or an extraction run ends. Each look queues the runs due, the newest published
posting first, up to `QUEUED_PER_LOOK` of each step, and the next look the rest: work under
way, waiting or not, never keeps a newer posting's off the queue, where it goes ahead of
every older one. Each run is automatic work: it waits behind every user-started run, starts
with the newest published posting, and waits off the queue while its Provider refuses calls
because of the account (see `llm_runs` and `waits`). As its turn comes it is skipped, without
a call, once no longer wanted: its posting closed, its text changed since it was queued, its
current text is not screened in, or the user acted on it. Its calls are recorded with their
tokens. A run takes its step's default model choice, the extraction step's being the one a
Manual Entry is read with.

While the owner has a step switched off (see `settings.switches`), no look queues its runs, and
an automatic one that has not started is skipped as its turn comes, so its postings stay due.
Extraction off holds every automatic Evaluation too, of the texts already extracted as well (see
`HELD_BY`). Screening off holds the automatic work of every text that has not screened in, though
the user asked to evaluate the posting anyway: the text it had then is done as work they started.
"""

import uuid
from collections.abc import Sequence
from typing import Any

import procrastinate
from sqlalchemy import ColumnElement, and_, exists, false, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from job_scout import queue
from job_scout.applications import domain as applications
from job_scout.evaluations import domain as evaluations
from job_scout.evaluations.models import Evaluation
from job_scout.job_postings import domain as job_postings
from job_scout.job_postings.extraction import ExtractedFields
from job_scout.job_postings.models import JobPosting
from job_scout.llm.interface import ModelLister
from job_scout.llm_runs import domain as llm_runs
from job_scout.llm_runs.domain import Refusal
from job_scout.pipeline_extraction.models import PipelineExtraction
from job_scout.posting_text import PostingText
from job_scout.settings import switches
from job_scout.settings.switches import SwitchedStage

# The most runs of each step one look queues for one owner: well above what the worker gets
# through in the minute until the next look
QUEUED_PER_LOOK = 500

# How often the worker looks for postings due their extraction or Evaluation
LOOK_CRON = "* * * * *"


# The steps that each step's automatic runs wait for while they are switched off
HELD_BY: dict[type[PipelineExtraction] | type[Evaluation], frozenset[SwitchedStage]] = {
    PipelineExtraction: frozenset(("extraction",)),
    Evaluation: frozenset(("extraction", "evaluation")),
}


def _due_work(owner_id: uuid.UUID | None = None) -> ColumnElement[bool]:
    """The open Pipeline postings, of the owner if given, that screened in on their current
    text, or that the user asked to evaluate anyway, and are unacted: the only ones automatic
    extraction and Evaluation are for."""
    clauses = [
        JobPosting.ats.is_not(None),
        JobPosting.closed_at.is_(None),
        job_postings.cleared_for_evaluation(),
        applications.unacted(),
    ]
    if owner_id is not None:
        clauses.append(JobPosting.owner_id == owner_id)
    return and_(*clauses)


def for_its_text(run_type: type[PipelineExtraction] | type[Evaluation]) -> ColumnElement[bool]:
    """A run of the posting, for the current version of its text."""
    return and_(
        run_type.job_posting_id == JobPosting.id,
        run_type.content_hash == JobPosting.content_hash,
        run_type.content_version == JobPosting.content_version,
    )


def _under_way(run_type: type[PipelineExtraction] | type[Evaluation]) -> ColumnElement[bool]:
    """Whether a run for the posting's current text is under way: queued, running or held by
    a wait. A user-started one counts whatever text it was queued for, since it reads the
    posting as it starts; an automatic one for an earlier version is skipped as its turn
    comes, if not already ended."""
    return exists().where(
        run_type.job_posting_id == JobPosting.id,
        run_type.status.in_(llm_runs.UNDER_WAY),
        or_(~run_type.automatic, for_its_text(run_type)),
    )


def _read_its_text(run_type: type[PipelineExtraction] | type[Evaluation]) -> ColumnElement[bool]:
    """Whether a run for the posting's current text ended, done or failed. A run replaced as
    stuck, or skipped, never ended its work."""
    return exists().where(
        for_its_text(run_type),
        run_type.status.in_(("done", "failed")),
        run_type.failure_kind.is_distinct_from("stuck"),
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


async def due(
    session: AsyncSession,
    *,
    owner_id: uuid.UUID,
    run_type: type[PipelineExtraction] | type[Evaluation],
) -> dict[bool, set[int]]:
    """The owner's postings that are due a run of the table, as the looks find them, before they
    are queued, or while a step switched off holds them: by whether a First Run brought them
    in."""
    needs = _needs_extraction() if run_type is PipelineExtraction else _needs_evaluation()
    found = await session.execute(
        select(JobPosting.in_first_run, JobPosting.id).where(_due_work(owner_id), needs)
    )
    postings: dict[bool, set[int]] = {True: set(), False: set()}
    for in_first_run, posting_id in found:
        postings[in_first_run].add(posting_id)
    return postings


async def is_coming(session: AsyncSession, posting: JobPosting) -> bool:
    """Whether the posting's extraction or Evaluation is queued or running, or a look is to queue
    it: not while a step switched off, or a wait, holds it."""
    off = await switches.switched_off(session, owner_id=posting.owner_id)
    due = [
        needs
        for run_type, needs in (
            (PipelineExtraction, _needs_extraction()),
            (Evaluation, _needs_evaluation()),
        )
        if not off & HELD_BY[run_type]
    ]
    looked_for = and_(_due_work(), or_(false(), *due))
    if "screening" in off:
        looked_for = and_(looked_for, job_postings.screened_in_on_its_text())
    on_the_queue = [
        exists().where(
            run_type.job_posting_id == JobPosting.id, run_type.status.in_(("queued", "running"))
        )
        for run_type in (PipelineExtraction, Evaluation)
    ]
    found = await session.scalar(
        select(JobPosting.id).where(JobPosting.id == posting.id, or_(looked_for, *on_the_queue))
    )
    return found is not None


async def not_screened_in(session: AsyncSession, *, owner_id: uuid.UUID) -> set[int]:
    """The owner's postings cleared only since the user asked to evaluate them anyway: those
    whose automatic work Screening holds while it is switched off."""
    found = await session.scalars(
        select(JobPosting.id).where(
            JobPosting.owner_id == owner_id,
            JobPosting.evaluate_anyway.is_(True),
            ~job_postings.screened_in_on_its_text(),
        )
    )
    return set(found)


async def due_extraction(session: AsyncSession, *, owner_id: uuid.UUID) -> list[PipelineExtraction]:
    """Queue a Pipeline Extraction of each of the owner's postings that needs one, in the
    session, and return them for the caller to commit and enqueue. A posting read before
    queued again after a failure of the current text loses the facts of an earlier one."""
    postings = await _due(session, owner_id, PipelineExtraction, _needs_extraction())
    for posting in postings:
        posting.extracted_fields = None
    runs = [
        PipelineExtraction(
            owner_id=owner_id,
            job_posting_id=posting.id,
            status="queued",
            automatic=True,  # the app's own work, unless the user asked to evaluate anyway
            content_hash=posting.content_hash,
            content_version=posting.content_version,
        )
        for posting in postings
    ]
    session.add_all(runs)
    return runs


async def due_evaluation(session: AsyncSession, *, owner_id: uuid.UUID) -> list[Evaluation]:
    """Queue an automatic Evaluation of each of the owner's postings that needs one, in the
    session, and return them for the caller to commit and enqueue."""
    postings = await _due(session, owner_id, Evaluation, _needs_evaluation())
    runs = [automatic_evaluation(posting) for posting in postings]
    session.add_all(runs)
    return runs


def automatic_evaluation(posting: JobPosting) -> Evaluation:
    """A queued automatic Evaluation of the posting's current text, not yet added."""
    run = evaluations.queued(posting, automatic=True)
    # The text it is queued for, until it reads the posting as it starts: one failed before
    # then still counts as having judged that text
    run.content_hash = posting.content_hash
    run.content_version = posting.content_version
    return run


async def _due(
    session: AsyncSession,
    owner_id: uuid.UUID,
    run_type: type[PipelineExtraction] | type[Evaluation],
    needs: ColumnElement[bool],
) -> list[JobPosting]:
    """The owner's postings that need a run of the table, the newest published first, up to
    `QUEUED_PER_LOOK`, locked until the transaction ends; but for those a step switched off
    holds. Gives up first on the owner's runs of the table that are stuck, automatic or for due
    work, so that their postings get new ones.

    A posting the user is acting on at the same time, which locks it, is left to the next
    look. Those found are read again once locked, so that a run, a Triage or an Application
    committed in the meantime counts."""
    # A user-started run under way holds the posting's work back (see `_under_way`) only
    # while it is not lost
    await llm_runs.give_up_on_stuck(
        session,
        run_type,
        owner_id=owner_id,
        including=run_type.job_posting_id.in_(select(JobPosting.id).where(_due_work(owner_id))),
    )
    off = await switches.switched_off(session, owner_id=owner_id, lock=True)
    if off & HELD_BY[run_type]:
        return []
    wanted = and_(_due_work(owner_id), needs)
    if "screening" in off:
        wanted = and_(wanted, job_postings.screened_in_on_its_text())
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


class NotScreened(Exception):
    """A Manual Entry is never screened, so it is always evaluated."""


async def evaluate_anyway(
    session: AsyncSession, posting: JobPosting
) -> tuple[PipelineExtraction | None, Evaluation | None]:
    """Mark the Pipeline posting to be evaluated whatever its Screening, from now on, and
    queue its extraction and its Evaluation of its current text in the session, as work the
    user started (see `_started_by_the_user`). Its later text, once changed, is extracted and
    evaluated as automatic work, as a posting that screened in. Raises `NotScreened` for a
    Manual Entry."""
    if posting.ats is None:
        raise NotScreened
    await job_postings.lock(session, posting)
    posting.evaluate_anyway = True
    return await _started_by_the_user(session, posting)


async def evaluate_now(
    session: AsyncSession, posting: JobPosting
) -> tuple[PipelineExtraction | None, Evaluation | None]:
    """Evaluate the posting without waiting for what its automatic work waits for: queue what
    is left to do on its current text, its extraction and its Evaluation, in the session, as
    work the user started (see `_started_by_the_user`). Its Screening stays as it is: one still
    to come decides, as for any posting, on which list it shows and whether a later text goes on
    by itself, unlike with `evaluate_anyway`. A Manual Entry has no extraction of its own."""
    await job_postings.lock(session, posting)
    return await _started_by_the_user(session, posting)


async def _started_by_the_user(
    session: AsyncSession, posting: JobPosting
) -> tuple[PipelineExtraction | None, Evaluation | None]:
    """Queue the extraction and the Evaluation of the locked posting's current text in the
    session, as work the user started, which goes ahead of every automatic run and which no
    wait holds; returns them for the caller to give their model choice, commit and enqueue.
    Both are queued at once, rather than one after the other, since the Evaluation never reads
    the facts (ADR 0003). Each only while none is done on the current text and none is under
    way, so asking again queues nothing more, but one that failed is tried again; one automatic
    and still waiting, or stuck, is replaced, and an automatic one for an earlier text, which no
    longer counts, is left to be skipped or to end. Raises `llm_runs.RunBusy` while one is
    locked: the caller rolls back, which lets go of the posting, and asks again."""
    extraction = None
    if posting.ats is not None and await _clear_for_the_user(session, posting, PipelineExtraction):
        extraction = PipelineExtraction(
            owner_id=posting.owner_id,
            job_posting_id=posting.id,
            status="queued",
            automatic=False,
            content_hash=posting.content_hash,
            content_version=posting.content_version,
        )
        session.add(extraction)
    evaluation = None
    if await _clear_for_the_user(session, posting, Evaluation):
        evaluation = evaluations.queued(posting)
        # The text it is queued for, as an automatic one's (see `automatic_evaluation`)
        evaluation.content_hash = posting.content_hash
        evaluation.content_version = posting.content_version
        session.add(evaluation)
    return extraction, evaluation


async def waiting(
    session: AsyncSession, *, owner_id: uuid.UUID, job_posting_ids: list[int]
) -> set[int]:
    """Which of the postings have the extraction of their current text held by a wait."""
    found = await session.scalars(
        select(JobPosting.id).where(
            JobPosting.owner_id == owner_id,
            JobPosting.id.in_(job_posting_ids),
            exists().where(
                for_its_text(PipelineExtraction), PipelineExtraction.status == "waiting"
            ),
        )
    )
    return set(found)


async def _clear_for_the_user[R: (PipelineExtraction, Evaluation)](
    session: AsyncSession, posting: JobPosting, run_type: type[R]
) -> bool:
    """Whether a run of the table the user starts can be queued for the posting's current
    text: none is done on it, and none is under way for it (see `_of_its_text`), but an
    automatic one still waiting, or a stuck one, which is replaced. A run of an earlier text
    never counts: it is skipped as its turn comes, or its result is of a text the posting no
    longer has. Raises `llm_runs.RunBusy`, rather than take a run that is only being held or
    queued again for one under way."""
    found = await session.scalars(
        select(run_type).where(run_type.job_posting_id == posting.id).order_by(run_type.id.desc())
    )
    runs = [run for run in found if _of_its_text(run, posting)]
    try:
        await llm_runs.clear_the_way(session, runs)
    except llm_runs.RunBusy:
        raise
    except llm_runs.RunUnderWay:
        return False
    # Read again by `clear_the_way` when under way: one may have finished since
    return not any(run.status == "done" and _reads_its_text(run, posting) for run in runs)


def _of_its_text(run: PipelineExtraction | Evaluation, posting: JobPosting) -> bool:
    """Whether the run is, or will be, of the posting's current text: one for it, or one the
    user started that is still queued, which reads the posting as it starts; unless that one
    was asked for only with the rest, for the text that screened in (see
    `applications.rerun_unacted`), which is skipped once the text changed."""
    if _reads_its_text(run, posting):
        return True
    for_screened_text = isinstance(run, Evaluation) and run.for_screened_text
    return not run.automatic and run.status == "queued" and not for_screened_text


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
    """Whether an extraction or Evaluation of a Pipeline posting is still wanted as its turn
    comes. An automatic one only while it is for the posting's current text (once the text
    changed, even back to the same, the new version is screened, and a run for it follows),
    that text screened in, or the user asked to evaluate the posting anyway, the user has not
    acted on it, and no step switched off holds it. A user-started one always is, the user
    having asked for it, unless it was asked for only with the rest, for the text that screened in
    (see `applications.rerun_unacted`): that one only while its text is the current one, and
    still screens in. None is, on any attempt, once a later run of the same step is under way
    for the posting's current text, or done on it (see `_superseded`)."""
    posting = await session.get_one(JobPosting, run.job_posting_id)
    if posting.ats is None:
        return True  # a Manual Entry's, which the user started
    if run.automatic:
        off = await switches.switched_off(session, owner_id=run.owner_id, lock=True)
        if off & HELD_BY[type(run)]:
            return False
        if "screening" in off and not job_postings.is_screened_in_on_its_text(posting):
            return False
    if await _superseded(session, run, posting):
        return False
    if not run.automatic and not (isinstance(run, Evaluation) and run.for_screened_text):
        return True
    if not _reads_its_text(run, posting) or not job_postings.is_cleared_for_evaluation(posting):
        return False
    if not run.automatic:
        return True  # the user's, acted on or not
    return not await applications.acted_on(session, posting)


async def _superseded(
    session: AsyncSession, run: PipelineExtraction | Evaluation, posting: JobPosting
) -> bool:
    """Whether a later run of the same step is under way for the posting's current text, or
    done on it (see `_of_its_text`), such as the user's Evaluate anyway beside an earlier
    run that is retried: the run would only do that one's work again, and be paid twice."""
    run_type = type(run)
    later = await session.scalars(
        select(run_type).where(
            run_type.job_posting_id == run.job_posting_id,
            run_type.id > run.id,
            run_type.status.in_((*llm_runs.UNDER_WAY, "done")),
        )
    )
    return any(isinstance(each, run_type) and _of_its_text(each, posting) for each in later.all())


def _reads_its_text(run: PipelineExtraction | Evaluation, posting: JobPosting) -> bool:
    """Whether the run is for the current version of the posting's text."""
    return (run.content_hash, run.content_version) == (
        posting.content_hash,
        posting.content_version,
    )


async def gather(session: AsyncSession, run: PipelineExtraction) -> PostingText | Refusal:
    """The posting's text as it is now, recorded on the run; or why it cannot run."""
    posting = await session.get_one(JobPosting, run.job_posting_id)
    if posting.ats is None:
        return Refusal("locked", "A Manual Entry is read from its Clipping")
    run.content_hash = posting.content_hash
    run.content_version = posting.content_version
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
    if not _reads_its_text(run, posting):
        return
    posting.extracted_fields = stored
    if posting.workplace_type is None:
        posting.workplace_type = result.workplace_type
