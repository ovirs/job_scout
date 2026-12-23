"""The background task that screens one Pipeline posting on Google's Gemini Decisions API:
an LLM run (see `llm_runs`), with one or two Decisions requests (see `questions`).

Each attempt reads the posting and the Screening Rules afresh. The second request is made
only when the first passes title and location for a Target Title with Focuses, and nothing
it depends on changed meanwhile; each request answered is recorded as a call of its own. A
posting whose title and location scores are still good, and which only thresholds loosened
since made pass, is asked the second request alone. When the pacing puts the second request
off, the first one's answers are kept, so that the run, queued again, goes on from the second rather
than asking and paying for the first again: kept by the worker process, which a run put off
is almost always taken up by again; in another, the first request is asked again.
"""

import hashlib
import json
import logging
from collections import OrderedDict
from collections.abc import Sequence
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
from job_scout.screening.questions import Focus, ScreeningScores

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

    async def gather(self, session: AsyncSession, run: ScreeningRun) -> Inputs | Refusal:
        return await screening.gather(session, run)

    async def call(self, llm: Llm, inputs: Inputs) -> Outcome[ScreeningScores]:
        """Ask the first request, unless its scores are still good, then the second if they
        call for it. Whatever goes wrong once the first was answered, it is still reported,
        so its tokens are recorded: an unexpected error is a failure to retry, not a raise."""
        if inputs.scored is not None:
            focuses = inputs.rules.focuses_of(inputs.scored.matched_target_title())
            return await _ask_focuses(llm, inputs, inputs.scored, focuses)
        first_request = questions.first_request(inputs.rules, inputs.posting)
        kept = ANSWERED_FIRST.take(inputs, first_request)
        first_at = datetime.now(UTC)
        first = kept or await llm.decide(first_request)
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
            if verdict != "needs_focus_check" or not await inputs.focuses_still_wanted(scores):
                return _worded(first, scores)
            focuses = inputs.rules.focuses_of(scores.matched_target_title())
        except Exception as error:
            return _worded(first, _unexpected(error))
        # Recorded with the attempt that asked it, and only with that one
        earlier = (AnsweredCall(first_at, first.usage),) if first.usage else ()
        try:
            second = await _ask_focuses(llm, inputs, scores, focuses)
        except Exception as error:
            return replace(_worded(first, _unexpected(error)), usage=None, earlier_calls=earlier)
        if isinstance(second.result, Failure) and second.result.put_off_for is not None:
            ANSWERED_FIRST.keep(inputs, first_request, first)
        return replace(second, earlier_calls=earlier)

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


class AnsweredFirst:
    """The answered first requests of runs whose second request was put off, until each run
    goes on: the oldest forgotten past `KEPT_AT_MOST`. Kept by the run and what
    it asked, with which model and for which version of its posting's Screening, so that one is
    only ever used for the very same request, and for none once that Screening was withdrawn."""

    KEPT_AT_MOST = 1_000

    def __init__(self) -> None:
        self._kept: OrderedDict[str, Outcome[Answers]] = OrderedDict()

    def keep(self, inputs: Inputs, request: DecisionRequest, outcome: Outcome[Answers]) -> None:
        # Its tokens are recorded with the attempt that asked it
        self._kept[_asked(inputs, request)] = replace(outcome, usage=None, earlier_calls=())
        while len(self._kept) > self.KEPT_AT_MOST:
            self._kept.popitem(last=False)

    def take(self, inputs: Inputs, request: DecisionRequest) -> Outcome[Answers] | None:
        return self._kept.pop(_asked(inputs, request), None)

    def forget(self) -> None:
        self._kept.clear()


def _asked(inputs: Inputs, request: DecisionRequest) -> str:
    asked = json.dumps(
        [inputs.run_id, inputs.version, inputs.model, asdict(request)], sort_keys=True
    )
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
