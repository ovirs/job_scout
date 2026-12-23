"""What is due: the Search Runs Discovery is to run now, which the webapp decides from the runs
it recorded (ADR 0001).

Each combination of an active Search, a search host of an ATS Discovery searches and a Search
Provider in use runs at its own frequency: the least frequent of its Target Title's, its
ATS's and its Search Provider's, off always winning (see `frequencies`). It is due when its
last successful run is at least that many UTC days old, or when it never succeeded, so a new
Target Title or location is searched on the next daily run whatever its frequency.

Its first run is a Full Sweep, with no freshness filter. On Serper, the later ones are Fresh
Runs with the owner's filter, and a Full Sweep is also due at its own frequency, counted from
the last Full Sweep that succeeded, so a Fresh Run never puts one off. When both are due, only
the Full Sweep runs. A Fresh Run whose filter would not reach back to the last success, as
after days without a run, is a Full Sweep instead, so that no day is missed; unless the owner
turned Full Sweeps off, when every later run is a Fresh Run. On Brave, every run is a Full
Sweep.

A run that failed, of either kind, is not handed out again the same UTC day: the next day's
run tries again, a Full Sweep still being due if it was one.

The ETL asks what is due, runs it and reports each run, and asks again until nothing is.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, time

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from job_scout import frequencies
from job_scout.ats_registry import domain as ats_registry
from job_scout.discovery.models import RunKind, SearchRun
from job_scout.search_providers import domain as search_providers
from job_scout.search_providers import options
from job_scout.search_providers.models import (
    FRESH_RUN_PROVIDERS,
    FRESHNESS_DAYS,
    FULL_SWEEP_DAYS,
    Freshness,
    SearchProvider,
    SearchProviderKey,
)
from job_scout.searches import domain as searches
from job_scout.searches.models import Search


@dataclass(frozen=True)
class DueRun:
    """A Search Run to run now: one Search, on one search host, through one Search Provider."""

    search: Search
    host: str
    search_provider: SearchProvider
    kind: RunKind
    freshness: Freshness  # none for a Full Sweep
    max_pages: int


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
    last_full_sweep: date | None  # the UTC day of its latest Full Sweep that did not fail
    failed_today: bool


async def due(session: AsyncSession, *, owner_id: uuid.UUID, now: datetime | None = None) -> Due:
    """The Search Runs that are due, in order: by Search, in the Screening Rules' order; then
    by Search Provider, Serper first; then by host, in the registry's order."""
    today = (now or datetime.now(UTC)).astimezone(UTC).date()
    in_use = await search_providers.in_use(session, owner_id=owner_id)
    searched = await ats_registry.searched(session, owner_id=owner_id)
    active = await searches.active(session, owner_id=owner_id)
    chosen = await options.options(session, owner_id=owner_id)
    history = await _histories(session, owner_id, today)
    runs = []
    for search in active:
        for provider, (_, provider_frequency) in in_use.items():
            for each in searched:
                every = frequencies.every([search.frequency, each.frequency, provider_frequency])
                for host in each.ats.search_hosts:
                    kind = _kind_due(
                        history.get((search.id, host, provider)), every, provider, chosen, today
                    )
                    if kind is not None:
                        runs.append(
                            DueRun(
                                search=search,
                                host=host,
                                search_provider=provider,
                                kind=kind,
                                freshness=chosen.freshness if kind == "fresh" else "none",
                                max_pages=chosen.pages[provider],
                            )
                        )
    return Due(keys=[key for key, _ in in_use.values()], runs=runs)


def _kind_due(
    history: _History | None,
    every: int | None,
    provider: SearchProvider,
    chosen: options.Options,
    today: date,
) -> RunKind | None:
    """The kind of run of the combination due today, or None when none is."""
    if every is None:  # off somewhere
        return None
    if history is None:  # never ran
        return "full"
    if history.failed_today:
        return None
    if history.last_success is None or history.last_full_sweep is None:  # never succeeded
        return "full"
    since_success = (today - history.last_success).days
    if provider not in FRESH_RUN_PROVIDERS:
        return "full" if since_success >= every else None
    sweep_every = FULL_SWEEP_DAYS.get(chosen.full_sweep)
    if sweep_every is None:  # Full Sweeps off: only the first run was one
        return "fresh" if since_success >= every else None
    if (today - history.last_full_sweep).days >= sweep_every:
        return "full"
    if since_success < every:
        return None
    looks_back = FRESHNESS_DAYS[chosen.freshness]
    return "full" if looks_back is not None and since_success > looks_back else "fresh"


async def _histories(
    session: AsyncSession, owner_id: uuid.UUID, today: date
) -> dict[_Combination, _History]:
    """How each combination the owner ran went: its latest success and its latest Full Sweep
    that succeeded, and whether it failed today."""
    start_of_today = datetime.combine(today, time.min, UTC)
    succeeded = SearchRun.status == "ok"
    rows = await session.execute(
        select(
            SearchRun.search_id,
            SearchRun.host,
            SearchRun.search_provider,
            func.max(SearchRun.ran_at).filter(succeeded),
            func.max(SearchRun.ran_at).filter(succeeded, SearchRun.kind == "full"),
            func.bool_or(and_(SearchRun.status == "failed", SearchRun.ran_at >= start_of_today)),
        )
        .where(SearchRun.owner_id == owner_id)
        .group_by(SearchRun.search_id, SearchRun.host, SearchRun.search_provider)
    )
    return {
        (search_id, host, provider): _History(
            last_success=_utc_day(last_success),
            last_full_sweep=_utc_day(last_full_sweep),
            failed_today=bool(failed_today),
        )
        for search_id, host, provider, last_success, last_full_sweep, failed_today in rows
    }


def _utc_day(at: datetime | None) -> date | None:
    return None if at is None else at.astimezone(UTC).date()
