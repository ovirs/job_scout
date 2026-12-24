"""What a pull does to its Watchlist entry: the record of how it went, and the rules on when
a board's postings close and when a board that keeps failing is given up on.

The ETL retries a call whose answer it did not get, so a report may arrive twice. Each names
its pull by an id the ETL made, the same on every retry, and one that repeats a report already
recorded changes nothing, whatever the user did in between.

Remembering the last pull of each kind is enough: a board's pulls run one at a time, so
none is retried once a later one has reported.
"""

import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from job_scout.job_postings import domain as job_postings
from job_scout.watchlist import domain as watchlist
from job_scout.watchlist import gate
from job_scout.watchlist.models import WatchlistEntry

# This many failed pulls in a row, and a board is broken
BROKEN_AFTER = 7

# A board with this many open postings closes them all only once this many complete
# snapshots in a row come back empty: one may be a glitch on the ATS's side
GUARDED_FROM = 5
EMPTY_SNAPSHOTS_TO_CLOSE = 2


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


async def entry_of_snapshot(
    session: AsyncSession, *, owner_id: uuid.UUID, ats: str, ats_board: str, pull_id: str
) -> WatchlistEntry:
    """The entry the pull's snapshot is of, locked as by `active_entry`; also when the company
    is no longer pulled, but this very pull came to something before, whose answer was lost:
    Discovery rejected the company on it, or left its board unchecked. Raises `NotWatched`."""
    entry = await _entry(session, owner_id, ats, ats_board)
    if entry is None or not (
        entry.status == "active"
        or gate.rejected_on(entry, pull_id)
        or entry.last_unchecked_pull_id == pull_id
    ):
        raise NotWatched(ats, ats_board)
    return entry


async def overtaken(
    session: AsyncSession, *, owner_id: uuid.UUID, ats: str, ats_board: str, pull_id: str
) -> bool:
    """Whether another pull was heard of after this one's board came in, which then changes
    nothing, even if the company is no longer pulled. The entry stays locked, as by
    `active_entry`."""
    entry = await _entry(session, owner_id, ats, ats_board)
    return entry is not None and entry.last_pull_id != pull_id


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


def first_snapshot(entry: WatchlistEntry) -> bool:
    """Whether no pull of the entry has produced a snapshot yet, so that the next one is its
    first pull. A broken entry given another try has had its first pull already."""
    return entry.last_snapshot_pull_id is None


def already_stored(entry: WatchlistEntry, pull_id: str) -> bool:
    """Whether the pull's snapshot was stored before, so that this one is a retry."""
    return entry.last_snapshot_pull_id == pull_id


def record_board_read(entry: WatchlistEntry, pull_id: str) -> None:
    """The pull read the board, whatever comes of it, which may take a while: it is the last
    heard of, and the failures in a row end here, so that those of later pulls count from it.
    A retry changes nothing. The caller holds the entry locked, and commits."""
    if entry.last_pull_id != pull_id:
        entry.last_pull_id = pull_id
        entry.consecutive_failures = 0


async def record_success(
    session: AsyncSession,
    entry: WatchlistEntry,
    *,
    pull_id: str,
    board_name: str | None,
    now: datetime,
) -> None:
    """The pull produced a snapshot, stored by the caller: the entry is verified and its
    failures forgotten. The board's own name for the company replaces the entry's, on its
    postings too, unless the user renamed it. The caller commits."""
    entry.last_pull_at = now
    entry.last_pull_status = "ok"
    entry.last_snapshot_pull_id = pull_id
    entry.last_pull_error = None
    entry.verified = True
    entry.consecutive_failures = 0
    await _name_from_board(session, entry, board_name)


async def _name_from_board(
    session: AsyncSession, entry: WatchlistEntry, board_name: str | None
) -> None:
    if board_name and not entry.user_renamed and board_name != entry.company_name:
        await watchlist.name_company(session, entry, board_name)


async def record_rejected(
    session: AsyncSession, entry: WatchlistEntry, *, board_name: str | None, now: datetime
) -> None:
    """The pull read the board, on which Discovery rejected the company, so nothing of it is
    stored but the board's own name for the company, unless the user renamed it. A retry
    changes nothing. The caller commits."""
    decision = gate.decision(entry)
    if decision is None or (entry.last_pull_at and entry.last_pull_at >= decision.decided_at):
        return
    entry.last_pull_at = now
    entry.last_pull_status = "ok"
    entry.last_pull_error = None
    entry.consecutive_failures = 0
    await _name_from_board(session, entry, board_name)


def record_unchecked(entry: WatchlistEntry, *, pull_id: str, reason: str, now: datetime) -> None:
    """The pull read the board, whose check could not be made, and why: nothing of it is
    stored, and the next pull tries again. Not a failure of the board's. The caller commits."""
    entry.last_pull_at = now
    entry.last_pull_status = "unchecked"
    entry.last_unchecked_pull_id = pull_id
    entry.last_pull_error = reason
    entry.consecutive_failures = 0


def closes_missing(
    entry: WatchlistEntry, *, complete: bool, empty: bool, open_postings: int
) -> bool:
    """Whether the open postings a snapshot does not contain are closed: only by a complete
    one, and by an empty one of a board with `GUARDED_FROM` or more open only when it is not
    the first empty one in a row. Counts the empty ones; the caller commits."""
    if not empty:
        entry.consecutive_empty_snapshots = 0
        return complete
    if not complete:
        return False
    entry.consecutive_empty_snapshots += 1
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
    pull_id: str,
    error: str,
    now: datetime,
) -> None:
    """The pull failed. The seventh in a row marks the board broken: it is no longer pulled,
    and its open postings close. The caller commits. Raises `NotWatched`."""
    entry = await _entry_without_snapshot(session, owner_id, ats, ats_board, pull_id)
    if entry is None or entry.last_failed_pull_id == pull_id:
        return
    entry.last_pull_at = now
    entry.last_pull_status = "failed"
    entry.last_pull_error = error
    entry.last_failed_pull_id = entry.last_pull_id = pull_id
    entry.consecutive_failures += 1
    if entry.consecutive_failures >= BROKEN_AFTER:
        entry.status = "broken"
        for posting in await job_postings.lock_board(
            session, owner_id=owner_id, ats=ats, ats_board=ats_board
        ):
            job_postings.close(posting, at=now)


async def record_rate_limited(
    session: AsyncSession,
    *,
    owner_id: uuid.UUID,
    ats: str,
    ats_board: str,
    pull_id: str,
    error: str,
    now: datetime,
) -> None:
    """The ATS put the pull off, which says nothing about the board: recorded, and neither
    counted as a failure nor as a success. The caller commits. Raises `NotWatched`."""
    entry = await _entry_without_snapshot(session, owner_id, ats, ats_board, pull_id)
    if entry is None or entry.last_rate_limited_pull_id == pull_id:
        return
    entry.last_pull_at = now
    entry.last_pull_status = "rate_limited"
    entry.last_pull_error = error
    entry.last_rate_limited_pull_id = entry.last_pull_id = pull_id


async def _entry_without_snapshot(
    session: AsyncSession, owner_id: uuid.UUID, ats: str, ats_board: str, pull_id: str
) -> WatchlistEntry | None:
    """The active entry, locked, to record a pull that produced no snapshot on; None when
    there is nothing to record: the pull's snapshot was stored, though its answer was lost,
    or the board is broken, maybe by this very report sent before. Raises `NotWatched`."""
    entry = await _entry(session, owner_id, ats, ats_board)
    if entry is not None and entry.status == "broken":
        return None
    if entry is None or entry.status != "active":
        raise NotWatched(ats, ats_board)
    return None if already_stored(entry, pull_id) else entry
