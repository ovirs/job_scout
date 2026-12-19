from datetime import datetime

from pydantic import BaseModel

from job_scout.searches.models import RunStatus, Search


class SearchRead(BaseModel):
    id: int
    location_word: str
    last_run_at: datetime | None  # null until it first runs
    last_run_status: RunStatus | None
    last_run_error: str | None  # why the last run failed, when it did

    @classmethod
    def of(cls, search: Search) -> "SearchRead":
        return cls(
            id=search.id,
            location_word=search.location_word,
            last_run_at=search.last_run_at,
            last_run_status=search.last_run_status,
            last_run_error=search.last_run_error,
        )


class SearchGroupRead(BaseModel):
    """A Target Title's Searches: one per Acceptable Location search word."""

    target_title: str
    searches: list[SearchRead]

    @classmethod
    def grouped(cls, searches: list[Search]) -> list["SearchGroupRead"]:
        """The Searches grouped by Target Title, in the order each title first comes."""
        groups: dict[str, list[Search]] = {}
        for search in searches:
            groups.setdefault(search.target_title, []).append(search)
        return [
            cls(target_title=title, searches=[SearchRead.of(search) for search in members])
            for title, members in groups.items()
        ]
