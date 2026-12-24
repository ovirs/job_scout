"""What Discovery found for its requests, for the Costs page: per ATS, per Search Provider and
per kind of Search Run, in the last 30 days and in all, so that the user can turn off what
finds nothing.

A Search Run's requests are those its Search Provider answered, failures and retries included;
key checks belong to no run, so they are not here. The companies a run added are the Watchlist
entries it found first: one found again by a later run is credited to the first alone. A
company Discovery's rejection gate rejected does not count; one the user added anyway does,
as do those removed from the Watchlist since, or whose pulls broke. A company counts among
those with a posting screened in once any posting of its board, open or closed, screened in on
its latest Screening. The last 30 days hold the runs that ran in them, and the companies those
runs added, whenever their postings screened in.
"""

import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from job_scout.ats_registry import domain as ats_registry
from job_scout.ats_registry.registry import KNOWN_ATS, KnownAts
from job_scout.discovery.models import RunKind, SearchRun
from job_scout.job_postings.models import JobPosting
from job_scout.search_providers.models import SEARCH_PROVIDERS, SearchProvider
from job_scout.watchlist.models import WatchlistEntry

RECENT = timedelta(days=30)

# A Fresh Run against a Full Sweep
KINDS: tuple[RunKind, ...] = ("fresh", "full")


@dataclass(frozen=True)
class Found:
    """What some Search Runs found for their requests."""

    requests: int = 0
    companies_added: int = 0
    companies_screened_in: int = 0  # of those added, those with a posting screened in

    def __add__(self, other: "Found") -> "Found":
        return Found(
            self.requests + other.requests,
            self.companies_added + other.companies_added,
            self.companies_screened_in + other.companies_screened_in,
        )


@dataclass(frozen=True)
class Yield:
    """What some Search Runs found, in the last 30 days and in all."""

    recent: Found = Found()
    in_all: Found = Found()

    def plus(self, found: Found, *, recent: bool) -> "Yield":
        return Yield(self.recent + found if recent else self.recent, self.in_all + found)


@dataclass(frozen=True)
class DiscoveryResults:
    """What Discovery found, in the order the registry, Discovery and `KINDS` give. An ATS, a
    Search Provider or a kind with no Search Run ever is left out."""

    atss: list[tuple[KnownAts, Yield]]
    search_providers: list[tuple[SearchProvider, Yield]]
    kinds: list[tuple[RunKind, Yield]]


async def discovery_results(session: AsyncSession, *, owner_id: uuid.UUID) -> DiscoveryResults:
    """What the owner's Search Runs found for their requests, read in one statement so that
    its figures agree."""
    since = datetime.now(UTC) - RECENT
    screened_in = exists().where(
        JobPosting.owner_id == WatchlistEntry.owner_id,
        JobPosting.ats == WatchlistEntry.ats,
        JobPosting.ats_board == WatchlistEntry.ats_board,
        JobPosting.screened_in.is_(True),
    )
    added = (
        select(
            WatchlistEntry.discovered_by_search_run_id.label("run_id"),
            func.count().label("companies"),
            func.count().filter(screened_in).label("screened_in"),
        )
        .where(
            WatchlistEntry.owner_id == owner_id,
            WatchlistEntry.discovered_by_search_run_id.is_not(None),
            WatchlistEntry.status != "rejected_by_discovery",
        )
        .group_by(WatchlistEntry.discovered_by_search_run_id)
        .subquery()
    )
    recent = SearchRun.ran_at >= since
    rows = await session.execute(
        select(
            SearchRun.host,
            SearchRun.search_provider,
            SearchRun.kind,
            recent,
            func.sum(SearchRun.requests),
            func.coalesce(func.sum(added.c.companies), 0),
            func.coalesce(func.sum(added.c.screened_in), 0),
        )
        .outerjoin(added, added.c.run_id == SearchRun.id)
        .where(SearchRun.owner_id == owner_id)
        .group_by(SearchRun.host, SearchRun.search_provider, SearchRun.kind, recent)
    )
    atss: defaultdict[str, Yield] = defaultdict(Yield)
    search_providers: defaultdict[SearchProvider, Yield] = defaultdict(Yield)
    kinds: defaultdict[RunKind, Yield] = defaultdict(Yield)
    for host, search_provider, kind, within, requests, companies, with_screened_in in rows:
        found = Found(int(requests), int(companies), int(with_screened_in))
        try:
            ats = ats_registry.on_search_host(host).name
        except ats_registry.UnknownSearchHost:
            # Every host was a known one when its run was filed; one the registry no longer
            # knows has no ATS to be shown under, but still counts for its provider and kind
            pass
        else:
            atss[ats] = atss[ats].plus(found, recent=within)
        search_providers[search_provider] = search_providers[search_provider].plus(
            found, recent=within
        )
        kinds[kind] = kinds[kind].plus(found, recent=within)
    return DiscoveryResults(
        atss=[(ats, atss[ats.name]) for ats in KNOWN_ATS if ats.name in atss],
        search_providers=[
            (each, search_providers[each]) for each in SEARCH_PROVIDERS if each in search_providers
        ],
        kinds=[(kind, kinds[kind]) for kind in KINDS if kind in kinds],
    )
