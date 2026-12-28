"""The logo of each company on the Watchlist, as its board page shows it: when the ETL is to
look for it, which images are kept, and how the browser is told of one.

A check that found no logo is recorded too, so that it is not made again every day. What comes
from the board page comes from outside: only an image that can be read, of a type recognised by
its content, is kept, and never an SVG, which can carry scripts. Nothing here touches how the
company's pulls went.
"""

import asyncio
import hashlib
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from io import BytesIO

from PIL import Image
from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from job_scout.watchlist import domain as watchlist
from job_scout.watchlist import gate
from job_scout.watchlist.models import WatchlistEntry, WatchlistLogo

# How long after a check of a company's logo the next one is due
CHECKED_EVERY = timedelta(days=30)

# The largest image kept as a logo
MAX_BYTES = 512 * 1024

# The most pixels one may have: a small file can hold an image that takes gigabytes to read
MAX_PIXELS = 25_000_000

# The types kept, by Pillow's names
_TYPES = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp", "GIF": "image/gif"}


@dataclass(frozen=True)
class Logo:
    image: bytes
    content_type: str
    version: str


def content_type(image: bytes) -> str | None:
    """The type of an image that can be kept as a logo, told by reading the whole of it; None
    for anything else."""
    if len(image) > MAX_BYTES:
        return None
    try:
        with Image.open(BytesIO(image), formats=list(_TYPES)) as read:
            if read.format is None or read.width * read.height > MAX_PIXELS:
                return None
            read.load()
            return _TYPES[read.format]
    except Exception:  # Pillow raises errors of many kinds for an image that is broken
        return None


async def due(
    session: AsyncSession, *, owner_id: uuid.UUID, ats: str, now: datetime
) -> list[WatchlistEntry]:
    """The entries on `ats` whose logo is to be looked for: those pulled, never checked or not
    for `CHECKED_EVERY`; but none whose board Discovery's rejection gate is still to check."""
    found = await session.scalars(
        watchlist.pulled(owner_id, ats)
        .outerjoin(WatchlistLogo, WatchlistLogo.watchlist_entry_id == WatchlistEntry.id)
        .where(
            ~gate.still_to_check(),
            or_(
                WatchlistLogo.checked_at.is_(None),
                WatchlistLogo.checked_at <= now - CHECKED_EVERY,
            ),
        )
    )
    return list(found)


async def keep(
    session: AsyncSession, entry: WatchlistEntry, *, image: bytes, now: datetime
) -> bool:
    """Record that a check of the company's logo found this image, in place of what the last one
    did, and whether it can be kept: one that cannot changes nothing. The caller commits."""
    kind = await asyncio.to_thread(content_type, image)
    if kind is None:
        return False
    version = hashlib.sha256(image).hexdigest()[:16]
    await _record(session, entry, now, image=image, content_type=kind, version=version)
    return True


async def record_none(session: AsyncSession, entry: WatchlistEntry, *, now: datetime) -> None:
    """Record that a check found no logo that can be kept, in place of what the last one did.
    The caller commits."""
    await _record(session, entry, now, image=None, content_type=None, version=None)


async def _record(
    session: AsyncSession, entry: WatchlistEntry, now: datetime, **logo: bytes | str | None
) -> None:
    found = {"checked_at": now, **logo}
    await session.execute(
        insert(WatchlistLogo)
        .values(watchlist_entry_id=entry.id, **found)
        .on_conflict_do_update(index_elements=[WatchlistLogo.watchlist_entry_id], set_=found)
    )


async def versions(session: AsyncSession, entries: Iterable[WatchlistEntry]) -> dict[int, str]:
    """The version of each entry's logo, by entry id, without loading the image; an entry with
    no logo is left out."""
    ids = [entry.id for entry in entries]
    if not ids:
        return {}
    rows = await session.execute(
        select(WatchlistLogo.watchlist_entry_id, WatchlistLogo.version).where(
            WatchlistLogo.watchlist_entry_id.in_(ids)
        )
    )
    return {entry_id: version for entry_id, version in rows if version is not None}


async def url_of_board(
    session: AsyncSession, *, owner_id: uuid.UUID, ats: str, ats_board: str
) -> str | None:
    """Where the browser gets the logo of the company with this board, without loading the image;
    None when it has none, or is not on the owner's Watchlist."""
    entry = await watchlist.entry_of_board(session, owner_id=owner_id, ats=ats, ats_board=ats_board)
    if entry is None:
        return None
    version = (await versions(session, [entry])).get(entry.id)
    return None if version is None else url(entry.id, version)


async def of(session: AsyncSession, entry: WatchlistEntry) -> Logo | None:
    stored = await session.get(WatchlistLogo, entry.id)
    if stored is None or not (stored.image and stored.content_type and stored.version):
        return None
    return Logo(image=stored.image, content_type=stored.content_type, version=stored.version)


def url(entry_id: int, version: str) -> str:
    """Where the browser gets the logo: another URL once the image changed."""
    return f"/api/watchlist/{entry_id}/logo?v={version}"
