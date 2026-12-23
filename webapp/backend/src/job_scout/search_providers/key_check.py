"""Checks a Search Provider's key with one real search request, the only way either Search
Provider offers. The request counts as use on the owner's plan, and toward its Monthly Cap,
whenever the Search Provider answered it, refusing the key or not.

This is the one search the webapp makes: the ETL runs every Search (ADR 0001).
"""

from dataclasses import dataclass
from typing import assert_never

import httpx2

from job_scout.search_providers.models import SearchProvider

SEARCH_PROVIDER_NAMES: dict[SearchProvider, str] = {"serper": "Serper", "brave": "Brave"}

# What the check searches for
_QUERY = "software engineer jobs"

# The user is waiting: a Search Provider that takes longer has failed to answer
_TIMEOUT = httpx2.Timeout(20.0, connect=10.0)

# How much of a Search Provider's error answer a reason quotes
_REASON_LENGTH = 300


@dataclass(frozen=True)
class Checked:
    """How a key's check went."""

    # Why the key cannot be used, as shown to the user and without the key itself; None when
    # the Search Provider answered a search with it
    problem: str | None
    answered: bool  # whether the Search Provider answered the request, which then counts


async def check(
    search_provider: SearchProvider,
    api_key: str,
    *,
    transport: httpx2.AsyncBaseTransport | None = None,
) -> Checked:
    """Check the key with one search. The request goes over `transport` when given (in
    tests), and is never retried."""
    name = SEARCH_PROVIDER_NAMES[search_provider]
    if not all("!" <= character <= "~" for character in api_key):
        # No request header could carry it, so none is made
        return Checked(f"This is not a {name} key: it holds spaces or characters no key has", False)
    try:
        async with httpx2.AsyncClient(timeout=_TIMEOUT, transport=transport) as http:
            response = await http.send(_search(http, search_provider, api_key), stream=True)
            # Answered from its headers on, so one that then breaks off counts too
            try:
                await response.aread()
            except httpx2.RequestError as error:
                return Checked(
                    f"{name} could not check the key, try again later: its answer broke off"
                    f" ({type(error).__name__})",
                    True,
                )
            finally:
                await response.aclose()
    except httpx2.RequestError as error:
        return Checked(
            f"{name} could not be reached to check the key: {type(error).__name__}", False
        )
    if response.is_success:
        return Checked(None, True)
    reason = _reason(response).replace(api_key, "[key]").strip()[:_REASON_LENGTH]
    reason = reason or f"it answered {response.status_code}"
    if response.status_code == 429 or response.status_code >= 500:
        return Checked(f"{name} could not check the key, try again later: {reason}", True)
    return Checked(f"{name} refused the key: {reason}", True)


def _search(
    http: httpx2.AsyncClient, search_provider: SearchProvider, api_key: str
) -> httpx2.Request:
    match search_provider:
        case "serper":
            return http.build_request(
                "POST",
                "https://google.serper.dev/search",
                headers={"X-API-KEY": api_key},
                json={"q": _QUERY},
            )
        case "brave":
            return http.build_request(
                "GET",
                "https://api.search.brave.com/res/v1/web/search",
                headers={"X-Subscription-Token": api_key, "Accept": "application/json"},
                params={"q": _QUERY, "count": 1},
            )
        case _:
            assert_never(search_provider)


def _reason(response: httpx2.Response) -> str:
    """The Search Provider's own words for the error: Serper's `message` or Brave's
    `error.detail`, else its whole answer."""
    try:
        body = response.json()
    except ValueError:
        return response.text
    if isinstance(body, dict):
        error = body.get("error")
        detail = error.get("detail") if isinstance(error, dict) else None
        for words in (body.get("message"), detail):
            if isinstance(words, str):
                return words
    return response.text
