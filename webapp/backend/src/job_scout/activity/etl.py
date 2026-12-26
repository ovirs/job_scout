"""What the ETL last reported: its check-in, its last Discovery run and its last board pulls."""

import uuid
from datetime import datetime, timedelta

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from job_scout.activity.schemas import (
    BoardPullsRead,
    DiscoveryRunRead,
    EtlRead,
    FailingCompanyRead,
)
from job_scout.ats_registry.models import AdapterReport
from job_scout.discovery.models import SearchRun, SearchRunLease
from job_scout.watchlist.models import WatchlistEntry

# The ETL checks in as each day's run begins, at 00:00 UTC: a day, and an hour to spare
OVERDUE_AFTER = timedelta(hours=25)

# How many of the companies whose last pull failed are named
FAILING_SHOWN = 5


async def etl(session: AsyncSession, *, owner_id: uuid.UUID, now: datetime) -> EtlRead:
    checked_in_at = await session.scalar(select(AdapterReport.reported_at))
    return EtlRead(
        checked_in_at=checked_in_at,
        overdue=checked_in_at is not None and checked_in_at < now - OVERDUE_AFTER,
        discovery=await _discovery(session, owner_id),
        pulls=await _pulls(session, owner_id),
    )


async def _discovery(session: AsyncSession, owner_id: uuid.UUID) -> DiscoveryRunRead | None:
    """The Search Runs handed out in one batch with the last one; or, for one reported with no
    record of that, those of its UTC day."""
    batch = func.coalesce(
        SearchRunLease.batch_id,
        func.to_char(func.timezone("UTC", SearchRun.ran_at), "YYYY-MM-DD"),
    )
    runs = (
        select(SearchRun, batch.label("batch"))
        .outerjoin(
            SearchRunLease,
            (SearchRunLease.owner_id == SearchRun.owner_id)
            & (SearchRunLease.run_id == SearchRun.run_id),
        )
        .where(SearchRun.owner_id == owner_id)
        .order_by(SearchRun.ran_at.desc(), SearchRun.id.desc())
    )
    last = (await session.execute(runs.limit(1))).first()
    if last is None:
        return None
    of_batch = [run for run, _ in await session.execute(runs.where(batch == last.batch))]
    failed = [run for run in of_batch if run.status == "failed"]
    return DiscoveryRunRead(
        ended_at=of_batch[0].ran_at,
        search_runs=len(of_batch),
        failed=len(failed),
        companies_added=sum(run.companies_added for run in of_batch),
        error=failed[0].error if failed else None,
    )


async def _pulls(session: AsyncSession, owner_id: uuid.UUID) -> BoardPullsRead | None:
    """Only each company's latest pull is kept, so the last round of pulls is that of the last
    day (UTC) with one."""
    last_day = func.date_trunc("day", func.max(WatchlistEntry.last_pull_at).over(), "UTC")
    watched = (
        select(
            WatchlistEntry.company_name,
            WatchlistEntry.status,
            WatchlistEntry.last_pull_at,
            WatchlistEntry.last_pull_status,
            WatchlistEntry.last_pull_error,
            WatchlistEntry.consecutive_failures,
            (WatchlistEntry.last_pull_at >= last_day).label("latest"),
        )
        .where(
            WatchlistEntry.owner_id == owner_id,
            WatchlistEntry.deleted_at.is_(None),
            WatchlistEntry.status != "rejected_by_discovery",
        )
        .subquery()
    )
    pulled = watched.c.last_pull_status
    counts = (
        await session.execute(
            select(
                func.max(watched.c.last_pull_at).label("ended_at"),
                *(
                    func.count().filter(watched.c.latest, pulled == status).label(status)
                    for status in ("ok", "failed", "rate_limited", "unchecked")
                ),
                func.count()
                .filter(
                    watched.c.status == "active",
                    or_(watched.c.latest.is_(None), ~watched.c.latest),
                )
                .label("not_pulled"),
                func.count().filter(watched.c.status == "broken").label("broken"),
            )
        )
    ).one()
    if counts.ended_at is None:
        return None
    failing = await session.execute(
        select(watched.c.company_name, watched.c.last_pull_error, watched.c.consecutive_failures)
        .where(watched.c.latest, pulled == "failed")
        .order_by(
            watched.c.consecutive_failures.desc(),
            watched.c.last_pull_at.desc(),
            watched.c.company_name,
        )
        .limit(FAILING_SHOWN)
    )
    return BoardPullsRead(
        ended_at=counts.ended_at,
        ok=counts.ok,
        failed=counts.failed,
        rate_limited=counts.rate_limited,
        unchecked=counts.unchecked,
        not_pulled=counts.not_pulled,
        broken=counts.broken,
        failing=[
            FailingCompanyRead(company=company, error=error or "", consecutive_failures=failures)
            for company, error, failures in failing
        ],
    )
