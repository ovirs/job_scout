"""The background task that writes an Acceptable Location's search words: an LLM run (see
`llm_runs`)."""

from sqlalchemy.ext.asyncio import AsyncSession

from job_scout.job_postings.models import JobPosting
from job_scout.llm.interface import Llm, Outcome, Step
from job_scout.llm_runs.domain import Refusal
from job_scout.screening_rules import domain as screening_rules
from job_scout.screening_rules.models import LocationSearchWordsRun
from job_scout.screening_rules.search_words import LocationSearchWords, check


class SearchWordsWriting:
    """Writes the search words for a location, as it read when queued, and stores them in a
    new version of the Screening Rules."""

    run_type = LocationSearchWordsRun
    step: Step = "location_search_words"
    follow_ups: tuple[str, ...] = ()

    async def posting(
        self, session: AsyncSession, run: LocationSearchWordsRun
    ) -> JobPosting | None:
        return None

    async def still_wanted(self, session: AsyncSession, run: LocationSearchWordsRun) -> bool:
        return True

    async def gather(self, session: AsyncSession, run: LocationSearchWordsRun) -> str | Refusal:
        refusal = await screening_rules.search_words_wanted(session, run)
        return run.location if refusal is None else refusal

    async def call(self, llm: Llm, inputs: str) -> Outcome[LocationSearchWords]:
        return check(await llm.write_location_search_words(inputs))

    async def record(
        self,
        session: AsyncSession,
        run: LocationSearchWordsRun,
        inputs: str,
        result: LocationSearchWords,
    ) -> Refusal | None:
        return await screening_rules.store_search_words(session, run, result.search_words)


SEARCH_WORDS = SearchWordsWriting()
