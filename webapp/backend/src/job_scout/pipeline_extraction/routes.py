import asyncio
import uuid
from collections.abc import Awaitable, Callable

import procrastinate
from fastapi import APIRouter, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from job_scout.evaluations.models import Evaluation
from job_scout.evaluations.tasks import EVALUATION
from job_scout.job_postings.models import JobPosting
from job_scout.job_postings.routes import job_posting_or_404
from job_scout.llm.interface import ModelChoice, ModelLister
from job_scout.llm_runs import domain as llm_runs
from job_scout.llm_runs.schemas import LlmRunStart
from job_scout.pipeline_extraction import domain as pipeline_extraction
from job_scout.pipeline_extraction.models import PipelineExtraction
from job_scout.pipeline_extraction.tasks import PIPELINE_EXTRACTION
from job_scout.posting_view import domain as posting_view
from job_scout.posting_view.schemas import JobPostingDetailRead
from job_scout.routing import Lister, Owner, Session, TaskQueue
from job_scout.settings.routes import SET_UP, run_choice_refusals

router = APIRouter(prefix="/api")

# What queues the runs the user asked for of a posting, its extraction and its Evaluation
type QueueRuns = Callable[
    [AsyncSession, JobPosting], Awaitable[tuple[PipelineExtraction | None, Evaluation | None]]
]

# How often, and how far apart, a posting whose run is locked is asked for again
BUSY_TRIES = 20
BUSY_RETRY_SECONDS = 0.1


@router.post("/job-postings/{job_posting_id}/evaluate-anyway", dependencies=[SET_UP])
async def evaluate_anyway(
    job_posting_id: int, session: Session, task_queue: TaskQueue, lister: Lister, owner: Owner
) -> JobPostingDetailRead:
    """Evaluate a Pipeline posting whatever its Screening: from now on, through every later
    Screening and edit, it goes on to its extraction and Evaluation as if it screened in.
    Its extraction and Evaluation of its current text are queued at once, as work the user
    started, ahead of every automatic run, on each step's default model choice; asked again,
    nothing more is queued while they are under way or once they are done, but one that
    failed is tried again. Refused for a Manual Entry, which is never screened."""
    try:
        posting, extraction, evaluation = await _once_free(
            session, owner, job_posting_id, pipeline_extraction.evaluate_anyway
        )
    except pipeline_extraction.NotScreened:
        raise HTTPException(
            status_code=409,
            detail="A Manual Entry is never screened, so it is always evaluated",
        ) from None
    return await _start(session, task_queue, lister, posting, extraction, evaluation)


@router.post("/job-postings/{job_posting_id}/evaluate-now", dependencies=[SET_UP])
async def evaluate_now(
    job_posting_id: int,
    session: Session,
    task_queue: TaskQueue,
    lister: Lister,
    owner: Owner,
    body: LlmRunStart | None = None,
) -> JobPostingDetailRead:
    """Evaluate a posting whose automatic work waits, for a Monthly Cap say, without waiting:
    what is left of its extraction and Evaluation of its current text is queued at once, as work
    the user started, which no wait holds; the Evaluation on the given model choice, else its
    step's default. Its Screening is left to come, and decides as ever on which list it shows.
    Asked again, nothing more is queued while they are under way or once they are done, but one
    that failed is tried again."""
    posting, extraction, evaluation = await _once_free(
        session, owner, job_posting_id, pipeline_extraction.evaluate_now
    )
    chosen = None if body is None else body.choice()
    return await _start(session, task_queue, lister, posting, extraction, evaluation, chosen)


async def _once_free(
    session: AsyncSession, owner: uuid.UUID, job_posting_id: int, queue_runs: QueueRuns
) -> tuple[JobPosting, PipelineExtraction | None, Evaluation | None]:
    """The posting, with the runs `queue_runs` queued for it. While one of its runs is locked,
    being held or queued again, say, which takes a moment, it is asked again, with the posting
    let go of in between; refused if that lasts, so the user never takes it for done."""
    for _ in range(BUSY_TRIES):
        posting = await job_posting_or_404(session, owner, job_posting_id)
        try:
            return posting, *await queue_runs(session, posting)
        except llm_runs.RunBusy:
            await session.rollback()
            await asyncio.sleep(BUSY_RETRY_SECONDS)
    raise HTTPException(
        status_code=409, detail="The posting's work is being moved right now. Try again."
    )


async def _start(
    session: AsyncSession,
    task_queue: procrastinate.App,
    lister: ModelLister,
    posting: JobPosting,
    extraction: PipelineExtraction | None,
    evaluation: Evaluation | None,
    chosen: ModelChoice | None = None,
) -> JobPostingDetailRead:
    """Commit and enqueue the posting's new runs, the Evaluation on the model choice if given,
    and return the posting."""
    with run_choice_refusals():
        if extraction is not None:
            await llm_runs.choose(session, lister, PIPELINE_EXTRACTION, extraction, None)
        if evaluation is not None:
            await llm_runs.choose(session, lister, EVALUATION, evaluation, chosen)
    extractions = [] if extraction is None else [extraction]
    await llm_runs.commit_and_enqueue(
        session, task_queue, lister, PIPELINE_EXTRACTION, *extractions
    )
    runs = [] if evaluation is None else [evaluation]
    await llm_runs.commit_and_enqueue(session, task_queue, lister, EVALUATION, *runs)
    return await posting_view.read(session, posting)
