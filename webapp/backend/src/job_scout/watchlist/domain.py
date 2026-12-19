"""The Watchlist: the companies whose boards the Pipelines pull.

Only a board on a supported ATS can be added. The user adds one by pasting a URL of the
board or of one of its postings; a manual paste is never checked by Discovery's rejection
gate. Removing an entry keeps it, and its postings, and pasting it again brings it back.
"""

import uuid
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from job_scout.ats_registry import domain as ats_registry
from job_scout.ats_registry.registry import BY_NAME, KNOWN_ATS
from job_scout.job_postings import domain as job_postings
from job_scout.watchlist.models import WatchlistEntry


class Refused(Exception):
    """A URL that cannot be added, with why, as the user reads it."""


class AlreadyWatched(Refused):
    def __init__(self, entry: WatchlistEntry) -> None:
        super().__init__(f"{entry.company_name} is already on the Watchlist.")


async def add_manually(session: AsyncSession, *, owner_id: uuid.UUID, url: str) -> WatchlistEntry:
    """Add the board the URL names, unverified until its first pull, named from its slug; or
    bring back the one already there if it was removed, rejected by Discovery or broken. The
    caller commits. Refused, with why, when the board is not on a supported ATS or is
    already watched."""
    board = await _supported_board(session, url)
    entry = await session.scalar(
        select(WatchlistEntry).where(
            WatchlistEntry.owner_id == owner_id,
            WatchlistEntry.ats == board.ats.name,
            WatchlistEntry.ats_board == board.ats_board,
        )
    )
    if entry is None:
        entry = WatchlistEntry(
            owner_id=owner_id,
            ats=board.ats.name,
            ats_board=board.ats_board,
            company_name=ats_registry.company_name(board.company_slug),
            user_renamed=False,
            origin="manual",
            verified=False,
            status="active",
        )
        session.add(entry)
        await session.flush()
        return entry
    if entry.deleted_at is None and entry.status == "active":
        raise AlreadyWatched(entry)
    if entry.status == "broken":
        entry.verified = False  # another try, from scratch
    entry.status = "active"
    entry.deleted_at = None
    return entry


async def _supported_board(session: AsyncSession, url: str) -> ats_registry.Board:
    board = ats_registry.parse(url)
    if isinstance(board, ats_registry.RegionalBoard):
        raise Refused("EU Greenhouse / EU Lever boards are not supported yet.")
    if board is None:
        known = ", ".join(ats.label for ats in KNOWN_ATS)
        raise Refused(
            f"This is not a board or posting URL on a known ATS ({known}). Paste the URL of "
            "the company's careers board, or of one of its postings."
        )
    supported = await ats_registry.supported(session)
    if supported is None:
        raise Refused(
            "Pipelines have not reported their adapters yet, so no ATS can be watched yet. "
            "Try again once the ETL has run."
        )
    if board.ats.name not in supported:
        labels = ", ".join(sorted(BY_NAME[name].label for name in supported)) or "none"
        raise Refused(
            f"{board.ats.label} boards are not supported yet: no Pipeline pulls them. "
            f"Supported: {labels}."
        )
    return board


async def entries(session: AsyncSession, *, owner_id: uuid.UUID) -> list[WatchlistEntry]:
    """The owner's entries, removed ones left out, by company name."""
    found = await session.scalars(
        select(WatchlistEntry)
        .where(WatchlistEntry.owner_id == owner_id, WatchlistEntry.deleted_at.is_(None))
        .order_by(func.lower(WatchlistEntry.company_name), WatchlistEntry.id)
    )
    return list(found)


async def entry(
    session: AsyncSession, *, owner_id: uuid.UUID, entry_id: int
) -> WatchlistEntry | None:
    """An entry, unless it was removed."""
    return await session.scalar(
        select(WatchlistEntry).where(
            WatchlistEntry.id == entry_id,
            WatchlistEntry.owner_id == owner_id,
            WatchlistEntry.deleted_at.is_(None),
        )
    )


async def to_pull(
    session: AsyncSession, *, owner_id: uuid.UUID, ats: str | None = None
) -> list[WatchlistEntry]:
    """The entries the Pipelines pull: active ones, neither removed, rejected nor broken;
    only those on `ats` when given."""
    query = select(WatchlistEntry).where(
        WatchlistEntry.owner_id == owner_id,
        WatchlistEntry.deleted_at.is_(None),
        WatchlistEntry.status == "active",
    )
    if ats is not None:
        query = query.where(WatchlistEntry.ats == ats)
    found = await session.scalars(query.order_by(WatchlistEntry.id))
    return list(found)


async def rename(session: AsyncSession, entry: WatchlistEntry, company_name: str) -> None:
    """Give the entry, and every Job Posting from its board, the user's name for the
    company; later pulls keep it. The caller commits."""
    entry.company_name = company_name
    entry.user_renamed = True
    await job_postings.rename_board_company(
        session,
        owner_id=entry.owner_id,
        ats=entry.ats,
        ats_board=entry.ats_board,
        company=company_name,
    )


def remove(entry: WatchlistEntry) -> None:
    """Stop watching the board, keeping the entry and the postings already stored."""
    entry.deleted_at = datetime.now(UTC)
