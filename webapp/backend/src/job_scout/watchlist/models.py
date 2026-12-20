import uuid
from datetime import datetime
from typing import Literal

from sqlalchemy import ForeignKey, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from job_scout.db import Base

Origin = Literal["manual", "discovery"]
# Active entries are pulled; one Discovery rejected, or that kept failing, is not
Status = Literal["active", "rejected_by_discovery", "broken"]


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
    verified: Mapped[bool] = mapped_column(default=False)  # once a pull has succeeded
    status: Mapped[Status] = mapped_column(String, default="active")
    deleted_at: Mapped[datetime | None]
