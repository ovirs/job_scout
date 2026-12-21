from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, Field

from job_scout.ats_registry.registry import KnownAts
from job_scout.discovery.domain import SearchYield
from job_scout.searches.models import RunStatus, Search


class SearchRead(BaseModel):
    id: int
    location_word: str
    last_run_at: datetime | None  # null until it first runs
    last_run_status: RunStatus | None
    last_run_error: str | None  # why the last run failed, when it did
    # Watchlist entries it added, whatever became of them since: in all, and in the last
    # 7 days
    companies_added: int
    companies_added_last_7_days: int
    leads_found: int  # Leads it found first

    @classmethod
    def of(cls, search: Search, found: SearchYield) -> "SearchRead":
        return cls(
            id=search.id,
            location_word=search.location_word,
            last_run_at=search.last_run_at,
            last_run_status=search.last_run_status,
            last_run_error=search.last_run_error,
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
        cls, searches: list[Search], yields: dict[int, SearchYield]
    ) -> list["SearchGroupRead"]:
        """The Searches grouped by Target Title, in the order each title first comes."""
        groups: dict[str, list[Search]] = {}
        for search in searches:
            groups.setdefault(search.target_title, []).append(search)
        return [
            cls(
                target_title=title,
                searches=[SearchRead.of(search, yields[search.id]) for search in members],
            )
            for title, members in groups.items()
        ]


class SearchedAtsRead(BaseModel):
    """An ATS Discovery searches."""

    name: str
    label: str  # as the user reads it

    @classmethod
    def of(cls, ats: KnownAts) -> "SearchedAtsRead":
        return cls(name=ats.name, label=ats.label)


class DiscoveryOptionsBody(BaseModel):
    # The most companies a day's Discovery run adds to the Watchlist; null for no limit
    limit_companies_per_run: Annotated[int, Field(ge=1, examples=[50])] | None
