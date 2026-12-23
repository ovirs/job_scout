"""The background task that reads a Pipeline posting with the LLM: an LLM run (see
`llm_runs`), automatic unless the user asked to evaluate the posting anyway.

Each attempt reads the posting afresh. The facts are the same as a Manual Entry's, without
its Envelope, which the ATS gave, nor the lines its description runs between.
"""

from sqlalchemy.ext.asyncio import AsyncSession

from job_scout import queue
from job_scout.evaluations.tasks import EvaluationTask
from job_scout.job_postings.extraction import ExtractedFields
from job_scout.job_postings.models import JobPosting
from job_scout.llm.interface import Llm, Outcome, Step
from job_scout.llm_runs.domain import Refusal
from job_scout.pipeline_extraction import domain as pipeline_extraction
from job_scout.pipeline_extraction.models import PipelineExtraction
from job_scout.posting_text import PostingText


class PipelineExtractionTask:
    """Reads the posting's text and stores the facts on it."""

    run_type = PipelineExtraction
    step: Step = "extraction"
    # Once extracted, a posting goes on to its Evaluation
    follow_ups: tuple[str, ...] = (queue.PIPELINE_WORK_TASK,)

    async def posting(self, session: AsyncSession, run: PipelineExtraction) -> JobPosting | None:
        return await session.get_one(JobPosting, run.job_posting_id)

    async def still_wanted(self, session: AsyncSession, run: PipelineExtraction) -> bool:
        return await pipeline_extraction.still_wanted(session, run)

    async def gather(self, session: AsyncSession, run: PipelineExtraction) -> PostingText | Refusal:
        return await pipeline_extraction.gather(session, run)

    async def call(self, llm: Llm, inputs: PostingText) -> Outcome[ExtractedFields]:
        return await llm.extract_pipeline_posting(inputs.render())

    async def record(
        self,
        session: AsyncSession,
        run: PipelineExtraction,
        inputs: PostingText,
        result: ExtractedFields,
    ) -> Refusal | None:
        await pipeline_extraction.record(session, run, result)
        return None


PIPELINE_EXTRACTION = PipelineExtractionTask()

# The Evaluation task as the worker runs it: an automatic Evaluation of a Pipeline posting is
# skipped once the posting no longer wants it. Queueing an Evaluation, anywhere, needs no
# more than `evaluations.tasks.EVALUATION`, which shares its table.
WORKER_EVALUATION = EvaluationTask(wanted=pipeline_extraction.still_wanted)
