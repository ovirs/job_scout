"""What a pull does to its Watchlist entry: the record of how it went, and the rules on when
a board's postings close and when a board that keeps failing is given up on.

The ETL pulls each board daily and retries a call whose answer it did not get, so a report
may arrive twice. Failures and empty snapshots are counted toward their rules at most once
per `SAME_PULL`: a retry, of the call or of the whole pull, never counts as another day's.
"""

import uuid
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from job_scout.job_postings import domain as job_postings
from job_scout.watchlist import domain as watchlist
from job_scout.watchlist.models import WatchlistEntry

# This many failed pulls in a row, and a board is broken
BROKEN_AFTER = 7

# A board with this many open postings closes them all only once this many complete
# snapshots in a row come back empty: one may be a glitch on the ATS's side
GUARDED_FROM = 5
EMPTY_SNAPSHOTS_TO_CLOSE = 2

# Reports this close together are of the same day's pull. Well under the day between two
# pulls, so a pull that starts early still counts, and well over any retrying
SAME_PULL = timedelta(hours=12)


class NotWatched(Exception):
    """The board is not an active Watchlist entry, so what is pulled from it is refused."""

    def __init__(self, ats: str, ats_board: str) -> None:
        super().__init__(f"{ats} board {ats_board} is not an active Watchlist entry")


async def active_entry(
    session: AsyncSession, *, owner_id: uuid.UUID, ats: str, ats_board: str
) -> WatchlistEntry:
    """The active entry for the board, locked until the transaction ends, so a board's pulls
    are recorded one at a time. Raises `NotWatched`."""
    entry = await _entry(session, owner_id, ats, ats_board)
    if entry is None or entry.status != "active":
        raise NotWatched(ats, ats_board)
    return entry


async def _entry(
    session: AsyncSession, owner_id: uuid.UUID, ats: str, ats_board: str
) -> WatchlistEntry | None:
    return await session.scalar(
        select(WatchlistEntry)
        .where(
            WatchlistEntry.owner_id == owner_id,
            WatchlistEntry.ats == ats,
            WatchlistEntry.ats_board == ats_board,
            WatchlistEntry.deleted_at.is_(None),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )


async def record_success(
    session: AsyncSession, entry: WatchlistEntry, *, board_name: str | None, now: datetime
) -> None:
    """The pull produced a snapshot: the entry is verified and its failures forgotten. The
    board's own name for the company replaces the entry's, on its postings too, unless the
    user renamed it. The caller commits."""
    entry.last_pull_at = now
    entry.last_pull_status = "ok"
    entry.last_pull_error = None
    entry.verified = True
    entry.consecutive_failures = 0
    if board_name and not entry.user_renamed and board_name != entry.company_name:
        await watchlist.name_company(session, entry, board_name)


def closes_missing(
    entry: WatchlistEntry, *, complete: bool, empty: bool, open_postings: int, now: datetime
) -> bool:
    """Whether the open postings a snapshot does not contain are closed: only by a complete
    one, and by an empty one of a board with `GUARDED_FROM` or more open only when it is not
    the first empty one in a row. Counts the empty ones; the caller commits."""
    if not empty:
        entry.consecutive_empty_snapshots = 0
        return complete
    if not complete:
        return False
    if _counts(entry.consecutive_empty_snapshots, entry.last_empty_counted_at, now):
        entry.consecutive_empty_snapshots += 1
        entry.last_empty_counted_at = now
    return (
        open_postings < GUARDED_FROM
        or entry.consecutive_empty_snapshots >= EMPTY_SNAPSHOTS_TO_CLOSE
    )


async def record_failure(
    session: AsyncSession,
    *,
    owner_id: uuid.UUID,
    ats: str,
    ats_board: str,
    error: str,
    now: datetime,
) -> None:
    """The pull failed. The seventh in a row marks the board broken: it is no longer pulled,
    and its open postings close. The caller commits. Raises `NotWatched`, but not for a board
    already broken, which stays as it is: the report that broke it may be sent again."""
    entry = await _entry(session, owner_id, ats, ats_board)
    if entry is not None and entry.status == "broken":
        return
    if entry is None or entry.status != "active":
        raise NotWatched(ats, ats_board)
    entry.last_pull_at = now
    entry.last_pull_status = "failed"
    entry.last_pull_error = error
    if _counts(entry.consecutive_failures, entry.last_failure_counted_at, now):
        entry.consecutive_failures += 1
        entry.last_failure_counted_at = now
    if entry.consecutive_failures >= BROKEN_AFTER:
        entry.status = "broken"
        for posting in await job_postings.lock_board(
            session, owner_id=owner_id, ats=ats, ats_board=ats_board
        ):
            job_postings.close(posting)


async def record_rate_limited(
    session: AsyncSession,
    *,
    owner_id: uuid.UUID,
    ats: str,
    ats_board: str,
    error: str,
    now: datetime,
) -> None:
    """The ATS put the pull off, which says nothing about the board: recorded, and neither
    counted as a failure nor as a success. The caller commits. Raises `NotWatched`."""
    entry = await active_entry(session, owner_id=owner_id, ats=ats, ats_board=ats_board)
    entry.last_pull_at = now
    entry.last_pull_status = "rate_limited"
    entry.last_pull_error = error


def _counts(count: int, counted_at: datetime | None, now: datetime) -> bool:
    """Whether a report counts as one more in the row, rather than as a retry of the pull
    last counted."""
    return count == 0 or counted_at is None or now - counted_at >= SAME_PULL
