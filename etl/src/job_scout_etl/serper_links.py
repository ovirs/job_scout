"""Google's links, which Serper may give instead of a result's own
(`https://www.google.com/goto?url=...`). What such a link leads to cannot be read from it, and
Google answers a robot that asks with a check, so it is never asked. Serper's `/resolve`
endpoint is: it takes results as a search returned them and answers the same results, the
links it could resolve replaced, at no cost in credits. It is slow and resolves only some at a
time, saying in `retryAfter` how many seconds to leave before asking for the rest.

A link it does not resolve in time can still name its board, which is all Discovery needs on
an ATS the ETL pulls: Serper shows where a result is on its site (`displayedLink`), such as
`https://job-boards.greenhouse.io › acme › jobs`.
"""

import asyncio
import json
import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from itertools import batched
from typing import Any
from urllib.parse import quote, unquote, urlsplit

import httpx2
from pydantic import SecretStr

from job_scout_etl import unstorable
from job_scout_etl.clock import Clock
from job_scout_etl.retries import RETRIED_STATUSES

log = logging.getLogger(__name__)

URL = "https://google.serper.dev/resolve"

# The most results in one call: more were never tried
MOST_AT_ONCE = 30

# A call still unanswered after this long has failed: they were seen to take up to 24 seconds
_CALL_SECONDS = 60.0

# How long to leave before asking again when Serper does not say, as when a call failed
_WAIT_SECONDS = 30.0

# The shortest wait before asking again, whatever Serper says
_LEAST_WAIT_SECONDS = 5.0

# Matched as text, so a link too malformed to parse is still known for one of Google's
_GOOGLE_LINK = re.compile(r"\s*https?://(www\.)?google\.com/goto([?#]|\s*$)", re.IGNORECASE)

# The search hosts of the ATSs the ETL pulls, on which a URL's first part names the board
_BOARD_HOSTS = frozenset(
    {"job-boards.greenhouse.io", "boards.greenhouse.io", "jobs.ashbyhq.com", "jobs.lever.co"}
)

# What may stand in the board's place without being one
_NOT_A_BOARD = frozenset({"jobs", "embed", "apply"})


def is_google_link(link: str) -> bool:
    """Whether the link is one of Google's, to be resolved. One holding a character that
    cannot be stored is not: like any such link, it is Discovery's to leave out."""
    return _GOOGLE_LINK.match(link) is not None and not unstorable.is_in(link)


def board_url(displayed_link: object) -> str | None:
    """The URL of the board a result's `displayedLink` names, on a search host of an ATS the
    ETL pulls, or None when it names none for sure: Google cuts some short with dots."""
    if not isinstance(displayed_link, str):
        return None
    site, *path = (part.strip() for part in displayed_link.split("›"))
    host = site.lower().removeprefix("https://").removeprefix("http://")
    # Decoded before it is judged, so that no escape hides what is not a board
    board = unquote(path[0]).strip() if path else ""
    if (
        host not in _BOARD_HOSTS
        or not board
        or board.lower() in _NOT_A_BOARD
        or "..." in board
        or "…" in board
        or unstorable.is_in(board)
    ):
        return None
    return f"https://{host}/{quote(board, safe='')}"


async def resolve(
    http: httpx2.AsyncClient,
    api_key: SecretStr,
    items: Mapping[str, dict[str, Any]],
    *,
    limit_seconds: float,
    clock: Clock,
    run: str,
) -> dict[str, str]:
    """The real link of each Google link in `items` (each with its result, as the search
    returned it) that Serper resolves within `limit_seconds`, asking again for those it left.
    Never raises: a call that fails is logged, under the name of the `run`, and resolves
    nothing."""
    deadline = clock.now() + limit_seconds
    resolved: dict[str, str] = {}

    async def settle(left: dict[str, dict[str, Any]]) -> None:
        while (time_left := deadline - clock.now()) > 0:
            answer = await _ask(http, api_key, left, min(time_left, _CALL_SECONDS))
            if answer.failure is not None:
                log.warning("%s: Serper resolved no links: %s", run, answer.failure)
            if answer.credits_spent is not None:
                log.warning(
                    "%s: Serper took credits to resolve links, which it did not before: %s",
                    run,
                    answer.credits_spent,
                )
            resolved.update(answer.links)
            left = {link: item for link, item in left.items() if link not in answer.links}
            wait = max(answer.wait_seconds, _LEAST_WAIT_SECONDS)
            if not left or answer.refused or wait >= deadline - clock.now():
                return
            await clock.sleep(wait)

    await asyncio.gather(*(settle(dict(some)) for some in batched(items.items(), MOST_AT_ONCE)))
    return resolved


@dataclass(frozen=True)
class _Answer:
    """What one call to `/resolve` came to."""

    links: dict[str, str] = field(default_factory=dict)  # the real links, by Google's
    wait_seconds: float = _WAIT_SECONDS  # to leave before asking for the rest
    credits_spent: float | None = None  # when it took any
    failure: str | None = None  # why it resolved nothing: never quotes the answer, or the key
    refused: bool = False  # whether asking again cannot help


async def _ask(
    http: httpx2.AsyncClient,
    api_key: SecretStr,
    items: Mapping[str, dict[str, Any]],
    timeout_seconds: float,
) -> _Answer:
    # Written as ASCII, which can hold the half of an emoji a title or snippet was cut in
    body = json.dumps({"organic": list(items.values())}).encode()
    try:
        async with asyncio.timeout(timeout_seconds):  # for the whole call, unlike httpx2's own
            response = await http.post(
                URL,
                content=body,
                headers={
                    "X-API-KEY": api_key.get_secret_value(),
                    "Content-Type": "application/json",
                },
                timeout=httpx2.Timeout(timeout_seconds, connect=10.0),
            )
    except TimeoutError:
        return _Answer(failure=f"no answer in {timeout_seconds:.0f} seconds")
    except httpx2.RequestError as error:
        return _Answer(failure=type(error).__name__)
    try:
        answer = response.json()
    except ValueError:
        answer = None
    said = answer if isinstance(answer, dict) else {}
    wait_seconds = _number(said.get("retryAfter"), _WAIT_SECONDS)
    credits_spent = _number(said.get("credits"), 0) or None

    def failed(why: str, *, refused: bool = False) -> _Answer:
        return _Answer({}, wait_seconds, credits_spent, why, refused)

    if not response.is_success:
        status = response.status_code
        return failed(f"it answered {status}", refused=status not in RETRIED_STATUSES)
    organic = said.get("organic")
    if not isinstance(organic, list) or not all(isinstance(item, dict) for item in organic):
        return failed("it answered with something of an unknown shape")
    if len(organic) != len(items):
        return failed(f"it answered with {len(organic)} results for {len(items)}")
    links = {
        google_link: item["link"].strip()
        for google_link, item in zip(items, organic, strict=True)
        if _is_real(item.get("link"))
    }
    return _Answer(links, wait_seconds, credits_spent)


def _number(value: object, otherwise: float) -> float:
    """A number of 0 or more from Serper's answer, or `otherwise` when it is not one."""
    if isinstance(value, int | float) and not isinstance(value, bool) and value >= 0:
        return value
    return otherwise


def _is_real(link: object) -> bool:
    """Whether a link in Serper's answer is a result's own, and not still one of Google's."""
    if not isinstance(link, str):
        return False
    try:
        parts = urlsplit(link.strip())
        _ = parts.port  # raises when the port is not one
    except ValueError:
        return False
    host = parts.hostname or ""
    on_google = host == "google.com" or host.endswith(".google.com")
    return parts.scheme in ("http", "https") and bool(host) and not on_google
