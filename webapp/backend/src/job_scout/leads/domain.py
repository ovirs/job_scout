"""Leads: postings Discovery found on a known ATS that no Pipeline pulls.

A Lead is recorded from a search result's URL alone: the app never fetches its page. Two
URLs naming the same posting are one Lead, which keeps the first Search that found it and
takes the first title a search provider gives (Serper gives one; Brave never does).
"""

import uuid
from collections.abc import Iterable

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from job_scout.ats_registry import domain as ats_registry
from job_scout.leads.models import Lead


async def record(
    session: AsyncSession,
    *,
    owner_id: uuid.UUID,
    board: ats_registry.Board,
    posting_id: str,
    url: str,
    title: str | None,
    search_id: int,
) -> None:
    """Record the posting as a Lead, open, or fill in the title of the Lead already
    recorded for it if it has none; nothing else about that Lead changes. The caller
    commits."""
    lead = {
        "owner_id": owner_id,
        "ats": board.ats.name,
        "company_slug": board.company_key,
        "company_name": ats_registry.company_name(board.company_slug),
        "posting_id": posting_id,
        "url": url,
        "title": title,
        "search_id": search_id,
        "status": "open",
    }
    statement = insert(Lead).values(**lead)
    await session.execute(
        statement.on_conflict_do_update(
            index_elements=[Lead.owner_id, Lead.ats, Lead.company_slug, Lead.posting_id],
            set_={"title": func.coalesce(Lead.title, statement.excluded.title)},
        )
    )


async def leads(session: AsyncSession, *, owner_id: uuid.UUID) -> list[Lead]:
    """The owner's Leads, newest first."""
    found = await session.scalars(
        select(Lead)
        .where(Lead.owner_id == owner_id)
        .order_by(Lead.first_seen_at.desc(), Lead.id.desc())
    )
    return list(found)


async def found_by(
    session: AsyncSession, *, owner_id: uuid.UUID, search_ids: Iterable[int]
) -> dict[int, int]:
    """How many Leads each of the Searches found first, by Search id; one that found none
    is left out."""
    rows = await session.execute(
        select(Lead.search_id, func.count())
        .where(Lead.owner_id == owner_id, Lead.search_id.in_(list(search_ids)))
        .group_by(Lead.search_id)
    )
    return {search_id: count for search_id, count in rows}
