"""The Search Providers the owner uses: their key for each one, and how often Discovery
searches through each.

A key is checked before it is saved, with one search request (see `key_check`), which counts
toward the Search Provider's Monthly Cap once it answered, whether it took the key or not. The
ETL is
handed the Search Providers in use, those that have a key and are not off, and Discovery runs
on those and only those: removing a key, or turning its Search Provider off, stops Discovery
on it, and with none left it searches nothing. Serper is searched through daily and Brave
weekly unless the owner says.

Each Search Provider has a Monthly Cap in requests, 2,000 on Serper and 900 on Brave unless
the owner changes it or turns it off; Discovery keeps within it (see `discovery.caps`).

Changes to one key apply one at a time, in the order they came, each save's check included:
a check that ends late never brings back a key removed or replaced since it began.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

import httpx2
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from job_scout.frequencies import Frequency
from job_scout.search_providers import key_check, options
from job_scout.search_providers.models import (
    DEFAULT_FREQUENCIES,
    DEFAULT_MONTHLY_CAPS,
    SEARCH_PROVIDERS,
    SearchKeyCheck,
    SearchProvider,
    SearchProviderCap,
    SearchProviderFrequency,
    SearchProviderKey,
)


class KeyNotAccepted(Exception):
    """The key was not saved, since a search with it did not work; the message says why."""


class NoSuchKey(Exception):
    """The owner has no key for the Search Provider."""


async def keys(
    session: AsyncSession, *, owner_id: uuid.UUID
) -> dict[SearchProvider, SearchProviderKey]:
    """The owner's keys, by Search Provider, in the order Discovery uses them."""
    found = await session.scalars(
        select(SearchProviderKey).where(SearchProviderKey.owner_id == owner_id)
    )
    by_provider = {key.search_provider: key for key in found}
    return {name: by_provider[name] for name in SEARCH_PROVIDERS if name in by_provider}


async def frequencies(
    session: AsyncSession, *, owner_id: uuid.UUID
) -> dict[SearchProvider, Frequency]:
    """How often Discovery searches through each Search Provider, in the order it uses them:
    as the owner set it, else its default."""
    rows = await session.execute(
        select(SearchProviderFrequency.search_provider, SearchProviderFrequency.frequency).where(
            SearchProviderFrequency.owner_id == owner_id
        )
    )
    chosen = {name: frequency for name, frequency in rows}
    return {name: chosen.get(name, DEFAULT_FREQUENCIES[name]) for name in SEARCH_PROVIDERS}


async def in_use(
    session: AsyncSession, *, owner_id: uuid.UUID
) -> dict[SearchProvider, tuple[SearchProviderKey, Frequency]]:
    """The Search Providers Discovery searches through, in the order it uses them: those
    that have a key and are not off, with their key and frequency."""
    found = await keys(session, owner_id=owner_id)
    every = await frequencies(session, owner_id=owner_id)
    return {name: (key, every[name]) for name, key in found.items() if every[name] != "off"}


async def save_frequency(
    session: AsyncSession,
    *,
    owner_id: uuid.UUID,
    search_provider: SearchProvider,
    frequency: Frequency,
) -> None:
    """Set how often Discovery searches through the Search Provider, from its next run, key
    or no key, unchecked; the caller commits. Discovery checks it first against Serper's
    freshness filter (see `discovery.freshness`)."""
    await session.execute(
        insert(SearchProviderFrequency)
        .values(owner_id=owner_id, search_provider=search_provider, frequency=frequency)
        .on_conflict_do_update(
            index_elements=[
                SearchProviderFrequency.owner_id,
                SearchProviderFrequency.search_provider,
            ],
            set_={"frequency": frequency},
        )
    )


async def monthly_caps(
    session: AsyncSession, *, owner_id: uuid.UUID
) -> dict[SearchProvider, int | None]:
    """The most requests Discovery makes through each Search Provider in a calendar month, in
    the order it uses them: as the owner set it, else its default; None when turned off."""
    rows = await session.execute(
        select(SearchProviderCap.search_provider, SearchProviderCap.monthly_cap).where(
            SearchProviderCap.owner_id == owner_id
        )
    )
    chosen = {name: cap for name, cap in rows}
    return {name: chosen.get(name, DEFAULT_MONTHLY_CAPS[name]) for name in SEARCH_PROVIDERS}


async def save_monthly_cap(
    session: AsyncSession,
    *,
    owner_id: uuid.UUID,
    search_provider: SearchProvider,
    monthly_cap: int | None,
) -> None:
    """Set the Search Provider's Monthly Cap in requests, None to turn it off, from Discovery's
    next ask for what is due; the caller commits."""
    await session.execute(
        insert(SearchProviderCap)
        .values(owner_id=owner_id, search_provider=search_provider, monthly_cap=monthly_cap)
        .on_conflict_do_update(
            index_elements=[SearchProviderCap.owner_id, SearchProviderCap.search_provider],
            set_={"monthly_cap": monthly_cap},
        )
    )


@dataclass(frozen=True)
class Setup:
    """How the owner has a Search Provider set up: their key for it, how often Discovery
    searches through it, how it runs there, and its Monthly Cap."""

    key: SearchProviderKey | None
    frequency: Frequency
    options: options.Options
    monthly_cap: int | None  # in requests; None when off


async def setups(session: AsyncSession, *, owner_id: uuid.UUID) -> dict[SearchProvider, Setup]:
    """How the owner has each Search Provider set up, in the order Discovery uses them."""
    found = await keys(session, owner_id=owner_id)
    every = await frequencies(session, owner_id=owner_id)
    chosen = await options.options(session, owner_id=owner_id)
    caps = await monthly_caps(session, owner_id=owner_id)
    return {
        name: Setup(found.get(name), every[name], chosen, caps[name]) for name in SEARCH_PROVIDERS
    }


async def save_key(
    session: AsyncSession,
    *,
    owner_id: uuid.UUID,
    search_provider: SearchProvider,
    api_key: str,
    transport: httpx2.AsyncBaseTransport | None = None,
) -> SearchProviderKey:
    """Save the owner's key for the Search Provider, replacing any earlier one, committed,
    once a search with it works. Raises `KeyNotAccepted`, saving nothing but the check's
    request, when it does not. The check's request is recorded as use whenever the Search
    Provider answered it. The search goes over `transport` when given (in tests)."""
    await _lock(session, owner_id, search_provider)
    checked = await key_check.check(search_provider, api_key, transport=transport)
    if checked.answered:
        session.add(
            SearchKeyCheck(
                owner_id=owner_id, search_provider=search_provider, checked_at=datetime.now(UTC)
            )
        )
    if checked.problem is not None:
        await session.commit()  # the request it made, which counts all the same
        raise KeyNotAccepted(checked.problem)
    values = {"api_key": api_key, "saved_at": datetime.now(UTC)}
    saved = await session.scalars(
        insert(SearchProviderKey)
        .values(owner_id=owner_id, search_provider=search_provider, **values)
        .on_conflict_do_update(
            index_elements=[SearchProviderKey.owner_id, SearchProviderKey.search_provider],
            set_=values,
        )
        .returning(SearchProviderKey)
    )
    key = saved.one()
    await session.commit()
    return key


async def remove_key(
    session: AsyncSession, *, owner_id: uuid.UUID, search_provider: SearchProvider
) -> None:
    """Delete the owner's key for the Search Provider, committed, once any save of it under
    way has ended. Raises `NoSuchKey`."""
    await _lock(session, owner_id, search_provider)
    removed = await session.scalar(
        delete(SearchProviderKey)
        .where(
            SearchProviderKey.owner_id == owner_id,
            SearchProviderKey.search_provider == search_provider,
        )
        .returning(SearchProviderKey.id)
    )
    if removed is None:
        raise NoSuchKey
    await session.commit()


async def _lock(
    session: AsyncSession, owner_id: uuid.UUID, search_provider: SearchProvider
) -> None:
    """Change the owner's key for the Search Provider one request at a time, until the
    transaction ends."""
    key = func.hashtextextended(f"search_provider_key:{owner_id}:{search_provider}", 0)
    await session.execute(select(func.pg_advisory_xact_lock(key)))
