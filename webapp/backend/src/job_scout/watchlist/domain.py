"""The Watchlist: the companies whose boards the Pipelines pull.

Only a board on a supported ATS can be added. The user adds one by pasting a URL of the
board or of one of its postings; a manual paste is never checked by Discovery's rejection
gate (see `gate.py`). Removing an entry keeps it, and its postings, and pasting it again
brings it back.

Discovery adds the boards its Searches find, but never one the Watchlist already holds in
any state: watched, removed by the user, rejected by Discovery or broken. Finding a broken
one again only gives it another try. What each pull does to an entry is in `pulls.py`.
"""

import uuid
from collections.abc import Iterable
from datetime import UTC, datetime

from sqlalchemy import Select, func, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from job_scout.ats_registry import domain as ats_registry
from job_scout.ats_registry.registry import BY_NAME, KNOWN_ATS
from job_scout.job_postings import domain as job_postings
from job_scout.searches.models import Search
from job_scout.watchlist import gate
from job_scout.watchlist.models import WatchlistEntry


class Refused(Exception):
    """A URL that cannot be added, with why, as the user reads it."""


class AlreadyWatched(Refused):
    def __init__(self, entry: WatchlistEntry) -> None:
        super().__init__(f"{entry.company_name} is already on the Watchlist.")


async def add_manually(session: AsyncSession, *, owner_id: uuid.UUID, url: str) -> WatchlistEntry:
    """Add the board the URL names, unverified until its first pull, named from its slug; or
    bring back the one already there if it was removed, rejected by Discovery or broken. The
    caller commits. Refused, with why, when the board is not on a supported ATS or is
    already watched; except that one Discovery found and has not decided on is then watched
    at the user's word, never to be checked."""
    board = await _supported_board(session, url)
    entry = await session.scalar(
        select(WatchlistEntry)
        .where(
            WatchlistEntry.owner_id == owner_id,
            WatchlistEntry.ats == board.ats.name,
            WatchlistEntry.ats_board == board.ats_board,
        )
        .with_for_update()  # so that no decision on its board lands meanwhile
    )
    if entry is None:
        entry = WatchlistEntry(
            owner_id=owner_id,
            ats=board.ats.name,
            ats_board=board.ats_board,
            company_name=ats_registry.company_name(board.company_slug),
            user_renamed=False,
            origin="manual",
            verified=False,
            status="active",
        )
        session.add(entry)
        await session.flush()
        return entry
    if entry.deleted_at is None and entry.status == "active" and not gate.applies(entry):
        raise AlreadyWatched(entry)
    entry.gate_waived = True
    if entry.status == "broken":
        entry.verified = False  # another try, from scratch
    entry.status = "active"
    entry.deleted_at = None
    entry.consecutive_failures = 0
    entry.consecutive_empty_snapshots = 0
    return entry


async def _supported_board(session: AsyncSession, url: str) -> ats_registry.Board:
    board = ats_registry.parse(url)
    if isinstance(board, ats_registry.RegionalBoard):
        raise Refused("EU Greenhouse / EU Lever boards are not supported yet.")
    if board is None:
        known = ", ".join(ats.label for ats in KNOWN_ATS)
        raise Refused(
            f"This is not a board or posting URL on a known ATS ({known}). Paste the URL of "
            "the company's careers board, or of one of its postings."
        )
    supported = await ats_registry.supported(session)
    if supported is None:
        raise Refused(
            "Pipelines have not reported their adapters yet, so no ATS can be watched yet. "
            "Try again once the ETL has run."
        )
    if board.ats.name not in supported:
        labels = ", ".join(sorted(BY_NAME[name].label for name in supported)) or "none"
        raise Refused(
            f"{board.ats.label} boards are not supported yet: no Pipeline pulls them. "
            f"Supported: {labels}."
        )
    return board


async def held(
    session: AsyncSession, *, owner_id: uuid.UUID, boards: Iterable[tuple[str, str]]
) -> set[tuple[str, str]]:
    """Which of the `(ats, ats_board)` boards the Watchlist holds, in any state."""
    wanted = list(set(boards))
    if not wanted:
        return set()
    rows = await session.execute(
        select(WatchlistEntry.ats, WatchlistEntry.ats_board).where(
            WatchlistEntry.owner_id == owner_id,
            tuple_(WatchlistEntry.ats, WatchlistEntry.ats_board).in_(wanted),
        )
    )
    return {(ats, ats_board) for ats, ats_board in rows}


async def add_discovered(
    session: AsyncSession,
    *,
    owner_id: uuid.UUID,
    board: ats_registry.Board,
    search_id: int,
    search_run_id: int,
    in_first_run: bool,
) -> bool:
    """Add the board a Search Run found, unverified until its first pull, named from its
    slug, and whether that was in its ATS's First Run; whether it was added, which it is not
    when the Watchlist already holds it. The caller commits."""
    now = datetime.now(UTC)
    added = await session.scalar(
        insert(WatchlistEntry)
        .values(
            owner_id=owner_id,
            ats=board.ats.name,
            ats_board=board.ats_board,
            company_name=ats_registry.company_name(board.company_slug),
            user_renamed=False,
            origin="discovery",
            added_at=now,
            discovered_by_search_id=search_id,
            discovered_at=now,
            discovered_by_search_run_id=search_run_id,
            in_first_run=in_first_run,
            verified=False,
            status="active",
        )
        .on_conflict_do_nothing(
            index_elements=[WatchlistEntry.owner_id, WatchlistEntry.ats, WatchlistEntry.ats_board]
        )
        .returning(WatchlistEntry.id)
    )
    return added is not None


async def retry_broken(
    session: AsyncSession, *, owner_id: uuid.UUID, boards: Iterable[tuple[str, str]]
) -> None:
    """Give the broken ones of the `(ats, ats_board)` boards, which Discovery found again,
    another try: active and unverified. One the user removed stays removed. The caller
    commits."""
    wanted = list(set(boards))
    if not wanted:
        return
    await session.execute(
        update(WatchlistEntry)
        .where(
            WatchlistEntry.owner_id == owner_id,
            tuple_(WatchlistEntry.ats, WatchlistEntry.ats_board).in_(wanted),
            WatchlistEntry.status == "broken",
            WatchlistEntry.deleted_at.is_(None),
        )
        .values(
            status="active", verified=False, consecutive_failures=0, consecutive_empty_snapshots=0
        )
    )


async def discovered_since(session: AsyncSession, *, owner_id: uuid.UUID, since: datetime) -> int:
    """How many entries Discovery added since then, whatever became of them."""
    count = await session.scalar(
        select(func.count()).where(
            WatchlistEntry.owner_id == owner_id, WatchlistEntry.discovered_at >= since
        )
    )
    return count or 0


async def added_by(
    session: AsyncSession, *, owner_id: uuid.UUID, search_ids: Iterable[int], since: datetime
) -> dict[int, tuple[int, int]]:
    """How many entries each of the Searches added, whatever became of them: in all, and
    since then; by Search id. One that added none is left out."""
    rows = await session.execute(
        select(
            WatchlistEntry.discovered_by_search_id,
            func.count(),
            func.count().filter(WatchlistEntry.discovered_at >= since),
        )
        .where(
            WatchlistEntry.owner_id == owner_id,
            WatchlistEntry.discovered_by_search_id.in_(list(search_ids)),
        )
        .group_by(WatchlistEntry.discovered_by_search_id)
    )
    return {
        search_id: (total, recent) for search_id, total, recent in rows if search_id is not None
    }


async def found_by(session: AsyncSession, entries: Iterable[WatchlistEntry]) -> dict[int, Search]:
    """The Searches that found the entries Discovery added, by Search id."""
    ids = {entry.discovered_by_search_id for entry in entries} - {None}
    if not ids:
        return {}
    found = await session.scalars(select(Search).where(Search.id.in_(ids)))
    return {search.id: search for search in found}


async def entry(
    session: AsyncSession, *, owner_id: uuid.UUID, entry_id: int
) -> WatchlistEntry | None:
    """An entry, unless it was removed."""
    return await session.scalar(
        select(WatchlistEntry).where(
            WatchlistEntry.id == entry_id,
            WatchlistEntry.owner_id == owner_id,
            WatchlistEntry.deleted_at.is_(None),
        )
    )


async def entry_of_board(
    session: AsyncSession, *, owner_id: uuid.UUID, ats: str, ats_board: str
) -> WatchlistEntry | None:
    """The entry that watches the board, unless it was removed."""
    return await session.scalar(
        select(WatchlistEntry).where(
            WatchlistEntry.owner_id == owner_id,
            WatchlistEntry.ats == ats,
            WatchlistEntry.ats_board == ats_board,
            WatchlistEntry.deleted_at.is_(None),
        )
    )


class NotRejected(Exception):
    """Only a company Discovery rejected can be added anyway."""


async def add_anyway(
    session: AsyncSession, *, owner_id: uuid.UUID, entry_id: int
) -> WatchlistEntry | None:
    """Watch a company Discovery rejected all the same: its next pull is ingested without the
    gate, which never checks it again; the decision stays as it was. None when there is no such
    entry, or it was removed; the caller commits. Raises `NotRejected`."""
    found = await session.scalar(
        select(WatchlistEntry)
        .where(
            WatchlistEntry.id == entry_id,
            WatchlistEntry.owner_id == owner_id,
            WatchlistEntry.deleted_at.is_(None),
        )
        .with_for_update()
    )
    if found is None:
        return None
    if found.status != "rejected_by_discovery":
        raise NotRejected
    found.status = "active"
    found.gate_waived = True
    found.consecutive_failures = 0
    found.consecutive_empty_snapshots = 0
    return found


def pulled(owner_id: uuid.UUID, ats: str | None = None) -> Select[WatchlistEntry]:
    """The entries the Pipelines pull: active ones, neither removed, rejected nor broken;
    only those on `ats` when given."""
    query = select(WatchlistEntry).where(
        WatchlistEntry.owner_id == owner_id,
        WatchlistEntry.deleted_at.is_(None),
        WatchlistEntry.status == "active",
    )
    if ats is not None:
        query = query.where(WatchlistEntry.ats == ats)
    return query.order_by(WatchlistEntry.id)


async def to_pull(
    session: AsyncSession, *, owner_id: uuid.UUID, ats: str | None = None
) -> list[WatchlistEntry]:
    """The entries `pulled` selects."""
    return list(await session.scalars(pulled(owner_id, ats)))


async def rename(session: AsyncSession, entry: WatchlistEntry, company_name: str) -> None:
    """Give the entry, and every Job Posting from its board, the user's name for the
    company; later pulls keep it. The caller commits."""
    entry.user_renamed = True
    await name_company(session, entry, company_name)


async def name_company(session: AsyncSession, entry: WatchlistEntry, company_name: str) -> None:
    """Name the company, for the entry and every Job Posting from its board. The caller
    commits."""
    entry.company_name = company_name
    await job_postings.rename_board_company(
        session,
        owner_id=entry.owner_id,
        ats=entry.ats,
        ats_board=entry.ats_board,
        company=company_name,
    )


def remove(entry: WatchlistEntry) -> None:
    """Stop watching the board, keeping the entry and the postings already stored."""
    entry.deleted_at = datetime.now(UTC)
