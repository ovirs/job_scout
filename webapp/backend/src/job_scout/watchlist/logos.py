"""The logo of each company on the Watchlist, as its board page shows it: when the ETL is to
look for it, which images are kept, and how the browser is told of one.

A check that found no logo is recorded too, so that it is not made again every day. What comes
from the board page comes from outside: only an image recognised by its content is kept, never
an SVG, which can carry scripts. Nothing here touches how the company's pulls went.
"""

import hashlib
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta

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


@dataclass(frozen=True)
class Logo:
    image: bytes
    content_type: str
    version: str


def content_type(image: bytes) -> str | None:
    """The type of an image that can be kept as a logo, by its content; None for any other."""
    if image.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if image.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if image.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if image[:4] == b"RIFF" and image[8:12] == b"WEBP":
        return "image/webp"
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


async def record_check(
    session: AsyncSession, entry: WatchlistEntry, *, image: bytes | None, now: datetime
) -> bool:
    """Record what a check of the company's logo found, in place of what the last one did: an
    image, unless it cannot be kept, or none. Whether the company has a logo now. The caller
    commits."""
    kind = None if image is None or len(image) > MAX_BYTES else content_type(image)
    if image is None or kind is None:
        image = kind = version = None
    else:
        version = hashlib.sha256(image).hexdigest()[:16]
    found = {"checked_at": now, "image": image, "content_type": kind, "version": version}
    await session.execute(
        insert(WatchlistLogo)
        .values(watchlist_entry_id=entry.id, **found)
        .on_conflict_do_update(index_elements=[WatchlistLogo.watchlist_entry_id], set_=found)
    )
    return image is not None


async def versions(session: AsyncSession, entries: Iterable[WatchlistEntry]) -> dict[int, str]:
    """The version of each entry's logo, by entry id, without loading the image; an entry with
    no logo is left out."""
    rows = await session.execute(
        select(WatchlistLogo.watchlist_entry_id, WatchlistLogo.version).where(
            WatchlistLogo.watchlist_entry_id.in_([entry.id for entry in entries])
        )
    )
    return {entry_id: version for entry_id, version in rows if version is not None}


async def of(session: AsyncSession, entry: WatchlistEntry) -> Logo | None:
    stored = await session.get(WatchlistLogo, entry.id)
    if stored is None or not (stored.image and stored.content_type and stored.version):
        return None
    return Logo(image=stored.image, content_type=stored.content_type, version=stored.version)


def url(entry_id: int, version: str) -> str:
    """Where the browser gets the logo: another URL once the image changed."""
    return f"/api/watchlist/{entry_id}/logo?v={version}"
