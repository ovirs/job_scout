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
What it is handed out of what is due, each run holding its pages of its Search Provider's
Monthly Cap until it is reported, is `caps.hand_out`'s; an estimate of a month replays these
same rules over settings not saved yet (see `estimate`).
"""

import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from job_scout import frequencies
from job_scout.ats_registry import domain as ats_registry
from job_scout.ats_registry.registry import BY_NAME
from job_scout.discovery.models import RunKind, SearchRun
from job_scout.frequencies import Frequency
from job_scout.search_providers import domain as search_providers
from job_scout.search_providers import options
from job_scout.search_providers.models import (
    FRESH_RUN_PROVIDERS,
    FRESHNESS_DAYS,
    FULL_SWEEP_DAYS,
    Freshness,
    FullSweepFrequency,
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


@dataclass(frozen=True)
class Draft:
    """Settings not saved yet, each laid over the saved one it names: what an estimate is
    made for. An empty draft is the settings as saved."""

    provider_frequencies: Mapping[SearchProvider, Frequency] = field(default_factory=dict)
    ats_frequencies: Mapping[str, Frequency] = field(default_factory=dict)  # by ATS name
    pages: Mapping[SearchProvider, int] = field(default_factory=dict)
    freshness: Freshness | None = None  # of Serper's Fresh Runs
    full_sweep: FullSweepFrequency | None = None  # how often Serper runs a Full Sweep


@dataclass(frozen=True)
class Setup:
    """What decides what is due: the active Searches, the Search Providers in use (those with
    a key, not off) with their keys and frequencies, the ATSs searched and how Discovery runs
    on each Search Provider."""

    searches: list[Search]
    keys: dict[SearchProvider, SearchProviderKey]  # in the order Discovery uses them
    provider_frequencies: dict[SearchProvider, Frequency]
    atss: list[ats_registry.AtsSearched]
    chosen: options.Options


async def setup(session: AsyncSession, *, owner_id: uuid.UUID, draft: Draft | None = None) -> Setup:
    """What decides what is due, as saved, with `draft` laid over it when given. Raises
    `ats_registry.UnknownAts` for a draft frequency of no known ATS."""
    draft = draft or Draft()
    unknown = [name for name in draft.ats_frequencies if name not in BY_NAME]
    if unknown:
        raise ats_registry.UnknownAts(unknown)
    found = await search_providers.keys(session, owner_id=owner_id)
    every = {
        **await search_providers.frequencies(session, owner_id=owner_id),
        **draft.provider_frequencies,
    }
    in_use = {name: key for name, key in found.items() if every[name] != "off"}
    atss = [
        replace(each, frequency=draft.ats_frequencies.get(each.ats.name, each.frequency))
        for each in await ats_registry.frequencies(session, owner_id=owner_id)
    ]
    saved = await options.options(session, owner_id=owner_id)
    return Setup(
        searches=await searches.active(session, owner_id=owner_id),
        keys=in_use,
        provider_frequencies={name: every[name] for name in in_use},
        atss=[each for each in atss if each.frequency != "off"],
        chosen=options.Options(
            pages={**saved.pages, **draft.pages},
            freshness=draft.freshness or saved.freshness,
            full_sweep=draft.full_sweep or saved.full_sweep,
        ),
    )


# A combination, as its runs are recorded
type Combination = tuple[int, str, SearchProvider]


@dataclass(frozen=True)
class Scheduled:
    """A combination of an active Search, a search host and a Search Provider in use, and how
    many UTC days apart it runs: None when off somewhere."""

    search: Search
    host: str
    search_provider: SearchProvider
    every: int | None

    @property
    def combination(self) -> Combination:
        return self.search.id, self.host, self.search_provider


def scheduled(setup: Setup) -> list[Scheduled]:
    """Every combination the setup makes, in the order what is due is handed out: by Search,
    in the Screening Rules' order; then by Search Provider, Serper first; then by host, in the
    registry's order."""
    return [
        Scheduled(
            search=search,
            host=host,
            search_provider=provider,
            every=frequencies.every([search.frequency, each.frequency, provider_frequency]),
        )
        for search in setup.searches
        for provider, provider_frequency in setup.provider_frequencies.items()
        for each in setup.atss
        for host in each.ats.search_hosts
    ]


@dataclass(frozen=True)
class History:
    """How a combination's runs went."""

    last_success: date | None  # the UTC day of its latest run that did not fail
    last_full_sweep: date | None  # the UTC day of its latest Full Sweep that did not fail
    failed_today: bool


async def due(session: AsyncSession, *, owner_id: uuid.UUID, now: datetime | None = None) -> Due:
    """The Search Runs that are due, in order: by Search, in the Screening Rules' order; then
    by Search Provider, Serper first; then by host, in the registry's order."""
    today = (now or datetime.now(UTC)).astimezone(UTC).date()
    found = await setup(session, owner_id=owner_id)
    history = await histories(session, owner_id=owner_id, today=today)
    runs = []
    for each in scheduled(found):
        kind = kind_due(
            history.get(each.combination), each.every, each.search_provider, found.chosen, today
        )
        if kind is not None:
            runs.append(
                DueRun(
                    search=each.search,
                    host=each.host,
                    search_provider=each.search_provider,
                    kind=kind,
                    freshness=found.chosen.freshness if kind == "fresh" else "none",
                    max_pages=found.chosen.pages[each.search_provider],
                )
            )
    return Due(keys=list(found.keys.values()), runs=runs)


def kind_due(
    history: History | None,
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


async def histories(
    session: AsyncSession, *, owner_id: uuid.UUID, today: date
) -> dict[Combination, History]:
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
        (search_id, host, provider): History(
            last_success=_utc_day(last_success),
            last_full_sweep=_utc_day(last_full_sweep),
            failed_today=bool(failed_today),
        )
        for search_id, host, provider, last_success, last_full_sweep, failed_today in rows
    }


def _utc_day(at: datetime | None) -> date | None:
    return None if at is None else at.astimezone(UTC).date()
