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

The company's logo is on the board's page, `https://job-boards.greenhouse.io/{token}`: the image
of class `logo`, or in the link of that class, by the board's layout; the same one is the
`og:image`. A company that embeds the board in its own site has that page redirect there.
"""

import html
import logging
import re
from typing import Any
from urllib.parse import quote, urlsplit

import httpx2

from job_scout_etl import board_pulls, logo_images, plain_text, unstorable
from job_scout_etl.board_pulls import PulledBoard, PullFailed
from job_scout_etl.webapp_api import SnapshotPosting, WatchedBoard

log = logging.getLogger(__name__)

# The ATS's name in the webapp's known-ATS registry, and the one the ETL reports
ATS = "greenhouse"

_LABEL = "Greenhouse"

API = "https://boards-api.greenhouse.io/v1/boards"

# Where a board's public page is
PAGES = "https://job-boards.greenhouse.io"

# What is on every board's page, whatever it shows
_BOARD_PAGE = '"boardConfiguration"'


class Greenhouse:
    ats = ATS
    includes_descriptions = True
    logo_hosts = re.compile(r"(s\d+-)?recruiting\.cdn\.greenhouse\.io")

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

    def page_url(self, ats_board: str) -> str:
        return f"{PAGES}/{quote(ats_board, safe='')}"

    def is_own_site(self, url: str) -> bool:
        """A company can embed its board in its own site, and have its page here lead there."""
        host = urlsplit(url).hostname
        return host is not None and not f".{host}".endswith(".greenhouse.io")

    def logo_urls(self, page: str) -> list[str]:
        if _BOARD_PAGE not in page:
            raise PullFailed("Greenhouse answered with a page that is not a board's")
        return logo_images.urls(page, "logo")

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
        ats_published_at=board_pulls.published_at(job.get("first_published")),
        raw_payload=job,
    )
