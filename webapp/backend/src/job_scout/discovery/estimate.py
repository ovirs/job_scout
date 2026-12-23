"""An estimate of the requests a month of Discovery would make through each Search Provider,
for the settings on screen before they are saved: the saved ones with a draft laid over them.

It replays the next `DAYS` UTC days, from each combination's own history, with the very rules
that say what is due (see `due`): each frequency, the least frequent winning, each Fresh Run
and Full Sweep, every run taken to succeed. Each run is counted at the pages past successful
runs of the same host, Search Provider and kind read on average, a request a page, but never
more than the pages a run may read; with no such run yet, at those pages. Monthly Caps are
left out: it says what the settings would use.
"""

import uuid
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from job_scout.discovery import due
from job_scout.discovery.models import RunKind, SearchRun
from job_scout.search_providers.models import SEARCH_PROVIDERS, SearchProvider

# The days a month's estimate covers
DAYS = 30


@dataclass(frozen=True)
class Estimate:
    """What a month of Discovery would make through one Search Provider."""

    search_provider: SearchProvider
    in_use: bool  # whether Discovery would search through it: it has a key, and is not off
    runs: int
    requests: int


async def estimate(
    session: AsyncSession,
    *,
    owner_id: uuid.UUID,
    draft: due.Draft,
    now: datetime | None = None,
) -> dict[SearchProvider, Estimate]:
    """The requests the next `DAYS` days would make through each Search Provider, in the
    order Discovery uses them, for the saved settings with `draft` laid over them. Raises
    `ats_registry.UnknownAts` for a draft frequency of no known ATS."""
    today = (now or datetime.now(UTC)).astimezone(UTC).date()
    setup = await due.setup(session, owner_id=owner_id, draft=draft)
    history = await due.histories(session, owner_id=owner_id, today=today)
    average = await _average_pages(session, owner_id)
    runs = dict.fromkeys(SEARCH_PROVIDERS, 0)
    requests = dict.fromkeys(SEARCH_PROVIDERS, 0.0)
    combinations = due.scheduled(setup)
    for offset in range(DAYS):
        day = today + timedelta(days=offset)
        for each in combinations:
            went = history.get(each.combination)
            if offset > 0 and went is not None:
                went = replace(went, failed_today=False)
            kind = due.kind_due(went, each.every, each.search_provider, setup.chosen, day)
            if kind is None:
                continue
            pages = setup.chosen.pages[each.search_provider]
            runs[each.search_provider] += 1
            requests[each.search_provider] += min(
                average.get((each.host, each.search_provider, kind), pages), pages
            )
            history[each.combination] = due.History(
                last_success=day,
                last_full_sweep=day
                if kind == "full"
                else (None if went is None else went.last_full_sweep),
                failed_today=False,
            )
    return {
        name: Estimate(
            search_provider=name,
            in_use=name in setup.keys,
            runs=runs[name],
            requests=round(requests[name]),
        )
        for name in SEARCH_PROVIDERS
    }


async def _average_pages(
    session: AsyncSession, owner_id: uuid.UUID
) -> dict[tuple[str, SearchProvider, RunKind], float]:
    """The pages the owner's successful Search Runs read on average, by host, Search Provider
    and kind, of those that counted them."""
    rows = await session.execute(
        select(SearchRun.host, SearchRun.search_provider, SearchRun.kind, func.avg(SearchRun.pages))
        .where(
            SearchRun.owner_id == owner_id,
            SearchRun.status == "ok",
            SearchRun.pages.is_not(None),
        )
        .group_by(SearchRun.host, SearchRun.search_provider, SearchRun.kind)
    )
    return {(host, provider, kind): float(mean) for host, provider, kind, mean in rows}
