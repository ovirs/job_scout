"""The background task that screens one Pipeline posting on Google's Gemini Decisions API:
an LLM run (see `llm_runs`), with one or two Decisions requests (see `questions`).

Each attempt reads the posting and the Screening Rules afresh. The second request is made
only when the first passes title and location for a Target Title with Focuses; each request
answered is recorded as a call of its own. When the pacing puts the second request off, the
first one's answers are kept, so that the run, queued again, goes on from the second rather
than asking and paying for the first again: kept by the worker process, which a run put off
is almost always taken up by again; in another, the first request is asked again.
"""

import hashlib
import json
import logging
from collections import OrderedDict
from dataclasses import asdict, replace
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from job_scout import queue
from job_scout.job_postings.models import JobPosting
from job_scout.llm.decisions import Answers, DecisionRequest
from job_scout.llm.interface import AnsweredCall, Failure, Llm, Outcome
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
    # Once screened in, a posting goes on to its extraction and Evaluation
    follow_ups: tuple[str, ...] = (queue.PIPELINE_WORK_TASK,)

    async def posting(self, session: AsyncSession, run: ScreeningRun) -> JobPosting | None:
        return await session.get_one(JobPosting, run.job_posting_id)

    async def still_wanted(self, session: AsyncSession, run: ScreeningRun) -> bool:
        return True  # what it screens is read as it starts

    async def gather(self, session: AsyncSession, run: ScreeningRun) -> Inputs | Refusal:
        return await screening.gather(session, run)

    async def call(self, llm: Llm, inputs: Inputs) -> Outcome[ScreeningScores]:
        """Ask the first request, then the second if the first calls for it. Whatever goes
        wrong once the first was answered, it is still reported, so its tokens are
        recorded: an unexpected error is a failure to retry, not a raise."""
        first_request = questions.first_request(inputs.rules, inputs.posting)
        kept = ANSWERED_FIRST.take(inputs.model, first_request)
        first_at = datetime.now(UTC)
        first = kept or await llm.decide(first_request)
        if isinstance(first.result, Failure):
            return _worded(first, first.result)
        try:
            answered = questions.first_answers(inputs.rules, first.result)
            focuses = answered.focuses_to_ask(inputs.posting, questions.thresholds(inputs.model))
            if not focuses:
                return _worded(first, answered.scores())
        except Exception as error:
            return _worded(first, _unexpected(error))
        # Recorded with the attempt that asked it, and only with that one
        earlier = (AnsweredCall(first_at, first.usage),) if first.usage else ()
        second_at = datetime.now(UTC)
        try:
            second = await llm.decide(questions.focus_request(inputs.posting, focuses))
        except Exception as error:
            return replace(_worded(first, _unexpected(error)), usage=None, earlier_calls=earlier)
        if isinstance(second.result, Failure) and second.result.put_off_for is not None:
            ANSWERED_FIRST.keep(inputs.model, first_request, first)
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
            called_at=second_at,
        )

    async def record(
        self, session: AsyncSession, run: ScreeningRun, inputs: Inputs, result: ScreeningScores
    ) -> Refusal | None:
        await screening.record(session, run, result)
        return None


class AnsweredFirst:
    """The answered first requests of runs whose second request was put off, until each run
    goes on: the oldest forgotten past `KEPT_AT_MOST`. Kept by what was asked, with which
    model, so that one is only ever used for the very same request."""

    KEPT_AT_MOST = 1_000

    def __init__(self) -> None:
        self._kept: OrderedDict[str, Outcome[Answers]] = OrderedDict()

    def keep(self, model: str, request: DecisionRequest, outcome: Outcome[Answers]) -> None:
        # Its tokens are recorded with the attempt that asked it
        self._kept[_asked(model, request)] = replace(outcome, usage=None, earlier_calls=())
        while len(self._kept) > self.KEPT_AT_MOST:
            self._kept.popitem(last=False)

    def take(self, model: str, request: DecisionRequest) -> Outcome[Answers] | None:
        return self._kept.pop(_asked(model, request), None)

    def forget(self) -> None:
        self._kept.clear()


def _asked(model: str, request: DecisionRequest) -> str:
    asked = json.dumps({"model": model, "request": asdict(request)}, sort_keys=True)
    return hashlib.sha256(asked.encode()).hexdigest()


# The worker process's: every Screening run it takes up shares them
ANSWERED_FIRST = AnsweredFirst()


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
