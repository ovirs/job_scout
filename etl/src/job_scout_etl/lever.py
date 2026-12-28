"""Lever's Pipeline: a whole site in one request to its public postings API,
`GET https://api.lever.co/v0/postings/{site}?mode=json`, descriptions and structured pay
included. The site, as it follows `jobs.lever.co/` in the site's URL (lowercased), is its
`ats_board`.

Each posting is one posting, by its `id`. Its location is every one of its
`categories.allLocations`, each named once, in order; without those, its
`categories.location`; without that, its `country`. Its way of working is Lever's
`workplaceType` alone, as Lever spells it: anything else (`unspecified`, say) is left for
Extraction. Its description is its `opening`, its `descriptionBody`, each of its `lists` (a
heading, then its items) and its `additional`, as plain text, followed by a `Compensation`
section when Lever gives the pay (`salaryRange`, `salaryDescription`; see `compensation`). A
posting without a title, or without any of its description, is left out, and so is never
stored with less than it has; the snapshot is then not complete, so no posting closes for it.
Lever does not name the company, so the Watchlist entry keeps its name.

Lever's API lists no postings (`200 []`) both for a site that has none and for a site it no
longer has. So a site that lists none is checked on Lever's job site,
`https://jobs.lever.co/{site}`, with a `HEAD` (or a `GET`, when the `HEAD` tells neither): a
404 there fails the pull, so the board's postings stay open and its failures count towards a
broken board; a 200 submits the empty snapshot as complete. Any other answer, a redirect
included, confirms neither, and fails the pull too: an empty complete snapshot is sent only
for a site Lever shows.

The company's logo is on that job site: the image in the header's link of class
`main-header-logo`; without it, the `og:image`, which is a banner made for sharing.
"""

import html
import logging
import math
import re
from datetime import UTC, datetime
from typing import Any, Literal
from urllib.parse import quote

import httpx2

from job_scout_etl import board_pulls, compensation, logo_images, plain_text, unstorable
from job_scout_etl.board_pulls import PulledBoard, PullFailed, RateLimited
from job_scout_etl.webapp_api import SnapshotPosting, WatchedBoard

log = logging.getLogger(__name__)

# The ATS's name in the webapp's known-ATS registry, and the one the ETL reports
ATS = "lever"

_LABEL = "Lever"

API = "https://api.lever.co/v0/postings"

# Lever's job site, where a site it has shows its postings
SITE = "https://jobs.lever.co"

# What is on every site's page there, whatever it shows
_SITE_PAGE = 'class="main-header'

# Lever's way of working, by the Envelope's
_WORKPLACE_TYPES: dict[str, Literal["onsite", "remote", "hybrid"]] = {
    "onsite": "onsite",
    "on-site": "onsite",
    "remote": "remote",
    "hybrid": "hybrid",
}

# A salary range's interval, as the Compensation section words it after `per`
_INTERVALS = {
    "per-year-salary": "year",
    "per-month-salary": "month",
    "per-week-salary": "week",
    "per-day-wage": "day",
    "per-hour-wage": "hour",
}

# The interval of pay given once, as the Compensation section words it after the amount
_ONE_TIME = "one-time"

# What the job site's answer says of a site: Lever shows it, or has no such site
_FOUND, _GONE = 200, 404


class Lever:
    ats = ATS
    includes_descriptions = True
    logo_hosts = re.compile(r"lever-client-logos\.s3([.-][a-z]{2}-[a-z]+-\d)?\.amazonaws\.com")

    def __init__(self, http: httpx2.AsyncClient, *, retry_wait_seconds: float) -> None:
        self._http = http
        self._retry_wait_seconds = retry_wait_seconds

    def page_url(self, ats_board: str) -> str:
        return f"{SITE}/{quote(ats_board, safe='')}"

    def is_own_site(self, url: str) -> bool:
        return False  # its boards' pages do not redirect

    def logo_urls(self, page: str) -> list[str]:
        if _SITE_PAGE not in page:
            raise PullFailed("Lever answered with a page that is not a site's")
        return logo_images.urls(page, "main-header-logo")

    async def pull(self, board: WatchedBoard) -> PulledBoard:
        site = quote(board.ats_board, safe="")
        answer = await board_pulls.get_json(
            self._http,
            _LABEL,
            f"{API}/{site}",
            retry_wait_seconds=self._retry_wait_seconds,
            params={"mode": "json"},
        )
        if not isinstance(answer, list):
            raise board_pulls.unknown_shape(_LABEL, "no list of postings")
        jobs: list[Any] = answer
        if not all(isinstance(job, dict) for job in jobs):
            raise board_pulls.unknown_shape(_LABEL, "a posting that is not an object")
        if not jobs:
            await self._check_site(board.ats_board, self.page_url(board.ats_board))
            return PulledBoard(postings=[], board_name=None, complete=True)
        postings = [_posting(job) for job in jobs]
        kept = [posting for posting in postings if posting is not None]
        if len(kept) < len(postings):
            log.warning(
                "Left out %d of %d postings on Lever site %s: they have no title or no description",
                len(postings) - len(kept),
                len(postings),
                board.ats_board,
            )
        # A posting left out may be one stored already: the site is then not all there
        return PulledBoard(postings=kept, board_name=None, complete=len(kept) == len(postings))

    async def _check_site(self, site: str, url: str) -> None:
        """Make sure Lever still has the site that lists no postings, on its job site: by a
        `HEAD`, or a `GET` when the `HEAD` tells neither. Raises `PullFailed` when Lever has no
        such site, or when its job site does not say."""
        try:
            status: int | None = (await self._answer("HEAD", url)).status_code
        except PullFailed:
            status = None  # unanswered: the GET may be
        if status not in (_FOUND, _GONE):
            status = (await self._answer("GET", url)).status_code
        if status == _FOUND:
            return
        listed = f"Lever lists no postings for {site}, and its job site {url} answered {status}"
        if status == _GONE:
            raise PullFailed(f"{listed}: the site is gone")
        failed = RateLimited if status == 429 else PullFailed
        raise failed(f"{listed} when checked")

    async def _answer(self, method: str, url: str) -> httpx2.Response:
        return await board_pulls.answer(
            self._http, _LABEL, method, url, retry_wait_seconds=self._retry_wait_seconds
        )


def _posting(job: dict[str, Any]) -> SnapshotPosting | None:
    """The posting, or None when it has no title or no description. Raises `PullFailed` for
    a posting of an unknown shape."""
    job_id = job.get("id")
    if not isinstance(job_id, str) or not job_id.strip():
        raise board_pulls.unknown_shape(_LABEL, "a posting without an id")
    job_id = job_id.strip()
    title = _text(job, "text", job_id)
    title = unstorable.left_out_of(title or "").strip()
    if not title:
        return None
    description = _description_html(job, job_id)
    if description is None:
        return None
    url = job.get("hostedUrl")
    return SnapshotPosting(
        ats_posting_id=job_id,
        title=title,
        location_text=_location_text(job, job_id),
        workplace_type=_workplace_type(job.get("workplaceType")),
        description=compensation.appended(plain_text.from_html(description), _pay(job)),
        url=(url.strip() or None) if isinstance(url, str) else None,
        ats_published_at=_created_at(job.get("createdAt")),
        raw_payload=job,
    )


def _text(job: dict[str, Any], field: str, job_id: str) -> str | None:
    """The posting's text field, or None without it. Raises `PullFailed` when it is not
    text."""
    value = job.get(field)
    if value is not None and not isinstance(value, str):
        raise board_pulls.unknown_shape(_LABEL, f"posting {job_id}'s {field}")
    return value


def _description_html(job: dict[str, Any], job_id: str) -> str | None:
    """The posting's whole description as one HTML document: its opening, its body, each of
    its lists (a heading, then its items) and its closing, each a block of its own. None when
    Lever gives none of it; an empty description is "", never left out."""
    opening = _text(job, "opening", job_id)
    body = _text(job, "descriptionBody", job_id)
    additional = _text(job, "additional", job_id)
    lists = job.get("lists")
    if lists is not None and (
        not isinstance(lists, list) or not all(isinstance(item, dict) for item in lists)
    ):
        raise board_pulls.unknown_shape(_LABEL, f"posting {job_id}'s lists")
    if opening is None and body is None and lists is None and additional is None:
        return None
    blocks = [opening, body, *(_list_html(item, job_id) for item in lists or []), additional]
    return "".join(f"<div>{block}</div>" for block in blocks if block)


def _list_html(item: dict[str, Any], job_id: str) -> str:
    """One of the posting's lists, such as `Requirements`: its heading, then its items
    (Lever gives the `<li>`s alone)."""
    heading = item.get("text")
    content = item.get("content")
    if heading is not None and not isinstance(heading, str):
        raise board_pulls.unknown_shape(_LABEL, f"posting {job_id}'s list heading")
    if content is not None and not isinstance(content, str):
        raise board_pulls.unknown_shape(_LABEL, f"posting {job_id}'s list content")
    parts = []
    if heading and heading.strip():
        parts.append(f"<h3>{html.escape(heading.strip())}</h3>")
    if content and content.strip():
        listed = content.lstrip()[:3].lower() in ("<ul", "<ol")
        parts.append(content if listed else f"<ul>{content}</ul>")
    return "".join(parts)


def _workplace_type(value: object) -> Literal["onsite", "remote", "hybrid"] | None:
    """The way of working Lever gives, exactly as it spells it, or None."""
    return _WORKPLACE_TYPES.get(value) if isinstance(value, str) else None


def _location_text(job: dict[str, Any], job_id: str) -> str | None:
    """Every location of the posting, each named once, in order; else its location; else its
    country."""
    categories = job.get("categories")
    if categories is None:
        categories = {}
    if not isinstance(categories, dict):
        raise board_pulls.unknown_shape(_LABEL, f"posting {job_id}'s categories")
    every = categories.get("allLocations")
    if every is None:
        every = []
    if not isinstance(every, list) or not all(isinstance(name, str) for name in every):
        raise board_pulls.unknown_shape(_LABEL, f"posting {job_id}'s allLocations")
    location = _text(categories, "location", job_id)
    country = _text(job, "country", job_id)
    names: list[str] = []
    for name in every:
        text = " ".join(name.split())
        if text and text not in names:
            names.append(text)
    return "; ".join(names) or board_pulls.first_text([location, country])


def _created_at(value: object) -> datetime | None:
    """When the posting was created, from Lever's milliseconds since the epoch, or None when
    Lever gives no such time."""
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        return None
    try:
        return datetime.fromtimestamp(value / 1000, tz=UTC)
    except (OverflowError, OSError, ValueError):
        return None


def _pay(job: dict[str, Any]) -> list[str]:
    """The posting's pay, as the Compensation section's lines: its salary range, then Lever's
    words on it. Pay of a shape Lever does not document is left out, and fails nothing: it
    stays in the raw payload."""
    lines: list[str] = []
    salary = job.get("salaryRange")
    if isinstance(salary, dict):
        currency = salary.get("currency")
        interval = salary.get("interval")
        amounts = compensation.pay_range(
            salary.get("min"),
            salary.get("max"),
            currency=currency if isinstance(currency, str) else None,
            per=_INTERVALS.get(interval) if isinstance(interval, str) else None,
        )
        if amounts is not None:
            lines.append(f"{amounts} {_ONE_TIME}" if interval == _ONE_TIME else amounts)
    described = job.get("salaryDescription")
    if isinstance(described, str):
        lines.append(plain_text.from_html(described))
    return lines
