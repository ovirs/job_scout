"""The board pull every ATS adapter shares: read the ATS's Watchlist entries from the webapp
(Endpoint 1), pull each board through the adapter, and submit what it read as a snapshot
(Endpoint 2), or report why it read nothing (Endpoint 3). The ETL keeps nothing it pulls.

Each pull has an id made here, the same on every retry of its submission, so the webapp
counts it once. A board that fails is reported and never stops the others, whatever went
wrong reading it, and neither does a snapshot the webapp refuses for what it holds (a 409,
413 or 422): that is reported as the board's failed pull. The webapp's not answering, or any
other refusal (a refused credential, say), fails the run.

An adapter reads a board over HTTP through `get_json`, which retries a request the ATS could
not answer (see `retries`) and fails the pull on any other error answer, or on one still
unanswered after the last attempt. One the ATS answered 429 to the last time is rate
limited, which the webapp records without counting it towards a broken board. An adapter
that needs an answer of any status (such as a 404) asks through `answer`, which retries the
same way. An adapter also knows its boards' public pages, and where on one the company's logo
is, which `logos` fetches after the pulls.
"""

import logging
import re
import uuid
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Protocol

import httpx2

from job_scout_etl import retries
from job_scout_etl.webapp_api import (
    Snapshot,
    SnapshotPosting,
    WatchedBoard,
    WebappApi,
    WebappRefused,
)

log = logging.getLogger(__name__)

# How many times a request to an ATS is made before the pull fails
ATTEMPTS = 3

# A whole board, descriptions included, can take a while to arrive
_TIMEOUT = httpx2.Timeout(60.0, connect=10.0)

# How much of an ATS's error answer, or of the webapp's refusal, a failure quotes
_DETAIL_LENGTH = 300

# Who the requests to an ATS come from
USER_AGENT = "job-scout-etl"

# The webapp's refusals of one board's pull for that board's sake: it is no longer watched
# (409), its snapshot is too large (413) or holds what the webapp cannot take (422)
_REFUSED_FOR_THE_BOARD = frozenset({409, 413, 422})


class PullFailed(Exception):
    """A board could not be pulled: the message says why."""

    outcome: Literal["failed", "rate_limited"] = "failed"


class RateLimited(PullFailed):
    """The ATS put the pull off with a 429: not a failure of the board's."""

    outcome = "rate_limited"


@dataclass(frozen=True)
class PulledBoard:
    """What an adapter read from a board."""

    postings: list[SnapshotPosting]
    board_name: str | None  # the company, as the ATS names it, when it does
    complete: bool  # whether these are all the board's postings


class BoardAdapter(Protocol):
    """An ATS's Pipeline: how one board of it is read, and where its company's logo is."""

    # The ATS's name, as the webapp's known-ATS registry gives it
    ats: str

    # Whether its snapshots hold each posting's description
    includes_descriptions: bool

    async def pull(self, board: WatchedBoard) -> PulledBoard:
        """Every posting on the board. Raises `PullFailed`."""
        ...

    # The hosts the ATS keeps its companies' logos on: an image anywhere else is never asked for
    logo_hosts: re.Pattern[str]

    def page_url(self, ats_board: str) -> str:
        """The board's public page, which shows the company's logo."""
        ...

    def is_own_site(self, url: str) -> bool:
        """Whether a board's page that redirects to `url` leads to the company's own site, the
        company having no page on the ATS; not when the ATS may only be sending it elsewhere for
        now, such as to a notice that it is down."""
        ...

    def logo_urls(self, page: str) -> list[str]:
        """Where the images the board's page shows as the company's logo are, the best first;
        none when it shows none. Raises `PullFailed` for a page that is not a board's, such as
        a notice that the ATS is down, which says nothing of the logo."""
        ...


class MakeAdapter(Protocol):
    """How an ATS's adapter is made: an ATS adapter class, such as `Greenhouse`."""

    def __call__(self, http: httpx2.AsyncClient, *, retry_wait_seconds: float) -> BoardAdapter: ...


@dataclass(frozen=True)
class BoardPulls:
    """What a board-pull run did."""

    boards: int  # boards pulled
    failed: int  # of those, the ones that produced no snapshot


@asynccontextmanager
async def connect(
    *, transport: httpx2.AsyncBaseTransport | None = None
) -> AsyncIterator[httpx2.AsyncClient]:
    """The HTTP client an adapter reads boards with, over `transport` when given (in tests)."""
    async with httpx2.AsyncClient(
        timeout=_TIMEOUT, transport=transport, headers={"User-Agent": USER_AGENT}
    ) as http:
        yield http


async def run(webapp: WebappApi, adapter: BoardAdapter) -> BoardPulls:
    """Pull every watched board on the adapter's ATS, one after the other, and hand each to
    the webapp."""
    boards = await webapp.watchlist(adapter.ats)
    failed = 0
    for board in boards:
        if not await _pull(webapp, adapter, board):
            failed += 1
    log.info("Pulled %d %s boards, %d failed", len(boards), adapter.ats, failed)
    return BoardPulls(boards=len(boards), failed=failed)


async def _pull(webapp: WebappApi, adapter: BoardAdapter, board: WatchedBoard) -> bool:
    """Pull the board and hand it to the webapp. Whether it produced a snapshot."""
    pull_id = str(uuid.uuid4())
    try:
        pulled = await adapter.pull(board)
    except PullFailed as failure:
        log.warning("Pulling %s board %s failed: %s", board.ats, board.ats_board, failure)
        await _report(webapp, board, pull_id, failure.outcome, str(failure))
        return False
    except Exception as error:  # what the adapter could not read must not stop the others
        log.exception("Reading %s board %s failed", board.ats, board.ats_board)
        detail = f"{type(error).__name__}: {error}"[:_DETAIL_LENGTH]
        await _report(
            webapp, board, pull_id, "failed", f"The ETL could not read the board: {detail}"
        )
        return False
    snapshot = Snapshot(
        pull_id=pull_id,
        ats=board.ats,
        ats_board=board.ats_board,
        complete=pulled.complete,
        includes_descriptions=adapter.includes_descriptions,
        board_name=pulled.board_name,
        postings=pulled.postings,
    )
    try:
        await webapp.submit_snapshot(snapshot)
    except WebappRefused as refused:
        if refused.status_code not in _REFUSED_FOR_THE_BOARD:
            raise
        log.error("The webapp refused %s board %s: %s", board.ats, board.ats_board, refused)
        detail = str(refused.detail)[:_DETAIL_LENGTH]
        why = f"The webapp refused the snapshot ({refused.status_code}): {detail}"
        await _report(webapp, board, pull_id, "failed", why)
        return False
    return True


async def _report(
    webapp: WebappApi,
    board: WatchedBoard,
    pull_id: str,
    outcome: Literal["failed", "rate_limited"],
    error: str,
) -> None:
    """Report the pull's outcome. One the webapp refuses for the board's sake, such as for a
    board removed from the Watchlist since, is only logged."""
    try:
        await webapp.report_pull_outcome(board, pull_id=pull_id, outcome=outcome, error=error)
    except WebappRefused as refused:
        if refused.status_code not in _REFUSED_FOR_THE_BOARD:
            raise
        log.warning(
            "The webapp refused the outcome of %s board %s: %s", board.ats, board.ats_board, refused
        )


async def get_json(
    http: httpx2.AsyncClient,
    ats: str,
    url: str,
    *,
    retry_wait_seconds: float,
    params: dict[str, str] | None = None,
) -> Any:
    """The ATS's JSON answer to `GET url`. Raises `PullFailed`, or `RateLimited` when the ATS
    answered the last attempt with a 429."""
    response = await answer(
        http, ats, "GET", url, retry_wait_seconds=retry_wait_seconds, params=params
    )
    if not response.is_success:
        raise refused(ats, response)
    try:
        return response.json()
    except ValueError as error:
        raise PullFailed(f"{ats} answered with something other than JSON") from error


async def answer(
    http: httpx2.AsyncClient,
    ats: str,
    method: str,
    url: str,
    *,
    retry_wait_seconds: float,
    params: dict[str, str] | None = None,
    max_bytes: int | None = None,
) -> httpx2.Response:
    """The ATS's answer to the request, whatever its status, once retried while the ATS could
    not answer it. A redirect is an answer: it is not followed. Raises `PullFailed` when the
    ATS gave no answer, or one that could not be read, and `retries.TooLarge` when it holds over
    `max_bytes`."""
    try:
        return await retries.request(
            http,
            method,
            url,
            attempts=ATTEMPTS,
            wait_seconds=retry_wait_seconds,
            max_bytes=max_bytes,
            params=params,
        )
    except httpx2.TransportError as error:
        raise PullFailed(f"{ats} could not be reached: {type(error).__name__}") from error
    except httpx2.RequestError as error:  # an answer that could not be read: not retried
        raise PullFailed(f"{ats}'s answer could not be read: {type(error).__name__}") from error


def refused(ats: str, response: httpx2.Response) -> PullFailed:
    """The failure an error answer is: `RateLimited` for a 429."""
    try:
        detail = response.text.strip()[:_DETAIL_LENGTH]
    except ValueError:  # not in the encoding it says: its status still tells what it is
        detail = ""
    failed = RateLimited if response.status_code == 429 else PullFailed
    return failed(f"{ats} answered {response.status_code}" + (f": {detail}" if detail else ""))


def unknown_shape(ats: str, what: str) -> PullFailed:
    return PullFailed(f"{ats} answered with JSON of an unknown shape: {what}")


def first_text(values: Sequence[object]) -> str | None:
    """The first of `values` that is a text with more than spaces in it, stripped."""
    for value in values:
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def published_at(value: object) -> datetime | None:
    """A time an ATS gives in ISO 8601, with its time zone, or None when it gives no such
    time."""
    if not isinstance(value, str):
        return None
    try:
        published = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    return published if published.tzinfo is not None else None
