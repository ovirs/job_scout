"""How Discovery runs on each Search Provider: the most pages a run reads and, on Serper, the
freshness filter of its Fresh Runs and how often a Full Sweep runs, as the owner set them in
Settings or else by default (6 pages on Serper and 2 on Brave, the past week, every 4 weeks).

A freshness filter shorter than a frequency in use would miss days, so a save that would bring
one in is refused, with the reason, whichever side it changes: the filter, or a Target
Title's, an ATS's or Serper's frequency. The frequencies in use are those of Serper while it is
not off: its own, each active Search's (its Target Title's) and each ATS's that is not off. A
conflict already there, which no save brought (an ATS that a new adapter report made
supported, say), does not block saving anything else; what is due hands out a Full Sweep in
place of a Fresh Run that would miss days (see `discovery.due`).

Every save that may bring a conflict changes things inside `kept_fresh`, which holds one lock
per owner until the transaction ends: saves are checked one at a time, each against what the
ones before it committed, so two saves valid alone cannot together commit a conflict.
"""

import uuid
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from job_scout.ats_registry import domain as ats_registry
from job_scout.frequencies import DAYS, Frequency
from job_scout.search_providers.models import (
    DEFAULT_FREQUENCIES,
    DEFAULT_FRESHNESS,
    DEFAULT_FULL_SWEEP,
    DEFAULT_PAGES,
    FRESHNESS_DAYS,
    SEARCH_PROVIDERS,
    Freshness,
    FullSweepFrequency,
    SearchProvider,
    SearchProviderFrequency,
    SearchProviderOptions,
)
from job_scout.searches import domain as searches


@dataclass(frozen=True)
class Options:
    """How Discovery runs on the Search Providers."""

    pages: dict[SearchProvider, int]  # the most a run reads, by Search Provider
    freshness: Freshness  # of Serper's Fresh Runs
    full_sweep: FullSweepFrequency  # how often Serper runs a Full Sweep


class FreshnessConflict(Exception):
    """The save would make a freshness filter shorter than a frequency in use, and was refused;
    the message says which, and what to do."""


async def options(session: AsyncSession, *, owner_id: uuid.UUID) -> Options:
    """How Discovery runs on each Search Provider: as the owner set it, else by default."""
    rows = await session.execute(
        select(
            SearchProviderOptions.search_provider,
            SearchProviderOptions.pages,
            SearchProviderOptions.freshness,
            SearchProviderOptions.full_sweep,
        ).where(SearchProviderOptions.owner_id == owner_id)
    )
    chosen = {provider: (pages, freshness, sweep) for provider, pages, freshness, sweep in rows}
    _, freshness, full_sweep = chosen.get("serper", (None, None, None))
    return Options(
        pages={
            provider: chosen.get(provider, (None, None, None))[0] or DEFAULT_PAGES[provider]
            for provider in SEARCH_PROVIDERS
        },
        freshness=freshness or DEFAULT_FRESHNESS,
        full_sweep=full_sweep or DEFAULT_FULL_SWEEP,
    )


async def save_pages(
    session: AsyncSession, *, owner_id: uuid.UUID, search_provider: SearchProvider, pages: int
) -> None:
    """Set the most pages a run reads on the Search Provider, from its next run; the caller
    commits."""
    await _save(session, owner_id, search_provider, pages=pages)


async def save_freshness(
    session: AsyncSession, *, owner_id: uuid.UUID, freshness: Freshness
) -> None:
    """Set the freshness filter of Serper's Fresh Runs, from the next run; the caller commits.
    Raises `FreshnessConflict` when it is shorter than a frequency in use, changing nothing
    once the caller rolls back."""
    async with kept_fresh(session, owner_id=owner_id):
        await _save(session, owner_id, "serper", freshness=freshness)


async def save_full_sweep(
    session: AsyncSession, *, owner_id: uuid.UUID, full_sweep: FullSweepFrequency
) -> None:
    """Set how often Serper runs a Full Sweep of each combination, from the next run; the
    caller commits."""
    await _save(session, owner_id, "serper", full_sweep=full_sweep)


async def _save(
    session: AsyncSession,
    owner_id: uuid.UUID,
    search_provider: SearchProvider,
    **values: int | str,
) -> None:
    await session.execute(
        insert(SearchProviderOptions)
        .values(owner_id=owner_id, search_provider=search_provider, **values)
        .on_conflict_do_update(
            index_elements=[SearchProviderOptions.owner_id, SearchProviderOptions.search_provider],
            set_=values,
        )
    )


# The rule that keeps a freshness filter from missing days


@dataclass(frozen=True)
class _InUse:
    """A frequency in use on Serper, and what it is set on, as the user reads it."""

    what: str
    frequency: Frequency


@asynccontextmanager
async def kept_fresh(session: AsyncSession, *, owner_id: uuid.UUID) -> AsyncIterator[None]:
    """Make a change to a freshness filter or a frequency, checked once it is made: raises
    `FreshnessConflict` when it brought in a frequency in use longer than the filter, and the
    caller rolls back. Holds the owner's lock until the transaction ends, so that concurrent
    saves are checked one at a time; call it before reading what the change depends on."""
    key = func.hashtextextended(f"search-freshness:{owner_id}", 0)
    await session.execute(select(func.pg_advisory_xact_lock(key)))
    before = set(await _conflicts(session, owner_id))
    yield
    await session.flush()
    freshness = (await options(session, owner_id=owner_id)).freshness
    brought = [each for each in await _conflicts(session, owner_id) if each not in before]
    if brought:
        raise FreshnessConflict(_reason(freshness, brought))


async def _conflicts(session: AsyncSession, owner_id: uuid.UUID) -> list[_InUse]:
    """The frequencies in use on Serper longer than its freshness filter."""
    looks_back = FRESHNESS_DAYS[(await options(session, owner_id=owner_id)).freshness]
    if looks_back is None:
        return []
    return [each for each in await _in_use(session, owner_id) if DAYS[each.frequency] > looks_back]


async def _in_use(session: AsyncSession, owner_id: uuid.UUID) -> list[_InUse]:
    """The frequencies in use on Serper: none while it is off; else its own, each active
    Search's Target Title's and each ATS's that is not off. Serper counts with or without a
    key, so that saving one never brings a conflict."""
    serper = await session.scalar(
        select(SearchProviderFrequency.frequency).where(
            SearchProviderFrequency.owner_id == owner_id,
            SearchProviderFrequency.search_provider == "serper",
        )
    )
    serper = serper or DEFAULT_FREQUENCIES["serper"]
    if serper == "off":
        return []
    titles = await searches.title_frequencies(session, owner_id=owner_id)
    atss = await ats_registry.searched(session, owner_id=owner_id)
    return [
        _InUse("through Serper", serper),
        *(_InUse(f'for "{title}"', frequency) for title, frequency in titles.items()),
        *(_InUse(each.ats.label, each.frequency) for each in atss),
    ]


_EVERY: dict[Frequency, str] = {
    "weekly": "weekly",
    "every_3_days": "every 3 days",
    "daily": "daily",
}

_LOOKS_BACK: dict[Freshness, str] = {
    "past_day": "the past day",
    "past_week": "the past week",
    "past_month": "the past month",
    "none": "any time",
}


def _reason(freshness: Freshness, brought: Sequence[_InUse]) -> str:
    searched = ", ".join(f"{each.what} {_EVERY[each.frequency]}" for each in brought)
    return (
        f"Fresh Runs on Serper look back only {_LOOKS_BACK[freshness]}, but Discovery would "
        f"search {searched}: the days in between would be missed. Choose a longer freshness "
        "filter, or search more often."
    )
