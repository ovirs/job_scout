"""Searches: each searchable Target Title paired with each Acceptable Location's search
word, which Discovery runs on every ATS it searches.

The Screening Rules make them: every new version of the rules hands its pairings to `sync`,
which adds a Search for each new one and soft-deletes those it no longer makes. Pairings are
matched ignoring case, as search engines do, so one differing only in case is the same
Search, spelt the new way.

The ETL reports how each run went: a failure, or its results, which Discovery files into
the Watchlist and Leads; either is recorded here as the Search's last run.
"""

import uuid
from collections.abc import Iterable
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from job_scout.searches.models import RunStatus, Search


class NoSuchSearch(Exception):
    """No Search by that id is the owner's."""


def _key(target_title: str, location_word: str) -> tuple[str, str]:
    return target_title.casefold(), location_word.casefold()


async def sync(
    session: AsyncSession, *, owner_id: uuid.UUID, pairings: Iterable[tuple[str, str]]
) -> None:
    """Make the owner's active Searches exactly the `(target_title, location_word)` pairings
    given, in their order, less repeats; the caller commits. A removed Search whose pairing
    is given again comes back. The caller holds the owner's Screening Rules lock, so syncs
    run one at a time."""
    existing = {
        _key(search.target_title, search.location_word): search
        for search in await session.scalars(select(Search).where(Search.owner_id == owner_id))
    }
    wanted: dict[tuple[str, str], tuple[str, str]] = {}
    for target_title, location_word in pairings:
        wanted.setdefault(_key(target_title, location_word), (target_title, location_word))

    now = datetime.now(UTC)
    for key, dropped in existing.items():
        if key not in wanted and dropped.deleted_at is None:
            dropped.deleted_at = now
    for position, (key, (target_title, location_word)) in enumerate(wanted.items()):
        kept = existing.get(key)
        if kept is None:
            session.add(
                Search(
                    owner_id=owner_id,
                    target_title=target_title,
                    location_word=location_word,
                    position=position,
                )
            )
            continue
        kept.target_title = target_title  # spelt the new way
        kept.location_word = location_word
        kept.position = position
        kept.deleted_at = None


async def active(session: AsyncSession, *, owner_id: uuid.UUID) -> list[Search]:
    """The owner's Searches the Screening Rules make now, in their order."""
    found = await session.scalars(
        select(Search)
        .where(Search.owner_id == owner_id, Search.deleted_at.is_(None))
        .order_by(Search.position, Search.id)
    )
    return list(found)


async def record_failure(
    session: AsyncSession, *, owner_id: uuid.UUID, search_id: int, error: str
) -> Search:
    """Record that the Search's last run failed, and why; the caller commits. Recorded for a
    removed Search too, since a run may end after the rules dropped it. Raises
    `NoSuchSearch`."""
    return await _record_run(session, owner_id, search_id, "failed", error)


async def record_success(session: AsyncSession, *, owner_id: uuid.UUID, search_id: int) -> Search:
    """Record that the Search's last run went fine; the caller commits. Recorded for a
    removed Search too. Raises `NoSuchSearch`."""
    return await _record_run(session, owner_id, search_id, "ok", None)


async def _record_run(
    session: AsyncSession,
    owner_id: uuid.UUID,
    search_id: int,
    status: RunStatus,
    error: str | None,
) -> Search:
    search = await session.scalar(
        select(Search).where(Search.id == search_id, Search.owner_id == owner_id)
    )
    if search is None:
        raise NoSuchSearch
    search.last_run_at = datetime.now(UTC)
    search.last_run_status = status
    search.last_run_error = error
    return search
