"""Greenhouse's Pipeline: a whole board in one request to its public Job Board API,
`GET https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true`, descriptions
included. The board's token is its `ats_board`, however the user or Discovery found it: on
`job-boards.greenhouse.io`, on `boards.greenhouse.io`, or embedded (`?for={token}`).

Each job is one posting, by its `id`, even when several share an `internal_job_id` (one job
posted more than once) or have none (a prospect post). Its HTML description (`content`),
which Greenhouse sends entity-escaped, becomes plain text. Greenhouse says nothing of the way
of working, so `workplace_type` is left for Extraction. A job without a title or without its
description is left out, and so is never stored with less than it has; the snapshot is then
not complete, so no posting closes for it, nor when the board lists fewer jobs than its own
count (`meta.total`). The board's name for the company is
its jobs' `company_name`; only for a board never pulled yet whose jobs give none is the
board itself asked (`GET /v1/boards/{token}`), and failing to get it fails nothing.
"""

import html
import logging
from datetime import datetime
from typing import Any
from urllib.parse import quote

import httpx2

from job_scout_etl import board_pulls, plain_text, unstorable
from job_scout_etl.board_pulls import PulledBoard, PullFailed
from job_scout_etl.webapp_api import SnapshotPosting, WatchedBoard

log = logging.getLogger(__name__)

# The ATS's name in the webapp's known-ATS registry, and the one the ETL reports
ATS = "greenhouse"

_LABEL = "Greenhouse"

API = "https://boards-api.greenhouse.io/v1/boards"


class Greenhouse:
    ats = ATS
    includes_descriptions = True

    def __init__(self, http: httpx2.AsyncClient, *, retry_wait_seconds: float) -> None:
        self._http = http
        self._retry_wait_seconds = retry_wait_seconds

    async def pull(self, board: WatchedBoard) -> PulledBoard:
        answer = await self._get(f"/{quote(board.ats_board, safe='')}/jobs", content="true")
        if not isinstance(answer, dict) or not isinstance(answer.get("jobs"), list):
            raise board_pulls.unknown_shape(_LABEL, "no list of jobs")
        jobs: list[Any] = answer["jobs"]
        if not all(isinstance(job, dict) for job in jobs):
            raise board_pulls.unknown_shape(_LABEL, "a job that is not an object")
        postings = [_posting(job) for job in jobs]
        kept = [posting for posting in postings if posting is not None]
        if len(kept) < len(postings):
            log.warning(
                "Left out %d of %d jobs on Greenhouse board %s: they have no title or no"
                " description",
                len(postings) - len(kept),
                len(postings),
                board.ats_board,
            )
        board_name = board_pulls.first_text([job.get("company_name") for job in jobs])
        if board_name is None and not board.verified:
            board_name = await self._board_name(board)
        # A job left out may be one stored already: the board is then not all there
        complete = len(kept) == len(jobs) and not _counts_more(answer.get("meta"), len(jobs))
        return PulledBoard(postings=kept, board_name=board_name, complete=complete)

    async def _board_name(self, board: WatchedBoard) -> str | None:
        """The board's own name for the company, or None when Greenhouse gives none."""
        try:
            answer = await self._get(f"/{quote(board.ats_board, safe='')}")
        except PullFailed as failure:
            log.warning("Greenhouse board %s gave no name: %s", board.ats_board, failure)
            return None
        return board_pulls.first_text([answer.get("name")]) if isinstance(answer, dict) else None

    async def _get(self, path: str, **params: str) -> Any:
        return await board_pulls.get_json(
            self._http,
            _LABEL,
            API + path,
            retry_wait_seconds=self._retry_wait_seconds,
            params=params or None,
        )


def _counts_more(meta: object, listed: int) -> bool:
    """Whether the board counts more jobs than it listed."""
    total = meta.get("total") if isinstance(meta, dict) else None
    return isinstance(total, int) and not isinstance(total, bool) and total > listed


def _posting(job: dict[str, Any]) -> SnapshotPosting | None:
    """The job as a posting, or None when it has no title or no description. Raises
    `PullFailed` for a job of an unknown shape."""
    job_id = job.get("id")
    if isinstance(job_id, bool) or not isinstance(job_id, int | str) or not str(job_id).strip():
        raise board_pulls.unknown_shape(_LABEL, "a job without an id")
    title = job.get("title")
    if title is not None and not isinstance(title, str):
        raise board_pulls.unknown_shape(_LABEL, f"job {job_id}'s title")
    title = unstorable.left_out_of(title or "").strip()
    if not title:
        return None
    location = job.get("location")
    if location is not None and not isinstance(location, dict):
        raise board_pulls.unknown_shape(_LABEL, f"job {job_id}'s location")
    content = job.get("content")
    if content is None:
        return None  # an empty description is "", never left out
    if not isinstance(content, str):
        raise board_pulls.unknown_shape(_LABEL, f"job {job_id}'s content")
    url = job.get("absolute_url")
    return SnapshotPosting(
        ats_posting_id=str(job_id).strip(),
        title=title,
        location_text=board_pulls.first_text([(location or {}).get("name")]),
        workplace_type=None,
        # The HTML is sent entity-escaped (`&lt;p&gt;`): unescaped, it is HTML again
        description=plain_text.from_html(html.unescape(content)),
        url=(url.strip() or None) if isinstance(url, str) else None,
        ats_published_at=_published_at(job.get("first_published")),
        raw_payload=job,
    )


def _published_at(value: object) -> datetime | None:
    """When the job was first published, with its time zone, or None when Greenhouse gives
    no such time."""
    if not isinstance(value, str):
        return None
    try:
        published = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    return published if published.tzinfo is not None else None
