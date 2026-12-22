"""The background task that screens one Pipeline posting on Google's Gemini Decisions API:
an LLM run (see `llm_runs`), with one or two Decisions requests (see `questions`).

Each attempt reads the posting and the Screening Rules afresh. The second request is made
only when the first passes title and location for a Target Title with Focuses; each request
answered is recorded as a call of its own.
"""

import logging
from dataclasses import replace

from sqlalchemy.ext.asyncio import AsyncSession

from job_scout.job_postings.models import JobPosting
from job_scout.llm.decisions import Answers
from job_scout.llm.interface import Failure, Llm, Outcome
from job_scout.llm_runs.domain import Refusal
from job_scout.llm_usage.models import CallStep
from job_scout.screening import domain as screening
from job_scout.screening import questions
from job_scout.screening.domain import Inputs
from job_scout.screening.models import ScreeningRun
from job_scout.screening.questions import ScreeningScores

logger = logging.getLogger(__name__)


class ScreeningTask:
    """Screens the posting against the current Screening Rules, and stores its scores."""

    run_type = ScreeningRun
    step: CallStep = "screening"

    async def posting(self, session: AsyncSession, run: ScreeningRun) -> JobPosting | None:
        return await session.get_one(JobPosting, run.job_posting_id)

    async def gather(self, session: AsyncSession, run: ScreeningRun) -> Inputs | Refusal:
        return await screening.gather(session, run)

    async def call(self, llm: Llm, inputs: Inputs) -> Outcome[ScreeningScores]:
        """Ask the first request, then the second if the first calls for it. Whatever goes
        wrong once the first was answered, it is still reported, so its tokens are
        recorded: an unexpected error is a failure to retry, not a raise."""
        first = await llm.decide(questions.first_request(inputs.rules, inputs.posting))
        if isinstance(first.result, Failure):
            return _worded(first, first.result)
        try:
            answered = questions.first_answers(inputs.rules, first.result)
            focuses = answered.focuses_to_ask(inputs.posting, questions.thresholds(inputs.model))
            if not focuses:
                return _worded(first, answered.scores())
        except Exception as error:
            return _worded(first, _unexpected(error))
        earlier = (*first.earlier_calls, *((first.usage,) if first.usage else ()))
        try:
            second = await llm.decide(questions.focus_request(inputs.posting, focuses))
        except Exception as error:
            return replace(_worded(first, _unexpected(error)), usage=None, earlier_calls=earlier)
        result: ScreeningScores | Failure
        try:
            result = (
                second.result
                if isinstance(second.result, Failure)
                else answered.scores(questions.focus_scores(focuses, second.result))
            )
        except Exception as error:
            result = _unexpected(error)
        return Outcome(
            result=result,
            provider=second.provider,
            model=second.model,
            prompt_version=questions.WORDING_VERSION,
            usage=second.usage,
            earlier_calls=earlier,
        )

    async def record(
        self, session: AsyncSession, run: ScreeningRun, inputs: Inputs, result: ScreeningScores
    ) -> Refusal | None:
        await screening.record(session, run, result)
        return None


def _unexpected(error: Exception) -> Failure:
    logger.exception("Screening failed after a Decisions request was answered")
    return Failure("error", f"Unexpected error: {error!r}")


def _worded(
    outcome: Outcome[Answers], result: ScreeningScores | Failure
) -> Outcome[ScreeningScores]:
    """The request's outcome, as Screening's, in its wording's version."""
    return Outcome(
        result=result,
        provider=outcome.provider,
        model=outcome.model,
        prompt_version=questions.WORDING_VERSION,
        usage=outcome.usage,
        earlier_calls=outcome.earlier_calls,
    )


SCREENING = ScreeningTask()
