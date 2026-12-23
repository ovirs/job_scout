"""Monthly Caps on the Search Providers: what each used of its cap this calendar month (UTC),
and handing out to the ETL only the Search Runs that fit in what is left.

A Search Provider's requests this month are those its Search Runs reported, failures and
retries included, and those its key checks made, which the Search Provider answered whether it
took the key or not. Each Search Run is handed out under a run id the webapp makes, and holds
its pages of the cap, the most requests it may make (the ETL stops it there), until a report
of that run id: then its own requests count instead, so what a run that ended early did not
use is free again at once. A run is charged once, by the first report of its id, however often
the ETL sends its reports, and only its own report lets go of what it held.

A run handed out and never reported, as when the ETL stopped before it could report, goes on
holding its pages for the month: its requests may have been spent, and the cap is a promise.
After `LEASE_TIME` its combination may be handed out again, under a new run id, and a report
of the first that comes later, however late, still frees what that run did not use. Each run
counts in the month it was handed out, so one that ends after midnight never spills over into
the next month's cap.

When what is left of the month is less than a run's pages, Discovery on that Search Provider
stops: its runs wait, never dropped, until the next month or a higher cap, while the other
Search Provider goes on. A cap less than a run's pages stops it until the cap is raised or
turned off, or a run reads fewer pages. A key's check, which the user starts, is never held
back by the cap, though it counts toward it.
"""

import uuid
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import ColumnElement, and_, exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from job_scout.discovery import due, runs
from job_scout.discovery.models import SearchRun, SearchRunLease
from job_scout.months import month_of, next_month, start
from job_scout.search_providers import domain as search_providers
from job_scout.search_providers import options
from job_scout.search_providers.models import (
    SEARCH_PROVIDERS,
    SearchKeyCheck,
    SearchProvider,
    SearchProviderKey,
)

# How long a Search Run handed out stays the ETL's to report before its combination may be
# handed out again: longer than any Discovery run takes
LEASE_TIME = timedelta(hours=6)


@dataclass(frozen=True)
class Usage:
    """What a Search Provider used of its Monthly Cap this month."""

    search_provider: SearchProvider
    month: date  # its first day
    monthly_cap: int | None  # None when off
    requests: int  # those its Search Runs reported and its key checks made
    held: int  # by its Search Runs handed out and not reported yet
    run_pages: int  # what one run holds: the most pages it reads
    in_use: bool  # whether Discovery searches through it: it has a key, and is not off

    @property
    def left(self) -> int | None:
        """The requests left this month for Search Runs to hold; None with no cap."""
        if self.monthly_cap is None:
            return None
        return max(0, self.monthly_cap - self.requests - self.held)

    @property
    def stopped(self) -> bool:
        """Whether the cap stops Discovery on it until the next month or a higher cap: what is
        left is less than a run's pages."""
        left = self.left
        return self.in_use and left is not None and left < self.run_pages

    @property
    def resumes_on(self) -> date | None:
        """When the next month, and its cap, begin; None when even a whole month's cap is less
        than a run's pages, so that only a higher cap, or fewer pages a run, resume it."""
        if self.monthly_cap is not None and self.monthly_cap < self.run_pages:
            return None
        return next_month(self.month)


@dataclass(frozen=True)
class HandedOut:
    """A Search Run handed out to the ETL, under the run id it is to report it by."""

    run: due.DueRun
    run_id: str
    max_requests: int  # what it holds of the cap: the most it may make, retries included


@dataclass(frozen=True)
class Handout:
    """What Discovery is to run now, and the keys of the Search Providers in use."""

    keys: list[SearchProviderKey]  # in the order Discovery uses them
    runs: list[HandedOut]


def _now() -> datetime:
    return datetime.now(UTC)


async def usage(
    session: AsyncSession, *, owner_id: uuid.UUID, now: datetime | None = None
) -> dict[SearchProvider, Usage]:
    """What each Search Provider used of its Monthly Cap this month, or the month `now` is in,
    in the order Discovery uses them; the cap is always the one set today. Read under
    Discovery's lock, so that a run being reported, or handed out, is seen either before or
    after, never as neither its hold nor its requests."""
    await runs.lock(session, owner_id)
    month = month_of(now or _now())
    since, until = start(month), start(next_month(month))
    counted_at = func.coalesce(SearchRunLease.handed_out_at, SearchRun.ran_at)
    reported = await session.execute(
        select(SearchRun.search_provider, func.sum(SearchRun.requests))
        .select_from(SearchRun)
        .outerjoin(
            SearchRunLease,
            and_(
                SearchRunLease.owner_id == SearchRun.owner_id,
                SearchRunLease.run_id == SearchRun.run_id,
            ),
        )
        .where(SearchRun.owner_id == owner_id, counted_at >= since, counted_at < until)
        .group_by(SearchRun.search_provider)
    )
    checked = await session.execute(
        select(SearchKeyCheck.search_provider, func.count())
        .where(
            SearchKeyCheck.owner_id == owner_id,
            SearchKeyCheck.checked_at >= since,
            SearchKeyCheck.checked_at < until,
        )
        .group_by(SearchKeyCheck.search_provider)
    )
    held = await session.execute(
        select(SearchRunLease.search_provider, func.sum(SearchRunLease.max_requests))
        .where(
            SearchRunLease.owner_id == owner_id,
            _not_reported(),
            SearchRunLease.handed_out_at >= since,
            SearchRunLease.handed_out_at < until,
        )
        .group_by(SearchRunLease.search_provider)
    )
    requests: dict[str, int] = {}
    for provider, count in [*reported, *checked]:
        requests[provider] = requests.get(provider, 0) + int(count)
    holding = {provider: int(count) for provider, count in held}
    caps = await search_providers.monthly_caps(session, owner_id=owner_id)
    pages = (await options.options(session, owner_id=owner_id)).pages
    in_use = await search_providers.in_use(session, owner_id=owner_id)
    return {
        name: Usage(
            search_provider=name,
            month=month,
            monthly_cap=caps[name],
            requests=requests.get(name, 0),
            held=holding.get(name, 0),
            run_pages=pages[name],
            in_use=name in in_use,
        )
        for name in SEARCH_PROVIDERS
    }


async def first_used_at(session: AsyncSession, *, owner_id: uuid.UUID) -> datetime | None:
    """When a Search Provider was first used: a Search Run handed out or reported, or a key
    checked."""
    firsts = [
        await session.scalar(select(func.min(at)).where(owner == owner_id))
        for at, owner in (
            (SearchRunLease.handed_out_at, SearchRunLease.owner_id),
            (SearchRun.ran_at, SearchRun.owner_id),
            (SearchKeyCheck.checked_at, SearchKeyCheck.owner_id),
        )
    ]
    return min((first for first in firsts if first is not None), default=None)


def _not_reported() -> ColumnElement[bool]:
    """Whether a lease's run is still to be reported: it holds its pages until then."""
    return ~exists().where(
        SearchRun.owner_id == SearchRunLease.owner_id, SearchRun.run_id == SearchRunLease.run_id
    )


async def hand_out(
    session: AsyncSession, *, owner_id: uuid.UUID, batch_id: str, now: datetime | None = None
) -> Handout:
    """The Search Runs due that fit in what is left of each Search Provider's Monthly Cap, in
    order, each held, under a new run id, as handed out to the ETL's Discovery run `batch_id`;
    the caller commits. Asked again under the same batch, a run it holds and has not reported
    is handed out again under the same run id, holding nothing more, so a retry hands out
    nothing twice; and a combination it reported is not handed out to it again, though due
    again, as on a new UTC day, since a Discovery run runs each once. A combination another
    Discovery run holds is left to it until reported, or
    for `LEASE_TIME`. Runs whose pages do not fit wait, while those of the other Search
    Provider go on. Asks are handed out one at a time, and reports recorded, under
    Discovery's lock, so two asks never share the last of a cap."""
    now = now or _now()
    await runs.lock(session, owner_id)
    found = await due.due(session, owner_id=owner_id, now=now)
    held_by_batch: dict[tuple[int, str, str], SearchRunLease] = {}
    ran_by_batch: set[tuple[int, str, str]] = set()
    held_elsewhere: set[tuple[int, str, str]] = set()
    for lease, still_held in await session.execute(
        select(SearchRunLease, _not_reported())
        .where(
            SearchRunLease.owner_id == owner_id,
            (SearchRunLease.batch_id == batch_id) | _not_reported(),
        )
        .order_by(SearchRunLease.handed_out_at, SearchRunLease.id)
    ):
        combination = (lease.search_id, lease.host, lease.search_provider)
        if lease.batch_id == batch_id:
            if still_held:
                held_by_batch[combination] = lease
            else:
                ran_by_batch.add(combination)
        elif lease.handed_out_at > now - LEASE_TIME:
            held_elsewhere.add(combination)
    left = {
        name: each.left for name, each in (await usage(session, owner_id=owner_id, now=now)).items()
    }
    handed = []
    for run in found.runs:
        combination = (run.search.id, run.host, run.search_provider)
        held = held_by_batch.get(combination)
        if held is not None:  # asked again: what it holds already
            pages = min(run.max_pages, held.max_requests)
            handed.append(HandedOut(replace(run, max_pages=pages), held.run_id, held.max_requests))
            continue
        if combination in ran_by_batch or combination in held_elsewhere:
            continue
        room = left[run.search_provider]
        if room is not None:
            if run.max_pages > room:
                continue  # waits for the next month, or a higher cap
            left[run.search_provider] = room - run.max_pages
        lease = SearchRunLease(
            owner_id=owner_id,
            batch_id=batch_id,
            run_id=str(uuid.uuid4()),
            search_id=run.search.id,
            host=run.host,
            search_provider=run.search_provider,
            kind=run.kind,
            max_requests=run.max_pages,
            handed_out_at=now,
        )
        session.add(lease)
        handed.append(HandedOut(run, lease.run_id, lease.max_requests))
    await session.flush()
    return Handout(keys=found.keys, runs=handed)
