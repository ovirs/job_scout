"""The rule that keeps Serper's freshness filter from missing days: a filter shorter than a
frequency in use is refused, since the days between two Fresh Runs would be missed.

The frequencies in use are those that set how often Discovery runs on Serper, while it is not
off: its own, each Target Title's of the current Screening Rules that is not off (whether or
not a location has given it search words yet) and each ATS's that is not off. Every save
that changes one of them, or the filter, is checked the same way, whichever side it changes:
it is refused, with the reason, when it brings in a frequency in use longer than the filter,
or makes one that already was longer. Turning something off, or searching more often, is
never refused.

A conflict can also come without a save: an ATS that a new adapter report makes supported
starts every 3 days. It does not block saving anything else, and what is due hands out a Full
Sweep in place of a Fresh Run that would miss days (see `due`). A new version of the
Screening Rules brings in nothing to check: a title it adds is searched for daily, which no
filter is shorter than.

Every checked save runs inside `kept_fresh`, which takes one lock per owner before it reads
anything and holds it until the transaction ends: saves are checked one at a time, each
against what the ones before it committed, so two saves valid alone cannot together commit a
conflict. A Target Title's save takes the Screening Rules' lock after it, and no save takes
the two the other way round.
"""

import uuid
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from job_scout.ats_registry import domain as ats_registry
from job_scout.frequencies import DAYS, Frequency
from job_scout.screening_rules import domain as screening_rules
from job_scout.screening_rules.models import ScreeningRulesVersion
from job_scout.search_providers import domain as search_providers
from job_scout.search_providers import options
from job_scout.search_providers.models import FRESHNESS_DAYS, Freshness, SearchProvider


class FreshnessConflict(Exception):
    """The save would make Serper's freshness filter shorter than a frequency in use, and was
    refused; the message says which, and what to do."""


async def save_freshness(
    session: AsyncSession, *, owner_id: uuid.UUID, freshness: Freshness
) -> None:
    """Set the freshness filter of Serper's Fresh Runs, from the next run; the caller commits.
    Raises `FreshnessConflict`, and the caller rolls back."""
    async with kept_fresh(session, owner_id=owner_id):
        await options.save_freshness(session, owner_id=owner_id, freshness=freshness)


async def save_provider_frequency(
    session: AsyncSession,
    *,
    owner_id: uuid.UUID,
    search_provider: SearchProvider,
    frequency: Frequency,
) -> None:
    """Set how often Discovery searches through the Search Provider, from its next run; the
    caller commits. Raises `FreshnessConflict`, and the caller rolls back."""
    async with kept_fresh(session, owner_id=owner_id):
        await search_providers.save_frequency(
            session, owner_id=owner_id, search_provider=search_provider, frequency=frequency
        )


async def save_ats_frequency(
    session: AsyncSession, *, owner_id: uuid.UUID, ats: str, frequency: Frequency
) -> ats_registry.AtsSearched:
    """Set how often Discovery searches the ATS, from its next run; the caller commits.
    Raises `ats_registry.UnknownAts`, changing nothing, and `FreshnessConflict`, and the
    caller rolls back."""
    async with kept_fresh(session, owner_id=owner_id):
        return await ats_registry.save_frequency(
            session, owner_id=owner_id, ats=ats, frequency=frequency
        )


async def save_title_frequency(
    session: AsyncSession, *, owner_id: uuid.UUID, target_title_id: int, frequency: Frequency
) -> None:
    """Set how often Discovery searches for a Target Title of the current Screening Rules,
    from its next run; the caller commits. Raises `screening_rules.NoSuchTitle`, changing
    nothing, and `FreshnessConflict`, and the caller rolls back."""
    async with kept_fresh(session, owner_id=owner_id):
        await screening_rules.set_frequency(
            session, owner_id=owner_id, target_title_id=target_title_id, frequency=frequency
        )


@dataclass(frozen=True)
class _InUse:
    """A frequency in use on Serper: what it is set on, and how the user reads that."""

    key: str  # what it is set on, the same however it is worded
    label: str
    frequency: Frequency


@asynccontextmanager
async def kept_fresh(session: AsyncSession, *, owner_id: uuid.UUID) -> AsyncIterator[None]:
    """Make a change to the freshness filter or a frequency, checked once it is made: raises
    `FreshnessConflict` when it brought in a frequency in use longer than the filter, or made
    one longer that already was, and the caller rolls back. Holds the owner's lock until the
    transaction ends; it must be the first thing the transaction reads under."""
    lock = func.hashtextextended(f"search-freshness:{owner_id}", 0)
    await session.execute(select(func.pg_advisory_xact_lock(lock)))
    before = {each.key: DAYS[each.frequency] for each in await _conflicts(session, owner_id)}
    yield
    await session.flush()
    brought = [
        each
        for each in await _conflicts(session, owner_id)
        if DAYS[each.frequency] > before.get(each.key, 0)
    ]
    if brought:
        freshness = (await options.options(session, owner_id=owner_id)).freshness
        raise FreshnessConflict(_reason(freshness, brought))


async def _conflicts(session: AsyncSession, owner_id: uuid.UUID) -> list[_InUse]:
    """The frequencies in use on Serper longer than its freshness filter."""
    looks_back = FRESHNESS_DAYS[(await options.options(session, owner_id=owner_id)).freshness]
    if looks_back is None:
        return []
    return [each for each in await _in_use(session, owner_id) if DAYS[each.frequency] > looks_back]


async def _in_use(session: AsyncSession, owner_id: uuid.UUID) -> list[_InUse]:
    """The frequencies in use on Serper: none while it is off; else its own, each Target
    Title's of the current Screening Rules and each ATS's that is not off. Serper counts with
    or without a key, so that saving one never brings a conflict."""
    serper = (await search_providers.frequencies(session, owner_id=owner_id))["serper"]
    if serper == "off":
        return []
    version = await screening_rules.current_version(session, owner_id=owner_id)
    atss = await ats_registry.searched(session, owner_id=owner_id)
    return [
        _InUse("serper", "through Serper", serper),
        *([] if version is None else await _titles(session, version)),
        *(_InUse(f"ats:{each.ats.name}", each.ats.label, each.frequency) for each in atss),
    ]


async def _titles(session: AsyncSession, version: ScreeningRulesVersion) -> list[_InUse]:
    every = await screening_rules.frequencies(session, version)
    return [
        _InUse(f"title:{title.target_title_id}", f'for "{title.title}"', frequency)
        for title in version.target_titles
        if (frequency := every[title.target_title_id]) != "off"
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
    searched = ", ".join(f"{each.label} {_EVERY[each.frequency]}" for each in brought)
    return (
        f"Fresh Runs on Serper look back only {_LOOKS_BACK[freshness]}, but Discovery would "
        f"search {searched}: the days in between would be missed. Choose a longer freshness "
        "filter, or search more often."
    )
