"""Discovery's results: what each Search Run found, filed in one place.

The ETL submits a Search Run's raw result URLs, in the Search Provider's ranking order. The
run is recorded (see `runs.py`), and each URL is classified by the known-ATS registry:

- a board, or a posting on it, on a supported ATS: added to the Watchlist, unverified,
  unless the Watchlist already holds it (watched, removed by the user, rejected by
  Discovery or broken), and only while the day's limit on companies added allows. A broken
  one gets another try instead, which is no company added;
- a posting on a known ATS that is not supported: recorded as a Lead;
- anything else, a bare board on an unsupported ATS included: dropped.

A Lead keeps a result's title only from a provider whose terms let it be stored, Serper;
Brave's results are URLs only, so a title sent with one is ignored.

The limit counts every company Discovery added since the start of the day (UTC, the day
the daily DAG runs on), across all of the day's Search Runs, in the order their results
arrive. Boards over it are left out, to be found again by a later day's run.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from job_scout.ats_registry import domain as ats_registry
from job_scout.discovery import runs
from job_scout.discovery.models import DEFAULT_LIMIT_COMPANIES_PER_RUN, DiscoveryOptions, SearchRun
from job_scout.frequencies import Frequency
from job_scout.leads import domain as leads
from job_scout.search_providers import fresh_runs
from job_scout.search_providers.models import SearchProvider
from job_scout.searches.models import Search
from job_scout.watchlist import domain as watchlist

# A Search's recent yield, as the Searches screen shows it
RECENT = timedelta(days=7)

# The Search Providers whose result titles a Lead may keep
TITLED_PROVIDERS: frozenset[SearchProvider] = frozenset({"serper"})


@dataclass(frozen=True)
class Result:
    """One search result: its URL, and its title when the provider gives one."""

    url: str
    title: str | None


@dataclass(frozen=True)
class Filed:
    """What a Search Run's results came to."""

    companies_added: int  # new Watchlist entries
    companies_over_limit: int  # supported boards left for a later day by the limit
    leads: int  # results that are a posting on an unsupported ATS, new Leads or not
    dropped: int  # results neither added, left for later, already held, nor a Lead
    left_out: frozenset[str] = frozenset()  # the ATSs of the boards over the limit, by name


async def file_results(
    session: AsyncSession,
    *,
    owner_id: uuid.UUID,
    reported: runs.Reported,
    results: Sequence[Result],
) -> Filed:
    """File a Search Run's results, in their ranking order, and record the run, as a success
    unless it was reported failed; the caller commits. A retry of results already filed changes
    nothing, and comes to nothing. Raises `searches.NoSuchSearch` and
    `ats_registry.UnknownSearchHost`, filing nothing."""
    await _lock(session, owner_id)
    run = await runs.recorded(session, owner_id=owner_id, run_id=reported.run_id)
    if run is None:
        run = await runs.record(session, reported, owner_id=owner_id, status="ok")
    elif run.results is not None:
        return Filed(companies_added=0, companies_over_limit=0, leads=0, dropped=0)
    supported = await ats_registry.supported(session) or frozenset()
    run.ats_supported = ats_registry.on_search_host(run.host).name in supported
    filed = await _file(session, run, results, supported)
    run.results = len(results)
    run.companies_added = filed.companies_added
    run.companies_over_limit = filed.companies_over_limit
    await session.flush()
    await runs.update_first_runs(session, run, left_out=filed.left_out, supported=supported)
    return filed


async def record_failure(
    session: AsyncSession, *, owner_id: uuid.UUID, reported: runs.Reported, error: str
) -> None:
    """Record that a Search Run failed, and why; the caller commits. What it had found is
    filed after, by `file_results`. A run already recorded is left as it is. Raises
    `searches.NoSuchSearch` and `ats_registry.UnknownSearchHost`."""
    await _lock(session, owner_id)
    if await runs.recorded(session, owner_id=owner_id, run_id=reported.run_id) is not None:
        return
    await runs.record(session, reported, owner_id=owner_id, status="failed", error=error)


async def _file(
    session: AsyncSession, run: SearchRun, results: Sequence[Result], supported: frozenset[str]
) -> Filed:
    """File each of the run's results as its URL says."""
    owner_id, search_id = run.owner_id, run.search_id
    titled = run.search_provider in TITLED_PROVIDERS
    first_runs_over = await runs.first_runs_over(session, owner_id=owner_id, day=runs.utc_day(run))

    found: list[tuple[Result, ats_registry.Board]] = []
    dropped = 0
    for result in results:
        board = ats_registry.parse(result.url)
        if isinstance(board, ats_registry.Board):
            found.append((result, board))
        else:
            dropped += 1  # on no known ATS, or on a regional host

    supported_boards = {
        (board.ats.name, board.ats_board) for _, board in found if board.ats.name in supported
    }
    await watchlist.retry_broken(session, owner_id=owner_id, boards=supported_boards)
    held = await watchlist.held(session, owner_id=owner_id, boards=supported_boards)
    room = await _room_today(session, owner_id)
    added = over_limit = lead_count = 0
    left_out: set[str] = set()
    for result, board in found:
        if board.ats.name in supported:
            key = (board.ats.name, board.ats_board)
            if key in held:
                continue
            held.add(key)  # once per run, however many of its postings come up
            if room is not None and room <= 0:
                over_limit += 1
                left_out.add(board.ats.name)
            elif await watchlist.add_discovered(
                session,
                owner_id=owner_id,
                board=board,
                search_id=search_id,
                search_run_id=run.id,
                in_first_run=board.ats.name not in first_runs_over,
            ):
                added += 1
                room = None if room is None else room - 1
        elif board.posting_id is not None:
            await leads.record(
                session,
                owner_id=owner_id,
                board=board,
                posting_id=board.posting_id,
                url=_with_scheme(result.url.strip()),
                title=((result.title or "").strip() or None) if titled else None,
                search_id=search_id,
            )
            lead_count += 1
        else:
            dropped += 1  # a bare board on an unsupported ATS
    return Filed(
        companies_added=added,
        companies_over_limit=over_limit,
        leads=lead_count,
        dropped=dropped,
        left_out=frozenset(left_out),
    )


def _with_scheme(url: str) -> str:
    """The URL as a link opens it: `https://` when it left out its scheme, as the registry
    reads it then."""
    return url if "://" in url else "https://" + url


async def _room_today(session: AsyncSession, owner_id: uuid.UUID) -> int | None:
    """How many more companies Discovery may add today; None for no limit."""
    limit = await limit_companies_per_run(session, owner_id=owner_id)
    if limit is None:
        return None
    start_of_day = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    added = await watchlist.discovered_since(session, owner_id=owner_id, since=start_of_day)
    return max(0, limit - added)


async def _lock(session: AsyncSession, owner_id: uuid.UUID) -> None:
    """Record the owner's Search Runs one at a time until the transaction ends, so two runs
    never both take the day's last room under the limit."""
    key = func.hashtextextended(f"discovery:{owner_id}", 0)
    await session.execute(select(func.pg_advisory_xact_lock(key)))


async def save_ats_frequency(
    session: AsyncSession, *, owner_id: uuid.UUID, ats: str, frequency: Frequency
) -> ats_registry.AtsSearched:
    """Set how often Discovery searches the ATS, from its next run; the caller commits.
    Raises `ats_registry.UnknownAts`, changing nothing, and `fresh_runs.FreshnessConflict`
    when it would be longer than Serper's freshness filter, changing nothing once the caller
    rolls back."""
    async with fresh_runs.kept_fresh(session, owner_id=owner_id):
        return await ats_registry.save_frequency(
            session, owner_id=owner_id, ats=ats, frequency=frequency
        )


async def limit_companies_per_run(session: AsyncSession, *, owner_id: uuid.UUID) -> int | None:
    """The most companies a day's Discovery run adds to the Watchlist; None for no limit."""
    options = await session.scalar(
        select(DiscoveryOptions).where(DiscoveryOptions.owner_id == owner_id)
    )
    return DEFAULT_LIMIT_COMPANIES_PER_RUN if options is None else options.limit_companies_per_run


async def save_limit_companies_per_run(
    session: AsyncSession, *, owner_id: uuid.UUID, limit: int | None
) -> None:
    """Make `limit` the most companies a day's run adds; None for no limit. The caller
    commits."""
    await session.execute(
        insert(DiscoveryOptions)
        .values(owner_id=owner_id, limit_companies_per_run=limit)
        .on_conflict_do_update(
            index_elements=[DiscoveryOptions.owner_id], set_={"limit_companies_per_run": limit}
        )
    )


@dataclass(frozen=True)
class SearchYield:
    """What a Search found: the companies it added to the Watchlist, in all and lately, and
    the Leads it found first."""

    companies_added: int
    companies_added_recently: int  # within `RECENT`
    leads_found: int


async def yields(
    session: AsyncSession, *, owner_id: uuid.UUID, of: Sequence[Search]
) -> dict[int, SearchYield]:
    """What each of the Searches found, by Search id."""
    ids = [search.id for search in of]
    added = await watchlist.added_by(
        session, owner_id=owner_id, search_ids=ids, since=datetime.now(UTC) - RECENT
    )
    lead_counts = await leads.found_by(session, owner_id=owner_id, search_ids=ids)
    return {
        search_id: SearchYield(
            companies_added=added.get(search_id, (0, 0))[0],
            companies_added_recently=added.get(search_id, (0, 0))[1],
            leads_found=lead_counts.get(search_id, 0),
        )
        for search_id in ids
    }
