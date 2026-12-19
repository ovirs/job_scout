from pydantic import BaseModel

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
