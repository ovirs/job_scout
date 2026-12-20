from typing import Annotated

from pydantic import BaseModel, Field

from job_scout.discovery import domain as discovery
from job_scout.fields import NonBlank
from job_scout.searches.models import Search
from job_scout.watchlist.models import WatchlistEntry


class AdapterReport(BaseModel):
    adapters: list[str]  # the ATSs whose Pipelines the ETL runs, by registry name


class SupportedAts(BaseModel):
    supported: list[str]  # the supported ATSs, by name, in order


class EtlWatchlistEntry(BaseModel):
    ats: str
    ats_board: str
    verified: bool
    company_name: str

    @classmethod
    def of(cls, entry: WatchlistEntry) -> "EtlWatchlistEntry":
        return cls(
            ats=entry.ats,
            ats_board=entry.ats_board,
            verified=entry.verified,
            company_name=entry.company_name,
        )


class EtlSearch(BaseModel):
    id: int
    target_title: str
    location_word: str

    @classmethod
    def of(cls, search: Search) -> "EtlSearch":
        return cls(
            id=search.id, target_title=search.target_title, location_word=search.location_word
        )


class EtlSearches(BaseModel):
    """What Discovery runs: each active Search on each search host."""

    searches: list[EtlSearch]
    search_hosts: list[str]  # every known ATS's, from the registry


class SearchFailure(BaseModel):
    search_id: int
    error: NonBlank = Field(examples=["Serper answered 429 Too Many Requests"])


class SearchResult(BaseModel):
    url: NonBlank
    # The provider's title for it: Serper gives one; Brave none, and one sent is ignored
    title: str | None = None


class SearchResults(BaseModel):
    """One Search run's raw results, from one search provider, in its ranking order: every
    query of the Search, one per search host."""

    search_id: int
    provider: NonBlank = Field(examples=["serper"])
    results: Annotated[list[SearchResult], Field(max_length=10_000)]

    def to_file(self) -> list[discovery.Result]:
        return [discovery.Result(url=result.url, title=result.title) for result in self.results]


class SearchResultsFiled(BaseModel):
    """What the results came to."""

    companies_added: int  # new Watchlist entries
    companies_over_limit: int  # supported boards the day's limit left for a later run
    leads: int  # postings on unsupported ATSs, recorded as Leads, new or not
    dropped: int  # on no known ATS, or a bare board on an unsupported one

    @classmethod
    def of(cls, filed: discovery.Filed) -> "SearchResultsFiled":
        return cls(
            companies_added=filed.companies_added,
            companies_over_limit=filed.companies_over_limit,
            leads=filed.leads,
            dropped=filed.dropped,
        )
