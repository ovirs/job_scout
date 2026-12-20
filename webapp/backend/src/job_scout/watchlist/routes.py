from fastapi import APIRouter, HTTPException

from job_scout.routing import Owner, Session
from job_scout.watchlist import domain as watchlist
from job_scout.watchlist.models import WatchlistEntry
from job_scout.watchlist.schemas import WatchlistAdd, WatchlistEntryRead, WatchlistRename

router = APIRouter(prefix="/api")


@router.get("/watchlist")
async def list_watchlist(session: Session, owner: Owner) -> list[WatchlistEntryRead]:
    """The watched companies, removed ones left out, by name."""
    entries = await watchlist.entries(session, owner_id=owner)
    found_by = await watchlist.found_by(session, entries)
    return [WatchlistEntryRead.of(entry, found_by) for entry in entries]


@router.post("/watchlist", status_code=201)
async def add_to_watchlist(
    body: WatchlistAdd, session: Session, owner: Owner
) -> WatchlistEntryRead:
    """Watch the board a pasted URL names (the board's own, or one of its postings'). A
    removed, rejected or broken entry comes back. Refused, saying why, unless the URL is on
    a supported ATS: 409 when already watched, 422 otherwise."""
    try:
        entry = await watchlist.add_manually(session, owner_id=owner, url=body.url)
    except watchlist.AlreadyWatched as refused:
        raise HTTPException(status_code=409, detail=str(refused)) from refused
    except watchlist.Refused as refused:
        raise HTTPException(status_code=422, detail=str(refused)) from refused
    await session.commit()
    return WatchlistEntryRead.of(entry, await watchlist.found_by(session, [entry]))


@router.patch("/watchlist/{entry_id}")
async def rename_watchlist_entry(
    entry_id: int, body: WatchlistRename, session: Session, owner: Owner
) -> WatchlistEntryRead:
    """Rename the company, for the entry and every Job Posting from its board."""
    entry = await _entry_or_404(session, owner, entry_id)
    await watchlist.rename(session, entry, body.company_name)
    await session.commit()
    return WatchlistEntryRead.of(entry, await watchlist.found_by(session, [entry]))


@router.delete("/watchlist/{entry_id}", status_code=204)
async def remove_from_watchlist(entry_id: int, session: Session, owner: Owner) -> None:
    """Stop watching the company. Its stored postings stay; pasting it again brings it back."""
    entry = await _entry_or_404(session, owner, entry_id)
    watchlist.remove(entry)
    await session.commit()


async def _entry_or_404(session: Session, owner: Owner, entry_id: int) -> WatchlistEntry:
    entry = await watchlist.entry(session, owner_id=owner, entry_id=entry_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="No such Watchlist entry")
    return entry
