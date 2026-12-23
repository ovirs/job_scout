import uuid
from datetime import datetime
from typing import Literal

from sqlalchemy import String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from job_scout.db import Base
from job_scout.frequencies import Frequency

# How a run of a Search ended: its results submitted, or a failure reported
RunStatus = Literal["ok", "failed"]


class Search(Base):
    """One Target Title paired with one Acceptable Location's search word, which Discovery
    runs on every ATS it searches. Made from the Screening Rules, never by the user.

    A pairing the rules no longer make only stamps `deleted_at`, so whatever points at the
    Search (a Watchlist entry it found, say) still resolves; when the rules make it again,
    the same Search comes back.
    """

    __tablename__ = "searches"
    __table_args__ = (UniqueConstraint("owner_id", "target_title", "location_word"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[uuid.UUID] = mapped_column(index=True)
    target_title: Mapped[str]
    location_word: Mapped[str]
    position: Mapped[int]  # its place in the order the Screening Rules make it, from 0
    # How often its Target Title is searched for; never off, since a title that is off makes
    # no Searches
    frequency: Mapped[Frequency] = mapped_column(String, default="daily", server_default="daily")
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    deleted_at: Mapped[datetime | None]
    # How it last ran before its Search Runs were recorded, None if it had not: no longer
    # written, and read only while no Search Run is recorded for it
    last_run_at: Mapped[datetime | None]
    last_run_status: Mapped[RunStatus | None] = mapped_column(String)
    last_run_error: Mapped[str | None]
