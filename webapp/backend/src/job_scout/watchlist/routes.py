from typing import Any

from fastapi import APIRouter, HTTPException, Response

from job_scout.routing import Owner, Session
from job_scout.watchlist import domain as watchlist
from job_scout.watchlist import logos
from job_scout.watchlist.models import WatchlistEntry
from job_scout.watchlist.schemas import WatchlistAdd, WatchlistEntryRead, WatchlistRename

router = APIRouter(prefix="/api")


@router.post("/watchlist", status_code=201)
async def add_to_watchlist(
    body: WatchlistAdd, session: Session, owner: Owner
) -> WatchlistEntryRead:
    """Watch the board a pasted URL names (the board's own, or one of its postings'). A
    removed, rejected or broken entry comes back. Refused, saying why, unless the URL is on
    a supported ATS: 409 when already watched, 422 otherwise. One Discovery found and has not
    decided on yet is then watched at the user's word, with no check of its board."""
    try:
        entry = await watchlist.add_manually(session, owner_id=owner, url=body.url)
    except watchlist.AlreadyWatched as refused:
        raise HTTPException(status_code=409, detail=str(refused)) from refused
    except watchlist.Refused as refused:
        raise HTTPException(status_code=422, detail=str(refused)) from refused
    await session.commit()
    return await _read(session, entry)


@router.patch("/watchlist/{entry_id}")
async def rename_watchlist_entry(
    entry_id: int, body: WatchlistRename, session: Session, owner: Owner
) -> WatchlistEntryRead:
    """Rename the company, for the entry and every Job Posting from its board."""
    entry = await entry_or_404(session, owner, entry_id)
    await watchlist.rename(session, entry, body.company_name)
    await session.commit()
    return await _read(session, entry)


@router.post("/watchlist/{entry_id}/add-anyway")
async def add_rejected_company_anyway(
    entry_id: int, session: Session, owner: Owner
) -> WatchlistEntryRead:
    """Watch a company Discovery rejected all the same: its next pull brings its Job Postings
    in, and it is never checked again. 409 unless it is rejected."""
    try:
        entry = await watchlist.add_anyway(session, owner_id=owner, entry_id=entry_id)
    except watchlist.NotRejected:
        raise HTTPException(
            status_code=409, detail="Discovery has not rejected this company"
        ) from None
    if entry is None:
        raise HTTPException(status_code=404, detail="No such Watchlist entry")
    await session.commit()
    return await _read(session, entry)


@router.delete("/watchlist/{entry_id}", status_code=204)
async def remove_from_watchlist(entry_id: int, session: Session, owner: Owner) -> None:
    """Stop watching the company. Its stored postings stay; pasting it again brings it back."""
    entry = await entry_or_404(session, owner, entry_id)
    watchlist.remove(entry)
    await session.commit()


# The image types a logo may have, as the OpenAPI schema lists them
_IMAGE: dict[str, Any] = {"schema": {"type": "string", "format": "binary"}}
_LOGO_CONTENT = dict.fromkeys(("image/png", "image/jpeg", "image/webp", "image/gif"), _IMAGE)

# A logo's URL names its version, so what it gives never changes; any other URL of the logo gives
# whatever it is now
_THIS_VERSION = "private, max-age=31536000, immutable"
_AS_IT_IS_NOW = "no-cache"


@router.get(
    "/watchlist/{entry_id}/logo",
    response_class=Response,
    responses={200: {"content": _LOGO_CONTENT}},
)
async def get_watchlist_logo(
    entry_id: int, session: Session, owner: Owner, v: str | None = None
) -> Response:
    """The company's logo, an image. Asked for by its current version (`v`), as the entry's
    `logo_url` does, the browser may keep it for good; by any other, or none, it may not. 404
    when it has none."""
    logo = await logos.of(session, await entry_or_404(session, owner, entry_id))
    if logo is None:
        raise HTTPException(
            status_code=404,
            detail="This company has no logo",
            headers={"Cache-Control": _AS_IT_IS_NOW},
        )
    return Response(
        logo.image,
        media_type=logo.content_type,
        headers={
            "Cache-Control": _THIS_VERSION if v == logo.version else _AS_IT_IS_NOW,
            "X-Content-Type-Options": "nosniff",
        },
    )


async def _read(session: Session, entry: WatchlistEntry) -> WatchlistEntryRead:
    return WatchlistEntryRead.of(
        entry,
        await watchlist.found_by(session, [entry]),
        await logos.versions(session, [entry]),
    )


async def entry_or_404(session: Session, owner: Owner, entry_id: int) -> WatchlistEntry:
    entry = await watchlist.entry(session, owner_id=owner, entry_id=entry_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="No such Watchlist entry")
    return entry
