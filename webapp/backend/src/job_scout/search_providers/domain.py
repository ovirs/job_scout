"""The Search Providers the owner uses: their key for each one.

A key is checked before it is saved, with one search request (see `key_check`). The ETL is
handed the Search Providers that have a key, and Discovery runs on those and only those:
removing a key stops Discovery on that Search Provider, and with none left it searches
nothing.
"""

import uuid
from datetime import UTC, datetime

import httpx2
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from job_scout.search_providers import key_check
from job_scout.search_providers.models import (
    SEARCH_PROVIDERS,
    SearchProvider,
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


async def save_key(
    session: AsyncSession,
    *,
    owner_id: uuid.UUID,
    search_provider: SearchProvider,
    api_key: str,
    transport: httpx2.AsyncBaseTransport | None = None,
) -> SearchProviderKey:
    """Save the owner's key for the Search Provider, replacing any earlier one, committed,
    once a search with it works. Raises `KeyNotAccepted`, saving nothing, when it does not.
    The search goes over `transport` when given (in tests)."""
    problem = await key_check.problem(search_provider, api_key, transport=transport)
    if problem is not None:
        raise KeyNotAccepted(problem)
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
    """Delete the owner's key for the Search Provider, committed. Raises `NoSuchKey`."""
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
