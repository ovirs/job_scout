"""How Discovery runs on each Search Provider: the most pages a run reads and, on Serper, the
freshness filter of its Fresh Runs and how often a Full Sweep runs, as the owner set them in
Settings or else by default (6 pages on Serper and 2 on Brave, the past week, every 4 weeks).

Saving a filter is checked against the frequencies in use by Discovery, which reads them all
(see `discovery.freshness`).
"""

import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from job_scout.search_providers.models import (
    DEFAULT_FRESHNESS,
    DEFAULT_FULL_SWEEP,
    DEFAULT_PAGES,
    SEARCH_PROVIDERS,
    Freshness,
    FullSweepFrequency,
    SearchProvider,
    SearchProviderOptions,
)


@dataclass(frozen=True)
class Options:
    """How Discovery runs on the Search Providers."""

    pages: dict[SearchProvider, int]  # the most a run reads, by Search Provider
    freshness: Freshness  # of Serper's Fresh Runs
    full_sweep: FullSweepFrequency  # how often Serper runs a Full Sweep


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
    """Set the freshness filter of Serper's Fresh Runs, from the next run, unchecked; the
    caller commits. Discovery checks it first (see `discovery.freshness`)."""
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
