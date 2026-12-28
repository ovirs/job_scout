import uuid
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import CheckConstraint, ForeignKey, String, UniqueConstraint, false, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from job_scout.db import Base

Origin = Literal["manual", "discovery"]
# Active entries are pulled; one Discovery rejected, or that kept failing, is not
Status = Literal["active", "rejected_by_discovery", "broken"]
# A pull that produced a snapshot; one that failed; one the ATS put off (HTTP 429); one that
# read the board of a company Discovery found, whose board check could not be made, so that
# nothing of it was stored
PullStatus = Literal["ok", "failed", "rate_limited", "unchecked"]


class WatchlistEntry(Base):
    """A company the Pipelines pull: one board on a supported ATS. The user added it by
    pasting a URL, or Discovery found it. Removing it only stamps `deleted_at`, so it is
    never re-added on its own."""

    __tablename__ = "watchlist_entries"
    __table_args__ = (UniqueConstraint("owner_id", "ats", "ats_board"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[uuid.UUID] = mapped_column(index=True)
    ats: Mapped[str]
    ats_board: Mapped[str]
    # The name every Job Posting from the board takes; a pull never overwrites one the
    # user gave
    company_name: Mapped[str]
    user_renamed: Mapped[bool] = mapped_column(default=False)
    origin: Mapped[Origin] = mapped_column(String)
    added_at: Mapped[datetime] = mapped_column(server_default=func.now())
    # The Search that found it, and when, if Discovery added it; a Search the Screening
    # Rules dropped is only soft-deleted, so it still resolves
    discovered_by_search_id: Mapped[int | None] = mapped_column(
        ForeignKey("searches.id"), index=True
    )
    discovered_at: Mapped[datetime | None]
    # The Search Run that found it first; none for one found before runs were recorded
    discovered_by_search_run_id: Mapped[int | None] = mapped_column(
        ForeignKey("search_runs.id"), index=True
    )
    # Whether Discovery found it during its ATS's First Run
    in_first_run: Mapped[bool] = mapped_column(default=False, server_default=false())
    verified: Mapped[bool] = mapped_column(default=False)  # once a pull has succeeded
    status: Mapped[Status] = mapped_column(String, default="active")
    # What Discovery's rejection gate decided on its board, and by what (a `gate.BoardDecision`):
    # once, and kept as it was whatever the user does or changes later. Null while undecided,
    # and on an entry the gate never checks
    board_decision: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # Whether the user asked for the company by themselves: pasted its URL, though Discovery had
    # found it, or added it anyway. The gate then never checks it
    gate_waived: Mapped[bool] = mapped_column(default=False, server_default=false())
    # How the last pull went; null before the first
    last_pull_at: Mapped[datetime | None]
    last_pull_status: Mapped[PullStatus | None] = mapped_column(String)
    last_pull_error: Mapped[str | None]
    # What the lifecycle rules in `pulls.py` count
    consecutive_failures: Mapped[int] = mapped_column(default=0, server_default="0")
    consecutive_empty_snapshots: Mapped[int] = mapped_column(default=0, server_default="0")
    # The last pull reported each way, so a retry is known; kept when the counts start again
    last_failed_pull_id: Mapped[str | None]
    last_rate_limited_pull_id: Mapped[str | None]
    last_snapshot_pull_id: Mapped[str | None]
    last_unchecked_pull_id: Mapped[str | None]
    # The last pull heard of, by its board or by a report that it got none: one before it that
    # still waits for its board's check no longer has a say
    last_pull_id: Mapped[str | None]
    deleted_at: Mapped[datetime | None]


class WatchlistLogo(Base):
    """What the last check of a company's logo found: the image, or that there is none. In a
    table of its own, so that reading the Watchlist never loads the images. An entry with no
    row was never checked."""

    __tablename__ = "watchlist_logos"
    __table_args__ = (
        CheckConstraint(
            "(image IS NULL) = (content_type IS NULL) AND (image IS NULL) = (version IS NULL)",
            name="logo_complete",
        ),
    )

    watchlist_entry_id: Mapped[int] = mapped_column(
        ForeignKey("watchlist_entries.id"), primary_key=True
    )
    checked_at: Mapped[datetime]
    # All three null when the company has no logo that can be kept
    image: Mapped[bytes | None]
    content_type: Mapped[str | None]  # by the image's content
    version: Mapped[str | None]  # a hash of the image's content
