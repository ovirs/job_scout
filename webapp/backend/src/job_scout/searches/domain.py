"""Searches: each Target Title searched for, paired with each Acceptable Location's search
word, which Discovery runs on every ATS it searches.

The Screening Rules make them: every new version of the rules, and every change to how often
a Target Title is searched for, hands its pairings to `sync`, which adds a Search for each new
one and soft-deletes those it no longer makes. A title that is off makes none. Pairings are
matched ignoring case, as search engines do, so one differing only in case is the same
Search, spelt the new way. A Search keeps its title's frequency, the most frequent of them
when titles differing only in case make it.

Its Search Runs are recorded by Discovery, which files what they find.
"""

import uuid
from collections.abc import Iterable
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from job_scout.frequencies import DAYS, Frequency
from job_scout.searches.models import Search


class NoSuchSearch(Exception):
    """No Search by that id is the owner's."""


def _key(target_title: str, location_word: str) -> tuple[str, str]:
    return target_title.casefold(), location_word.casefold()


async def sync(
    session: AsyncSession,
    *,
    owner_id: uuid.UUID,
    pairings: Iterable[tuple[str, str, Frequency]],
) -> None:
    """Make the owner's active Searches exactly the `(target_title, location_word,
    frequency)` pairings given that are not off, in their order, less repeats; the caller
    commits. A removed Search whose pairing is given again comes back. The caller holds the
    owner's Screening Rules lock, so syncs run one at a time."""
    existing = {
        _key(search.target_title, search.location_word): search
        for search in await session.scalars(select(Search).where(Search.owner_id == owner_id))
    }
    wanted: dict[tuple[str, str], tuple[str, str]] = {}
    frequencies: dict[tuple[str, str], Frequency] = {}
    for target_title, location_word, frequency in pairings:
        if frequency == "off":
            continue
        key = _key(target_title, location_word)
        wanted.setdefault(key, (target_title, location_word))
        if key not in frequencies or DAYS[frequency] < DAYS[frequencies[key]]:
            frequencies[key] = frequency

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
                    frequency=frequencies[key],
                )
            )
            continue
        kept.target_title = target_title  # spelt the new way
        kept.location_word = location_word
        kept.position = position
        kept.frequency = frequencies[key]
        kept.deleted_at = None


async def active(session: AsyncSession, *, owner_id: uuid.UUID) -> list[Search]:
    """The owner's Searches the Screening Rules make now, in their order."""
    found = await session.scalars(
        select(Search)
        .where(Search.owner_id == owner_id, Search.deleted_at.is_(None))
        .order_by(Search.position, Search.id)
    )
    return list(found)


async def title_frequencies(session: AsyncSession, *, owner_id: uuid.UUID) -> dict[str, Frequency]:
    """How often each Target Title of the owner's active Searches is searched for, by title,
    as stored now, with any change of this transaction's."""
    found = await session.execute(
        select(Search.target_title, Search.frequency)
        .where(Search.owner_id == owner_id, Search.deleted_at.is_(None))
        .order_by(Search.position, Search.id)
    )
    return {title: frequency for title, frequency in found}


async def require(session: AsyncSession, *, owner_id: uuid.UUID, search_id: int) -> None:
    """Raise `NoSuchSearch` unless the Search is the owner's, removed or not."""
    found = await session.scalar(
        select(Search.id).where(Search.id == search_id, Search.owner_id == owner_id)
    )
    if found is None:
        raise NoSuchSearch
