import uuid
from datetime import datetime
from typing import Literal

from sqlalchemy import ForeignKey, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from job_scout.db import Base

# Open until the user acts on it, it expires, or its ATS becomes supported
Status = Literal["open", "saved", "dismissed", "expired", "superseded"]


class Lead(Base):
    """A posting Discovery found on a known ATS that no Pipeline pulls: its company, link
    and, when the search provider gave one, title. The app never fetches its page.

    One per posting: two URLs naming the same `(ats, company_slug, posting_id)` are the
    same Lead, which keeps the first Search that found it."""

    __tablename__ = "leads"
    __table_args__ = (UniqueConstraint("owner_id", "ats", "company_slug", "posting_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[uuid.UUID] = mapped_column(index=True)
    ats: Mapped[str]
    # As the ATS tells companies apart: lowercased where its boards are case-insensitive
    company_slug: Mapped[str]
    company_name: Mapped[str]  # tidied from the slug
    posting_id: Mapped[str]  # the posting's id on its board
    url: Mapped[str]  # as the search result gave it, when first found
    title: Mapped[str | None]  # the search result's title; none from Brave
    search_id: Mapped[int] = mapped_column(ForeignKey("searches.id"), index=True)
    status: Mapped[Status] = mapped_column(String, default="open")
    first_seen_at: Mapped[datetime] = mapped_column(server_default=func.now())
