"""What is due: the Search Runs Discovery is to run now, which the webapp decides from the runs
it recorded (ADR 0001).

Each combination of an active Search, a search host of an ATS Discovery searches and a Search
Provider in use runs at its own frequency: the least frequent of its Target Title's, its
ATS's and its Search Provider's, off always winning (see `frequencies`). It is due when its
last successful run is at least that many UTC days old, or when it never succeeded, so a new
Target Title or location is searched on the next daily run whatever its frequency. A run that
failed is not handed out again the same UTC day: the next day's run tries again.

The ETL asks what is due, runs it and reports each run, and asks again until nothing is.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, time

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from job_scout import frequencies
from job_scout.ats_registry import domain as ats_registry
from job_scout.discovery.models import SearchRun
from job_scout.search_providers import domain as search_providers
from job_scout.search_providers.models import SearchProvider, SearchProviderKey
from job_scout.searches import domain as searches
from job_scout.searches.models import Search


@dataclass(frozen=True)
class DueRun:
    """A Search Run to run now: one Search, on one search host, through one Search Provider."""

    search: Search
    host: str
    search_provider: SearchProvider


@dataclass(frozen=True)
class Due:
    """What Discovery is to run now, and the keys of the Search Providers in use."""

    keys: list[SearchProviderKey]  # in the order Discovery uses them
    runs: list[DueRun]


# A combination, as its runs are recorded
type _Combination = tuple[int, str, SearchProvider]


@dataclass(frozen=True)
class _History:
    last_success: date | None  # the UTC day of its latest run that did not fail
    failed_today: bool


async def due(session: AsyncSession, *, owner_id: uuid.UUID, now: datetime | None = None) -> Due:
    """The Search Runs that are due, in order: by Search, in the Screening Rules' order; then
    by Search Provider, Serper first; then by host, in the registry's order."""
    today = (now or datetime.now(UTC)).astimezone(UTC).date()
    in_use = await search_providers.in_use(session, owner_id=owner_id)
    searched = await ats_registry.searched(session, owner_id=owner_id)
    active = await searches.active(session, owner_id=owner_id)
    history = await _histories(session, owner_id, today)
    runs = [
        DueRun(search=search, host=host, search_provider=provider)
        for search in active
        for provider, (_, provider_frequency) in in_use.items()
        for each in searched
        for host in each.ats.search_hosts
        if _is_due(
            history.get((search.id, host, provider)),
            frequencies.every([search.frequency, each.frequency, provider_frequency]),
            today,
        )
    ]
    return Due(keys=[key for key, _ in in_use.values()], runs=runs)


def _is_due(history: _History | None, every: int | None, today: date) -> bool:
    if every is None:  # off somewhere
        return False
    if history is None:  # never ran
        return True
    if history.failed_today:
        return False
    return history.last_success is None or (today - history.last_success).days >= every


async def _histories(
    session: AsyncSession, owner_id: uuid.UUID, today: date
) -> dict[_Combination, _History]:
    """How each combination the owner ran went: its latest success, and whether it failed
    today."""
    start_of_today = datetime.combine(today, time.min, UTC)
    rows = await session.execute(
        select(
            SearchRun.search_id,
            SearchRun.host,
            SearchRun.search_provider,
            func.max(SearchRun.ran_at).filter(SearchRun.status == "ok"),
            func.bool_or(and_(SearchRun.status == "failed", SearchRun.ran_at >= start_of_today)),
        )
        .where(SearchRun.owner_id == owner_id)
        .group_by(SearchRun.search_id, SearchRun.host, SearchRun.search_provider)
    )
    return {
        (search_id, host, provider): _History(
            last_success=None if succeeded is None else succeeded.astimezone(UTC).date(),
            failed_today=bool(failed_today),
        )
        for search_id, host, provider, succeeded, failed_today in rows
    }
