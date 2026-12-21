from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, Field, StringConstraints

from job_scout.ats_registry.registry import BY_NAME
from job_scout.searches.models import Search
from job_scout.watchlist.models import Origin, PullStatus, Status, WatchlistEntry


class WatchlistAdd(BaseModel):
    url: Annotated[str, Field(min_length=1, pattern=r"\S")]  # a board's URL or a posting's


class WatchlistRename(BaseModel):
    company_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class DiscoveringSearchRead(BaseModel):
    """The Search that found an entry Discovery added."""

    id: int
    target_title: str
    location_word: str


class WatchlistEntryRead(BaseModel):
    id: int
    ats: str
    ats_label: str  # the ATS as the user reads it
    ats_board: str
    company_name: str
    user_renamed: bool
    origin: Origin
    added_at: datetime
    # The Search that found it, and when; null unless Discovery added it
    discovered_by: DiscoveringSearchRead | None
    discovered_at: datetime | None
    verified: bool
    status: Status
    last_pull_at: datetime | None  # null before the first pull
    last_pull_status: PullStatus | None
    last_pull_error: str | None  # why it failed, or what the ATS said when it put it off

    @classmethod
    def of(cls, entry: WatchlistEntry, found_by: dict[int, Search]) -> "WatchlistEntryRead":
        """The entry; `found_by` holds the Search that found it, by id, if one did."""
        search = (
            None
            if entry.discovered_by_search_id is None
            else found_by.get(entry.discovered_by_search_id)
        )
        return cls(
            id=entry.id,
            ats=entry.ats,
            ats_label=BY_NAME[entry.ats].label if entry.ats in BY_NAME else entry.ats,
            ats_board=entry.ats_board,
            company_name=entry.company_name,
            user_renamed=entry.user_renamed,
            origin=entry.origin,
            added_at=entry.added_at,
            discovered_by=None
            if search is None
            else DiscoveringSearchRead(
                id=search.id, target_title=search.target_title, location_word=search.location_word
            ),
            discovered_at=entry.discovered_at,
            verified=entry.verified,
            status=entry.status,
            last_pull_at=entry.last_pull_at,
            last_pull_status=entry.last_pull_status,
            last_pull_error=entry.last_pull_error,
        )
