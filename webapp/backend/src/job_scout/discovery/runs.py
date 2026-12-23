"""Search Runs: the record of each Search's runs, one per search host and Search Provider, and
what follows from it: how each Search last ran, and when each ATS's First Run ends.

The ETL retries a report whose answer it did not get. Each names its run by an id the ETL
made, the same on every retry, so a run reported twice is recorded once. A failed run that
had found something reports twice too, its failure and then its results, and is one run, which
failed: it never passes for a success in between.
"""

import uuid
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime

from sqlalchemy import func, select, update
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
    searched = await ats_registry.searched(session, owner_id=owner_id)
    hosts = {host for each in searched for host in each.ats.search_hosts}
    providers = await search_providers.in_use(session, owner_id=owner_id)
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


async def first_runs_over(session: AsyncSession, *, owner_id: uuid.UUID, day: date) -> set[str]:
    """The ATSs whose First Run ended before that UTC day, by name: a company found on one
    that day does not belong to it. The day that ends a First Run still belongs to it."""
    ended = await session.scalars(
        select(FirstRun.ats).where(FirstRun.owner_id == owner_id, FirstRun.ended_on < day)
    )
    return set(ended)


async def update_first_runs(
    session: AsyncSession, run: SearchRun, *, left_out: Collection[str], supported: Collection[str]
) -> None:
    """Take a run whose results were just filed into account, on its UTC day. A run on a
    supported ATS begins its First Run, if none began; on one that is not, what it finds are
    Leads, so it begins nothing. The limit leaving out companies on the ATSs `left_out` keeps
    those ATSs' First Runs going past that day. The First Run of the ATS searched ends that
    day if nothing is left to find there: since it began, every active Search ran on each of
    the ATS's hosts without failing, through any Search Provider and on any day, and no
    company was left out that day. A failed run says nothing of that, having found only a part.
    A later run of the same day may undo an end; no later day does. The caller holds
    Discovery's lock, and commits."""
    owner_id, day = run.owner_id, utc_day(run)
    not_ended_before = FirstRun.ended_on.is_(None) | (FirstRun.ended_on == day)
    # An earlier run's results may be filed after a later one's
    began_at = func.least(FirstRun.began_at, run.ran_at)
    for ats_name in left_out:
        await session.execute(
            insert(FirstRun)
            .values(owner_id=owner_id, ats=ats_name, began_at=run.ran_at, left_out_on=day)
            .on_conflict_do_update(
                index_elements=[FirstRun.owner_id, FirstRun.ats],
                # The latest day, though an earlier one's results may be filed after it
                set_={
                    "ended_on": None,
                    "began_at": began_at,
                    "left_out_on": func.greatest(FirstRun.left_out_on, day),
                },
                where=not_ended_before,
            )
        )
    ats = ats_registry.on_search_host(run.host)
    if ats.name not in supported:  # what it found are Leads: its companies are all to come
        return
    await session.execute(
        insert(FirstRun)
        .values(owner_id=owner_id, ats=ats.name, began_at=run.ran_at)
        .on_conflict_do_update(
            index_elements=[FirstRun.owner_id, FirstRun.ats],
            set_={"began_at": began_at},
            where=not_ended_before,
        )
    )
    if run.status == "failed":
        return
    first_run = await session.scalar(
        select(FirstRun)
        .where(FirstRun.owner_id == owner_id, FirstRun.ats == ats.name)
        .execution_options(populate_existing=True)
    )
    assert first_run is not None  # made just now, if it was not there
    ended = first_run.left_out_on != day and await _every_search_ran(
        session, owner_id, ats.search_hosts, since=first_run.began_at
    )
    await session.execute(
        update(FirstRun)
        .where(FirstRun.id == first_run.id, not_ended_before)
        .values(ended_on=day if ended else None)
    )


def utc_day(run: SearchRun) -> date:
    """The day the run counts on, though its results may be filed after midnight."""
    return run.ran_at.astimezone(UTC).date()


async def _every_search_ran(
    session: AsyncSession, owner_id: uuid.UUID, hosts: Sequence[str], *, since: datetime
) -> bool:
    """Whether every active Search had a run on each of the hosts since then that did not
    fail, on whatever day."""
    rows = await session.execute(
        select(SearchRun.search_id, SearchRun.host).where(
            SearchRun.owner_id == owner_id,
            SearchRun.host.in_(hosts),
            SearchRun.ran_at >= since,
            SearchRun.status == "ok",
        )
    )
    ran = {(search_id, host) for search_id, host in rows}
    active = await searches.active(session, owner_id=owner_id)
    return bool(active) and all((search.id, host) in ran for search in active for host in hosts)
