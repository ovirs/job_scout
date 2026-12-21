"""Search Runs: the record of each Search's runs, one per search host and Search Provider, and
what follows from it: how each Search last ran, and when each ATS's First Run ends.

The ETL retries a report whose answer it did not get. Each names its run by an id the ETL
made, the same on every retry, so a run reported twice is recorded once. A failed run that
had found something reports twice too, its results and then its failure, and is one run, which
failed.
"""

import uuid
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import distinct_on, insert
from sqlalchemy.ext.asyncio import AsyncSession

from job_scout.ats_registry import domain as ats_registry
from job_scout.discovery.models import FirstRun, RunKind, SearchRun
from job_scout.search_providers import domain as search_providers
from job_scout.search_providers.models import SearchProvider
from job_scout.searches import domain as searches
from job_scout.searches.models import RunStatus, Search


@dataclass(frozen=True)
class Reported:
    """A Search Run, as the ETL reports it."""

    run_id: str
    search_id: int
    host: str
    search_provider: SearchProvider
    kind: RunKind
    requests: int  # those the Search Provider answered, retries included


async def recorded(session: AsyncSession, *, owner_id: uuid.UUID, run_id: str) -> SearchRun | None:
    """The run, if it was reported before."""
    return await session.scalar(
        select(SearchRun).where(SearchRun.owner_id == owner_id, SearchRun.run_id == run_id)
    )


async def record(
    session: AsyncSession,
    reported: Reported,
    *,
    owner_id: uuid.UUID,
    status: RunStatus,
    error: str | None = None,
) -> SearchRun:
    """Record a run not reported before, of a removed Search too, since a run may end after
    the rules dropped it; the caller commits. Raises `searches.NoSuchSearch`, and
    `ats_registry.UnknownSearchHost`."""
    await searches.require(session, owner_id=owner_id, search_id=reported.search_id)
    ats_registry.on_search_host(reported.host)
    run = SearchRun(
        owner_id=owner_id,
        run_id=reported.run_id,
        search_id=reported.search_id,
        host=reported.host,
        search_provider=reported.search_provider,
        kind=reported.kind,
        ran_at=datetime.now(UTC),
        requests=reported.requests,
        status=status,
        error=error,
    )
    session.add(run)
    await session.flush()
    return run


# How each Search last ran


@dataclass(frozen=True)
class LastRun:
    """How a Search's latest runs went, taken together."""

    at: datetime | None  # None until it first runs
    status: RunStatus | None  # failed if any of them did
    error: str | None  # why each that failed did, and on which host


async def last_runs(
    session: AsyncSession, *, owner_id: uuid.UUID, of: Sequence[Search]
) -> dict[int, LastRun]:
    """How each of the Searches last ran, by Search id: its latest run on each host through
    each Search Provider. Those on a host or Search Provider Discovery no longer uses are left
    out while it has any other, so that a failure there does not show for ever."""
    hosts = {host for ats in await ats_registry.searched(session) for host in ats.search_hosts}
    providers = await search_providers.keys(session, owner_id=owner_id)
    latest: dict[int, list[SearchRun]] = {search.id: [] for search in of}
    for run in await session.scalars(
        select(SearchRun)
        .where(SearchRun.owner_id == owner_id, SearchRun.search_id.in_(list(latest)))
        .ext(distinct_on(SearchRun.search_id, SearchRun.host, SearchRun.search_provider))
        .order_by(
            SearchRun.search_id, SearchRun.host, SearchRun.search_provider, SearchRun.id.desc()
        )
    ):
        latest[run.search_id].append(run)
    last = {}
    for search in of:
        runs = latest[search.id]
        in_use = [run for run in runs if run.host in hosts and run.search_provider in providers]
        last[search.id] = _taken_together(search, in_use or runs)
    return last


def _taken_together(search: Search, runs: list[SearchRun]) -> LastRun:
    if not runs:  # none recorded: how it ran before they were, if it did
        return LastRun(search.last_run_at, search.last_run_status, search.last_run_error)
    failed = sorted((run for run in runs if run.status == "failed"), key=lambda run: run.id)
    return LastRun(
        at=max(run.ran_at for run in runs),
        status="failed" if failed else "ok",
        error="; ".join(f"{run.error} (on {run.host})" for run in failed) or None,
    )


# First Runs


async def first_runs_over(session: AsyncSession, *, owner_id: uuid.UUID) -> set[str]:
    """The ATSs whose First Run ended before today, by name: a company found on one now does
    not belong to it. The day that ends a First Run still belongs to it."""
    ended = await session.scalars(
        select(FirstRun.ats).where(
            FirstRun.owner_id == owner_id, FirstRun.ended_on < datetime.now(UTC).date()
        )
    )
    return set(ended)


async def update_first_run(
    session: AsyncSession, *, owner_id: uuid.UUID, host: str, supported: Collection[str]
) -> None:
    """After a run on `host` is recorded, end its ATS's First Run today if today's runs there
    left nothing to find: every Search ran, on each of its hosts, and the limit left no
    company out. A later run of the same day may undo that; no later day does. The caller
    holds Discovery's lock, and commits."""
    ats = ats_registry.on_search_host(host)
    today = datetime.now(UTC).date()
    # On an unsupported ATS, every company found is left out
    complete = ats.name in supported and await _nothing_left(
        session, owner_id, ats.search_hosts, today
    )
    ended_on = today if complete else None
    await session.execute(
        insert(FirstRun)
        .values(owner_id=owner_id, ats=ats.name, ended_on=ended_on)
        .on_conflict_do_update(
            index_elements=[FirstRun.owner_id, FirstRun.ats],
            set_={"ended_on": ended_on},
            where=FirstRun.ended_on.is_(None) | (FirstRun.ended_on == today),
        )
    )


async def _nothing_left(
    session: AsyncSession, owner_id: uuid.UUID, hosts: Sequence[str], day: date
) -> bool:
    """Whether every active Search had a run on each of the hosts that day that did not fail,
    through any Search Provider, and no run there left a company out."""
    runs = list(
        await session.scalars(
            select(SearchRun).where(
                SearchRun.owner_id == owner_id,
                SearchRun.host.in_(hosts),
                SearchRun.ran_at >= datetime.combine(day, time.min, UTC),
            )
        )
    )
    if any(run.companies_over_limit for run in runs):
        return False
    ran = {(run.search_id, run.host) for run in runs if run.status == "ok"}
    active = await searches.active(session, owner_id=owner_id)
    return bool(active) and all((search.id, host) in ran for search in active for host in hosts)
