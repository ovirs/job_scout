from datetime import date, datetime
from typing import Annotated

from pydantic import BaseModel, Field

from job_scout.ats_registry.domain import AtsSearched
from job_scout.discovery.caps import Usage
from job_scout.discovery.domain import SearchYield
from job_scout.discovery.due import Draft
from job_scout.discovery.estimate import Estimate
from job_scout.discovery.runs import LastRun
from job_scout.frequencies import Frequency
from job_scout.search_providers.key_check import SEARCH_PROVIDER_NAMES
from job_scout.search_providers.models import (
    MAX_PAGES,
    Freshness,
    FullSweepFrequency,
    SearchProvider,
)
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


class SearchRequestsRead(BaseModel):
    """What a Search Provider used of its Monthly Cap this calendar month (UTC), and whether
    the cap has stopped Discovery on it."""

    search_provider: SearchProvider
    name: str
    month: date  # its first day
    monthly_cap: int | None  # in requests; null when off
    requests: int  # those its Search Runs reported, retries and failures included, and its
    # key checks made
    held: int  # by Search Runs handed out to the ETL and not reported yet
    left: int | None  # for Search Runs to take this month; null with no cap
    # Whether the cap stops Discovery on it, while it is in use: less is left than one run's
    # pages. Its runs wait, until the next month or a higher cap
    stopped: bool
    run_pages: int  # what one run takes of what is left: the most pages it reads
    # When the next month begins, and with it a whole cap; None when even a whole cap is less
    # than a run's pages, so that only a higher cap, or fewer pages a run, resume it
    resumes_on: date | None

    @classmethod
    def of(cls, usage: Usage) -> "SearchRequestsRead":
        return cls(
            search_provider=usage.search_provider,
            name=SEARCH_PROVIDER_NAMES[usage.search_provider],
            month=usage.month,
            monthly_cap=usage.monthly_cap,
            requests=usage.requests,
            held=usage.held,
            left=usage.left,
            stopped=usage.stopped,
            run_pages=usage.run_pages,
            resumes_on=usage.resumes_on,
        )


class EstimateDraft(BaseModel):
    """Settings on screen, not saved yet, each laid over the saved one it names; those left
    out are as saved."""

    frequencies: dict[SearchProvider, Frequency] = Field(default_factory=dict)  # by Search
    # Provider
    pages: dict[SearchProvider, Annotated[int, Field(ge=1, le=MAX_PAGES)]] = Field(
        default_factory=dict
    )
    freshness: Freshness | None = None  # of Serper's Fresh Runs
    full_sweep: FullSweepFrequency | None = None  # how often Serper runs a Full Sweep
    ats_frequencies: dict[str, Frequency] = Field(default_factory=dict)  # by ATS name

    def draft(self) -> Draft:
        return Draft(
            provider_frequencies=self.frequencies,
            ats_frequencies=self.ats_frequencies,
            pages=self.pages,
            freshness=self.freshness,
            full_sweep=self.full_sweep,
        )


class SearchRequestsEstimateRead(BaseModel):
    """What a month of Discovery would make through a Search Provider."""

    search_provider: SearchProvider
    in_use: bool  # whether Discovery would search through it: it has a key, and is not off
    runs: int
    requests: int

    @classmethod
    def of(cls, estimate: Estimate) -> "SearchRequestsEstimateRead":
        return cls(
            search_provider=estimate.search_provider,
            in_use=estimate.in_use,
            runs=estimate.runs,
            requests=estimate.requests,
        )
