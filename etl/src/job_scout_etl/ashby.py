"""Ashby's Pipeline: a whole board in one request to its public job posting API,
`GET https://api.ashbyhq.com/posting-api/job-board/{name}?includeCompensation=true`,
descriptions and structured pay included. The board's job board name, as it ends the board's
`jobs.ashbyhq.com` URL (decoded and lowercased), is its `ats_board`.

Each listed job is one posting, by its `id` (or, without one, the last segment of its
`jobUrl`); a job Ashby marks unlisted (`isListed: false`) is not on the board, so one stored
before closes. Its location is its `location` and then each of its `secondaryLocations` not
already named, in order. Its way of working is Ashby's `workplaceType` alone (`isRemote` is
true for hybrid jobs too, so it is ignored): anything else is left for Extraction. Its HTML
description (`descriptionHtml`) becomes plain text, followed by a `Compensation` section when
Ashby gives the pay (see `compensation`). A job without a title or without its description
is left out, and so is never stored with less than it has; the snapshot is then not complete,
so no posting closes for it. Ashby does not name the company, so the Watchlist entry keeps
its name.

The company's logo is in the data the board's page, `https://jobs.ashbyhq.com/{name}`, is drawn
from (`window.__appData`), in its organization's `theme`: a square one
(`logoSquareImageUrl`), a wordmark (`logoWordmarkImageUrl`), both or neither.
"""

import json
import logging
import re
from typing import Any, Literal
from urllib.parse import quote, urlsplit

import httpx2

from job_scout_etl import board_pulls, compensation, plain_text, unstorable
from job_scout_etl.board_pulls import PulledBoard, PullFailed
from job_scout_etl.webapp_api import SnapshotPosting, WatchedBoard

log = logging.getLogger(__name__)

# The ATS's name in the webapp's known-ATS registry, and the one the ETL reports
ATS = "ashby"

_LABEL = "Ashby"

API = "https://api.ashbyhq.com/posting-api/job-board"

# Where a board's public page is
PAGES = "https://jobs.ashbyhq.com"

# What comes before the data a board's page is drawn from, a JSON object
_PAGE_DATA = re.compile(r"window\.__appData\s*=\s*(?=\{)")

# Ashby's way of working, by the Envelope's
_WORKPLACE_TYPES: dict[str, Literal["onsite", "remote", "hybrid"]] = {
    "OnSite": "onsite",
    "Remote": "remote",
    "Hybrid": "hybrid",
}

# A pay component's kind, as the Compensation section names it
_PAY_KINDS = {
    "Salary": "Salary",
    "EquityPercentage": "Equity",
    "EquityCashValue": "Equity",
    "Bonus": "Bonus",
    "Commission": "Commission",
}

# A pay component's interval, such as `1 YEAR` or `2 WEEK`; `NONE` and `1 TIME` have none
_INTERVAL = re.compile(r"(\d+(?:\.\d+)?) (YEAR|MONTH|WEEK|DAY|HOUR)")


class Ashby:
    ats = ATS
    includes_descriptions = True
    logo_hosts = re.compile(r"app\.ashbyhq\.com")

    def __init__(self, http: httpx2.AsyncClient, *, retry_wait_seconds: float) -> None:
        self._http = http
        self._retry_wait_seconds = retry_wait_seconds

    async def pull(self, board: WatchedBoard) -> PulledBoard:
        answer = await board_pulls.get_json(
            self._http,
            _LABEL,
            f"{API}/{quote(board.ats_board, safe='')}",
            retry_wait_seconds=self._retry_wait_seconds,
            params={"includeCompensation": "true"},
        )
        if not isinstance(answer, dict) or not isinstance(answer.get("jobs"), list):
            raise board_pulls.unknown_shape(_LABEL, "no list of jobs")
        jobs: list[Any] = answer["jobs"]
        if not all(isinstance(job, dict) for job in jobs):
            raise board_pulls.unknown_shape(_LABEL, "a job that is not an object")
        listed = [job for job in jobs if job.get("isListed") is not False]
        postings = [_posting(job) for job in listed]
        kept = [posting for posting in postings if posting is not None]
        if len(kept) < len(postings):
            log.warning(
                "Left out %d of %d jobs on Ashby board %s: they have no title or no description",
                len(postings) - len(kept),
                len(postings),
                board.ats_board,
            )
        # A job left out may be one stored already: the board is then not all there. An
        # unlisted job is not on the board at all
        return PulledBoard(postings=kept, board_name=None, complete=len(kept) == len(postings))

    def page_url(self, ats_board: str) -> str:
        return f"{PAGES}/{quote(ats_board, safe='')}"

    def is_own_site(self, url: str) -> bool:
        return False  # its boards' pages do not redirect

    def logo_urls(self, page: str) -> list[str]:
        start = _PAGE_DATA.search(page)
        if start is None:
            raise PullFailed("Ashby answered with a page that is not a board's")
        try:
            data, _ = json.JSONDecoder().raw_decode(page, start.end())
        except ValueError as error:
            raise PullFailed("Ashby answered with a page whose data is not JSON") from error
        organization = data.get("organization")
        if not isinstance(organization, dict):  # as on Ashby's page for a board it has not
            raise PullFailed("Ashby answered with a page that names no company")
        theme = organization.get("theme")
        if not isinstance(theme, dict):
            return []
        logos = [theme.get("logoSquareImageUrl"), theme.get("logoWordmarkImageUrl")]
        return [logo for logo in dict.fromkeys(logos) if isinstance(logo, str) and logo]


def _posting(job: dict[str, Any]) -> SnapshotPosting | None:
    """The job as a posting, or None when it has no title or no description. Raises
    `PullFailed` for a job of an unknown shape."""
    url = job.get("jobUrl")
    url = (url.strip() or None) if isinstance(url, str) else None
    job_id = _posting_id(job.get("id"), url)
    title = job.get("title")
    if title is not None and not isinstance(title, str):
        raise board_pulls.unknown_shape(_LABEL, f"job {job_id}'s title")
    title = unstorable.left_out_of(title or "").strip()
    if not title:
        return None
    description = job.get("descriptionHtml")
    if description is None:
        return None  # an empty description is "", never left out
    if not isinstance(description, str):
        raise board_pulls.unknown_shape(_LABEL, f"job {job_id}'s descriptionHtml")
    return SnapshotPosting(
        ats_posting_id=job_id,
        title=title,
        location_text=_location_text(job, job_id),
        workplace_type=_workplace_type(job.get("workplaceType")),
        description=compensation.appended(
            plain_text.from_html(description), _pay(job.get("compensation"))
        ),
        url=url,
        ats_published_at=board_pulls.published_at(job.get("publishedAt")),
        raw_payload=job,
    )


def _posting_id(value: object, url: str | None) -> str:
    """The job's `id`, or the last segment of its link without one."""
    if isinstance(value, str) and value.strip():
        return value.strip()
    if url is not None:
        segment = urlsplit(url).path.rstrip("/").rpartition("/")[2].strip()
        if segment:
            return segment
    raise board_pulls.unknown_shape(_LABEL, "a job without an id")


def _workplace_type(value: object) -> Literal["onsite", "remote", "hybrid"] | None:
    """The way of working Ashby gives, exactly as it spells it, or None."""
    return _WORKPLACE_TYPES.get(value) if isinstance(value, str) else None


def _location_text(job: dict[str, Any], job_id: str) -> str | None:
    """The job's location, then each secondary location not already named, in order."""
    primary = job.get("location")
    if primary is not None and not isinstance(primary, str):
        raise board_pulls.unknown_shape(_LABEL, f"job {job_id}'s location")
    secondary = job.get("secondaryLocations")
    if secondary is None:
        secondary = []
    if not isinstance(secondary, list) or not all(isinstance(s, dict) for s in secondary):
        raise board_pulls.unknown_shape(_LABEL, f"job {job_id}'s secondaryLocations")
    names: list[str] = []
    for name in [primary, *(s.get("location") for s in secondary)]:
        text = " ".join(name.split()) if isinstance(name, str) else ""
        if text and text not in names:
            names.append(text)
    return "; ".join(names) or None


def _pay(value: object) -> list[str]:
    """The job's pay, as the Compensation section's lines: each pay zone's when there are
    several, else Ashby's summary of it. Pay of a shape Ashby does not document is left out,
    and fails nothing: it stays in the raw payload."""
    if not isinstance(value, dict):
        return []
    tiers = value.get("compensationTiers")
    tiers = [tier for tier in tiers if isinstance(tier, dict)] if isinstance(tiers, list) else []
    zones = [(tier, pay) for tier in tiers if (pay := _tier_pay(tier))]
    if len(zones) > 1:
        return [_titled(tier, pay) for tier, pay in zones]
    summary = value.get("compensationTierSummary")
    if isinstance(summary, str) and summary.strip():
        return [summary]
    # The one zone, without the name it needs only beside others
    return [pay for _, pay in zones]


def _tier_pay(tier: dict[str, Any]) -> str:
    """One pay zone's pay, such as `$81K – $87K • 0.5% – 1.75%`, or "" when it gives none."""
    summary = tier.get("tierSummary")
    if isinstance(summary, str) and summary.strip():
        return summary.strip()
    components = tier.get("components")
    parts = [
        _component(component)
        for component in (components if isinstance(components, list) else [])
        if isinstance(component, dict)
    ]
    return " • ".join(part for part in parts if part)


def _titled(tier: dict[str, Any], pay: str) -> str:
    """A pay zone's pay after its name, such as `Zone A: $81K – $87K`, when it has one."""
    title = tier.get("title")
    return f"{title.strip()}: {pay}" if isinstance(title, str) and title.strip() else pay


def _component(component: dict[str, Any]) -> str | None:
    """One part of a pay zone, such as `Salary: USD 81,000 – 87,000 per year`: Ashby's own
    summary of it when it gives one."""
    summary = component.get("summary")
    if isinstance(summary, str) and summary.strip():
        return summary.strip()
    kind = component.get("compensationType")
    label = _PAY_KINDS.get(kind, kind) if isinstance(kind, str) and kind.strip() else None
    currency = component.get("currencyCode")
    interval = component.get("interval")
    # A share of the company is a percentage of it, granted once, in no currency
    percent = kind == "EquityPercentage"
    amounts = compensation.pay_range(
        component.get("minValue"),
        component.get("maxValue"),
        currency=currency if isinstance(currency, str) and not percent else None,
        per=_per(interval) if isinstance(interval, str) and not percent else None,
    )
    if amounts is not None and percent:
        amounts = f"{amounts}%"
    if label and amounts:
        return f"{label}: {amounts}"
    return label or amounts


def _per(interval: str) -> str | None:
    """An interval as words, such as `year` or `2 weeks`; None for a one-time payment."""
    match = _INTERVAL.fullmatch(interval.strip().upper())
    if match is None:
        return None
    count, unit = match.groups()
    return unit.lower() if float(count) == 1 else f"{count} {unit.lower()}s"
