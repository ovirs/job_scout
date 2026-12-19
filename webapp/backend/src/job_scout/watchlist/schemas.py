from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, Field, StringConstraints

from job_scout.ats_registry.registry import BY_NAME
from job_scout.watchlist.models import Origin, Status, WatchlistEntry


class WatchlistAdd(BaseModel):
    url: Annotated[str, Field(min_length=1, pattern=r"\S")]  # a board's URL or a posting's


class WatchlistRename(BaseModel):
    company_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class WatchlistEntryRead(BaseModel):
    id: int
    ats: str
    ats_label: str  # the ATS as the user reads it
    ats_board: str
    company_name: str
    user_renamed: bool
    origin: Origin
    added_at: datetime
    verified: bool
    status: Status

    @classmethod
    def of(cls, entry: WatchlistEntry) -> "WatchlistEntryRead":
        return cls(
            id=entry.id,
            ats=entry.ats,
            ats_label=BY_NAME[entry.ats].label if entry.ats in BY_NAME else entry.ats,
            ats_board=entry.ats_board,
            company_name=entry.company_name,
            user_renamed=entry.user_renamed,
            origin=entry.origin,
            added_at=entry.added_at,
            verified=entry.verified,
            status=entry.status,
        )
