"""The background task that screens one Pipeline posting on Google's Gemini Decisions API:
an LLM run (see `llm_runs`), with one or two Decisions requests (see `questions`).

Each attempt reads the posting and the Screening Rules afresh. The second request is made
only when the first passes title and location for a Target Title with Focuses, nothing it
depends on changed meanwhile, and the limit in dollars it counts toward, Google's Monthly Cap or
the First Run Budget, does not hold it; each request
answered is recorded as a call of its own. The first is recorded, and its scores stored on the
posting, before the second is made. So a posting whose title and location scores are still good is
asked the second request alone: once thresholds loosened since make it pass, or when its
second request was put off, held, refused or failed.
"""

import logging
import uuid
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from job_scout import queue
from job_scout.job_postings.models import JobPosting
from job_scout.llm.decisions import Answers
from job_scout.llm.interface import Failure, Llm, Outcome
from job_scout.llm_runs import domain as llm_runs
from job_scout.llm_runs.domain import Refusal
from job_scout.llm_usage.models import CallStep
from job_scout.screening import domain as screening
from job_scout.screening import questions
from job_scout.screening.domain import Inputs
from job_scout.screening.models import ScreeningRun
from job_scout.screening.questions import Focus, ScreeningScores
from job_scout.settings import switches

logger = logging.getLogger(__name__)


class ScreeningTask:
    """Screens the posting against the current Screening Rules, and stores its scores."""

    run_type = ScreeningRun
    step: CallStep = "screening"
    # Once screened in, a posting goes on to its extraction and Evaluation
    follow_ups: tuple[str, ...] = (queue.PIPELINE_WORK_TASK,)

    async def posting(self, session: AsyncSession, run: ScreeningRun) -> JobPosting | None:
        return await session.get_one(JobPosting, run.job_posting_id)

    async def still_wanted(self, session: AsyncSession, run: ScreeningRun) -> bool:
        return await screening.still_wanted(session, run)

    async def unqueued(self, session: AsyncSession, owner_id: uuid.UUID) -> list[llm_runs.Unqueued]:
        # Switched off, no look queues it: the switch holds it, not any wait
        if "screening" in await switches.switched_off(session, owner_id=owner_id):
            return []
        return await screening.unqueued(session, owner_id=owner_id)

    async def gather(self, session: AsyncSession, run: ScreeningRun) -> Inputs | Refusal:
        return await screening.gather(session, run)

    async def call(self, llm: Llm, inputs: Inputs) -> Outcome[ScreeningScores]:
        """Ask the first request, unless its scores are still good, then the second if they
        call for it. Whatever goes wrong once the first was answered, its tokens are recorded,
        once: here, if the second may follow, else as this reports it, an unexpected error being
        a failure to retry, not a raise."""
        if inputs.scored is not None:
            focuses = inputs.rules.focuses_of(inputs.scored.matched_target_title())
            return await _ask_focuses(llm, inputs, inputs.scored, focuses)
        first_at = datetime.now(UTC)
        first = await llm.decide(questions.first_request(inputs.rules, inputs.posting))
        if isinstance(first.result, Failure):
            return _worded(first, first.result)
        try:
            scores = questions.first_scores(inputs.rules, first.result)
            verdict = questions.judge(
                inputs.rules,
                scores,
                inputs.thresholds,
                has_description=inputs.posting.description is not None,
            )
            if verdict != "needs_focus_check":
                return _worded(first, scores)
            focuses = inputs.rules.focuses_of(scores.matched_target_title())
            await inputs.record_first(first, first_at)
        except Exception as error:
            return _worded(first, _unexpected(error))
        # Recorded, so not to be reported again
        first = replace(first, usage=None, earlier_answered=first.usage is not None)
        try:
            if not await inputs.keep_first(scores):
                return _worded(first, scores)
            second = await _ask_focuses(llm, inputs, scores, focuses)
        except Exception as error:
            return _worded(first, _unexpected(error))
        return replace(second, earlier_answered=first.earlier_answered)

    async def record(
        self, session: AsyncSession, run: ScreeningRun, inputs: Inputs, result: ScreeningScores
    ) -> Refusal | None:
        await screening.record(session, run, result)
        return None


async def _ask_focuses(
    llm: Llm, inputs: Inputs, scores: ScreeningScores, focuses: Sequence[Focus]
) -> Outcome[ScreeningScores]:
    """The second request: the scores with those of the Focuses, or why it failed. One
    answered is reported whatever its answers are."""
    called_at = datetime.now(UTC)
    outcome = await llm.decide(questions.focus_request(inputs.posting, focuses))
    result: ScreeningScores | Failure
    try:
        result = (
            outcome.result
            if isinstance(outcome.result, Failure)
            else questions.with_focuses(scores, focuses, outcome.result)
        )
    except Exception as error:
        result = _unexpected(error)
    return replace(_worded(outcome, result), called_at=called_at)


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
        free_tier=outcome.free_tier,
        earlier_answered=outcome.earlier_answered,
    )


SCREENING = ScreeningTask()
