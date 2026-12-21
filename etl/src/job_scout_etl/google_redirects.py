"""Google's redirect links, which Serper may give instead of a result's own
(`https://www.google.com/goto?url=...`). What such a link leads to cannot be read from it, so
Google is asked: it answers 302 with the real link, which is taken from the answer and never
fetched itself.
"""

import asyncio
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx2

from job_scout_etl import retries

# How many times Google is asked for one link before it counts as unresolved
ATTEMPTS = 3

# How many links are resolved at a time
AT_ONCE = 4

# Google answers a redirect at once, or not at all
_TIMEOUT = httpx2.Timeout(10.0)

# Matched as text, so a redirect too malformed to parse is still known for one
_REDIRECT = re.compile(r"https?://(www\.)?google\.com/goto([?#]|$)", re.IGNORECASE)


@dataclass(frozen=True)
class Resolved:
    """What asking Google for some redirects came to."""

    links: dict[str, str]  # the link each resolved redirect leads to
    unresolved: Counter[str]  # how many redirects did not resolve, by why

    @property
    def reasons(self) -> str:
        """Why redirects did not resolve, most common first: `Google answered 429 (3)`."""
        return ", ".join(f"{why} ({count})" for why, count in self.unresolved.most_common())


class _Unresolved(Exception):
    """A redirect did not resolve: the message says why."""


def is_redirect(link: str) -> bool:
    return _REDIRECT.match(link.strip()) is not None


async def resolve(
    http: httpx2.AsyncClient, redirects: Iterable[str], *, retry_wait_seconds: float
) -> Resolved:
    """Ask Google where each of `redirects` leads, a few at a time and each once. One that
    cannot be resolved is counted, and never raises."""
    slots = asyncio.Semaphore(AT_ONCE)

    async def one(redirect: str) -> str | _Unresolved:
        async with slots:
            try:
                return await _target(http, redirect.strip(), retry_wait_seconds)
            except _Unresolved as unresolved:
                return unresolved

    distinct = list(dict.fromkeys(redirects))
    outcomes = await asyncio.gather(*(one(redirect) for redirect in distinct))
    links: dict[str, str] = {}
    unresolved: Counter[str] = Counter()
    for redirect, outcome in zip(distinct, outcomes, strict=True):
        if isinstance(outcome, str):
            links[redirect] = outcome
        else:
            unresolved[str(outcome)] += 1
    return Resolved(links=links, unresolved=unresolved)


async def _target(http: httpx2.AsyncClient, redirect: str, retry_wait_seconds: float) -> str:
    """The link `redirect` leads to. Raises `_Unresolved`."""
    try:
        answer = await retries.request(
            http,
            "GET",
            redirect,
            attempts=ATTEMPTS,
            wait_seconds=retry_wait_seconds,
            timeout=_TIMEOUT,
            follow_redirects=False,
        )
    except (httpx2.InvalidURL, UnicodeError) as error:
        raise _Unresolved("malformed link") from error
    except httpx2.RequestError as error:
        raise _Unresolved(f"Google could not be reached: {type(error).__name__}") from error
    if not answer.is_redirect:
        raise _Unresolved(f"Google answered {answer.status_code}")
    location = answer.headers.get("Location", "").strip()
    if not _is_real_link(location):
        raise _Unresolved("Google did not give the real link")
    return location


def _is_real_link(location: str) -> bool:
    """Whether Google's answer leads to the result. When Google suspects a robot, it leads to
    a page of its own instead."""
    try:
        parts = urlsplit(location)
        _ = parts.port  # raises when the port is not one
    except ValueError:
        return False
    host = parts.hostname or ""
    on_google = host == "google.com" or host.endswith(".google.com")
    return parts.scheme in ("http", "https") and bool(host) and not on_google
