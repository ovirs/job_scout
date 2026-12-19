from pydantic import BaseModel, Field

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
