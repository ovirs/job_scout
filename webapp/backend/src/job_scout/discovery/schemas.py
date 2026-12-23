from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, Field

from job_scout.ats_registry.domain import AtsSearched
from job_scout.discovery.domain import SearchYield
from job_scout.discovery.runs import LastRun
from job_scout.frequencies import Frequency
from job_scout.searches.models import RunStatus, Search


class SearchRead(BaseModel):
    id: int
    location_word: str
    frequency: Frequency  # its Target Title's
    # Its latest run on each host and Search Provider, taken together
    last_run_at: datetime | None  # null until it first runs
    last_run_status: RunStatus | None  # failed if any of them did
    last_run_error: str | None  # why each that failed did, and on which host
    # Watchlist entries it added, whatever became of them since: in all, and in the last
    # 7 days
    companies_added: int
    companies_added_last_7_days: int
    leads_found: int  # Leads it found first

    @classmethod
    def of(cls, search: Search, last_run: LastRun, found: SearchYield) -> "SearchRead":
        return cls(
            id=search.id,
            location_word=search.location_word,
            frequency=search.frequency,
            last_run_at=last_run.at,
            last_run_status=last_run.status,
            last_run_error=last_run.error,
            companies_added=found.companies_added,
            companies_added_last_7_days=found.companies_added_recently,
            leads_found=found.leads_found,
        )


class SearchGroupRead(BaseModel):
    """A Target Title's Searches: one per Acceptable Location search word."""

    target_title: str
    searches: list[SearchRead]

    @classmethod
    def grouped(
        cls,
        searches: list[Search],
        last_runs: dict[int, LastRun],
        yields: dict[int, SearchYield],
    ) -> list["SearchGroupRead"]:
        """The Searches grouped by Target Title, in the order each title first comes."""
        groups: dict[str, list[Search]] = {}
        for search in searches:
            groups.setdefault(search.target_title, []).append(search)
        return [
            cls(
                target_title=title,
                searches=[
                    SearchRead.of(search, last_runs[search.id], yields[search.id])
                    for search in members
                ],
            )
            for title, members in groups.items()
        ]


class AtsFrequencyRead(BaseModel):
    """A known ATS, and how often Discovery searches it."""

    name: str
    label: str  # as the user reads it
    # Whether a Pipeline pulls its boards: what Discovery finds on one that is not are Leads
    supported: bool
    frequency: Frequency

    @classmethod
    def of(cls, each: AtsSearched) -> "AtsFrequencyRead":
        return cls(
            name=each.ats.name,
            label=each.ats.label,
            supported=each.supported,
            frequency=each.frequency,
        )


class DiscoveryOptionsBody(BaseModel):
    # The most companies a day's Discovery run adds to the Watchlist; null for no limit
    limit_companies_per_run: Annotated[int, Field(ge=1, examples=[50])] | None
