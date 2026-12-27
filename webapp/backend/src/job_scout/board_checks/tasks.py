"""The background task that checks one board on Google's Gemini Decisions API: an LLM run (see
`llm_runs`) of one Decisions request (see `questions`)."""

from sqlalchemy.ext.asyncio import AsyncSession

from job_scout.board_checks import domain as board_checks
from job_scout.board_checks import questions
from job_scout.board_checks.models import BoardCheckRun
from job_scout.job_postings.models import JobPosting
from job_scout.llm.decisions import Answers, DecisionRequest
from job_scout.llm.interface import Llm, Outcome
from job_scout.llm_runs.domain import Refusal
from job_scout.llm_usage.models import CallStep


class BoardCheckTask:
    """Asks both questions about the board, and decides on it by their scores."""

    run_type = BoardCheckRun
    step: CallStep = "board_check"
    follow_ups: tuple[str, ...] = ()

    async def posting(self, session: AsyncSession, run: BoardCheckRun) -> JobPosting | None:
        return None

    async def still_wanted(self, session: AsyncSession, run: BoardCheckRun) -> bool:
        return await board_checks.still_wanted(session, run)

    async def gather(self, session: AsyncSession, run: BoardCheckRun) -> DecisionRequest | Refusal:
        if run.summary is None:
            return Refusal("missing_input", "The board's summary was let go of")
        return questions.request(run.summary)

    async def call(self, llm: Llm, inputs: DecisionRequest) -> Outcome[Answers]:
        outcome = await llm.decide(inputs)
        return Outcome(
            result=outcome.result,
            provider=outcome.provider,
            model=outcome.model,
            prompt_version=questions.WORDING_VERSION,
            usage=outcome.usage,
            free_tier=outcome.free_tier,
        )

    async def record(
        self, session: AsyncSession, run: BoardCheckRun, inputs: DecisionRequest, result: Answers
    ) -> Refusal | None:
        await board_checks.record(session, run, result)
        return None


BOARD_CHECK = BoardCheckTask()
