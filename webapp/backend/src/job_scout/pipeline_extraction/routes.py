from fastapi import APIRouter, HTTPException

from job_scout.evaluations.tasks import EVALUATION
from job_scout.job_postings.routes import job_posting_or_404
from job_scout.llm_runs import domain as llm_runs
from job_scout.pipeline_extraction import domain as pipeline_extraction
from job_scout.pipeline_extraction.tasks import PIPELINE_EXTRACTION
from job_scout.posting_view import domain as posting_view
from job_scout.posting_view.schemas import JobPostingRead
from job_scout.routing import Lister, Owner, Session, TaskQueue
from job_scout.settings.routes import SET_UP, run_choice_refusals

router = APIRouter(prefix="/api")


@router.post("/job-postings/{job_posting_id}/evaluate-anyway", dependencies=[SET_UP])
async def evaluate_anyway(
    job_posting_id: int, session: Session, task_queue: TaskQueue, lister: Lister, owner: Owner
) -> JobPostingRead:
    """Evaluate a Pipeline posting whatever its Screening: from now on, through every later
    Screening and edit, it goes on to its extraction and Evaluation as if it screened in.
    Its extraction and Evaluation of its current text are queued at once, as work the user
    started, ahead of every automatic run, on each step's default model choice; asked again,
    nothing more is queued while they are under way or once they are done, but one that
    failed is tried again. Refused for a Manual Entry, which is never screened."""
    posting = await job_posting_or_404(session, owner, job_posting_id)
    try:
        extraction, evaluation = await pipeline_extraction.evaluate_anyway(session, posting)
    except pipeline_extraction.NotScreened:
        raise HTTPException(
            status_code=409,
            detail="A Manual Entry is never screened, so it is always evaluated",
        ) from None
    with run_choice_refusals():
        if extraction is not None:
            await llm_runs.choose(session, lister, PIPELINE_EXTRACTION, extraction, None)
        if evaluation is not None:
            await llm_runs.choose(session, lister, EVALUATION, evaluation, None)
    extractions = [] if extraction is None else [extraction]
    await llm_runs.commit_and_enqueue(
        session, task_queue, lister, PIPELINE_EXTRACTION, *extractions
    )
    runs = [] if evaluation is None else [evaluation]
    await llm_runs.commit_and_enqueue(session, task_queue, lister, EVALUATION, *runs)
    return await posting_view.read(session, posting)
