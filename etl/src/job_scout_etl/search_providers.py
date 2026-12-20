"""The search providers Discovery runs its Searches on, behind one interface: Serper, the
default, and Brave, a second source. Each runs whenever its key is configured.

A provider reads up to about 60 ranked results for a query, page by page, with no
freshness filter. It keeps a result's title only where its terms allow storing it: Serper's
results carry their title, Brave's are URLs only. Neither keeps a snippet.

Every request is retried when the provider could not answer it (see `retries`); any other
error answer, or one still unanswered after the last attempt, fails the query as
`SearchFailed`.
"""

import asyncio
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Protocol

import httpx2
from pydantic import SecretStr

from job_scout_etl import retries
from job_scout_etl.config import EtlSettings

# How many times a request is made before the query fails
ATTEMPTS = 3

# A provider that takes longer than this to answer a page has failed to answer it
_TIMEOUT = httpx2.Timeout(30.0, connect=10.0)

# How much of a provider's error answer a failure quotes
_DETAIL_LENGTH = 300


@dataclass(frozen=True)
class SearchResult:
    """One search result: its URL, and its title when the provider's terms let it be kept."""

    url: str
    title: str | None


class SearchFailed(Exception):
    """A provider failed to answer a query: the message says which provider, and why."""


class SearchProvider(Protocol):
    """A search API Discovery runs queries on."""

    # The provider's name, as the webapp reads it with each run's results
    name: str

    async def search(self, phrases: Sequence[str], site: str) -> list[SearchResult]:
        """The results, in ranking order, for pages on `site` (and its subdomains) holding
        each of `phrases` exactly. Raises `SearchFailed`."""
        ...


def site_query(phrases: Sequence[str], site: str) -> str:
    """The query both providers understand: each phrase quoted, then `site:`. A double quote
    inside a phrase would end it early, so it is left out."""
    quoted = " ".join(f'"{phrase.replace(chr(34), "").strip()}"' for phrase in phrases)
    return f"{quoted} site:{site}"


class Serper:
    """Serper's Google search API: up to 6 pages of 10 results, each kept with its title."""

    name = "serper"
    URL = "https://google.serper.dev/search"
    PAGES = 6
    PAGE_SIZE = 10

    def __init__(
        self, http: httpx2.AsyncClient, api_key: SecretStr, *, retry_wait_seconds: float
    ) -> None:
        self._http = http
        self._api_key = api_key
        self._retry_wait_seconds = retry_wait_seconds

    async def search(self, phrases: Sequence[str], site: str) -> list[SearchResult]:
        q = site_query(phrases, site)
        results: list[SearchResult] = []
        for page in range(1, self.PAGES + 1):
            organic = await self._page(q, page)
            if page == 1 and not organic:
                # Serper now and then answers a first page with nothing; asked again, it
                # answers it properly
                organic = await self._page(q, page)
            results.extend(
                SearchResult(url=item["link"], title=(item.get("title") or "").strip() or None)
                for item in organic
                if isinstance(item.get("link"), str)
            )
            if len(organic) < self.PAGE_SIZE:
                break  # the last page
        return results

    async def _page(self, q: str, page: int) -> list[dict[str, Any]]:
        answer = await _ask(
            "Serper",
            self._http,
            "POST",
            self.URL,
            retry_wait_seconds=self._retry_wait_seconds,
            headers={"X-API-KEY": self._api_key.get_secret_value()},
            json={"q": q, "num": self.PAGE_SIZE, "page": page},
        )
        organic: list[dict[str, Any]] = answer.get("organic") or []
        return organic


class Brave:
    """Brave's web search API: up to 3 pages of 20 results, each kept as its URL alone, as
    Brave's terms ask. Brave limits requests per second, so this waits
    `request_interval_seconds` between them."""

    name = "brave"
    URL = "https://api.search.brave.com/res/v1/web/search"
    PAGES = 3
    PAGE_SIZE = 20

    def __init__(
        self,
        http: httpx2.AsyncClient,
        api_key: SecretStr,
        *,
        retry_wait_seconds: float,
        request_interval_seconds: float,
    ) -> None:
        self._http = http
        self._api_key = api_key
        self._retry_wait_seconds = retry_wait_seconds
        self._interval = request_interval_seconds
        self._next_request_at = 0.0

    async def search(self, phrases: Sequence[str], site: str) -> list[SearchResult]:
        q = site_query(phrases, site)
        results: list[SearchResult] = []
        for offset in range(self.PAGES):
            answer = await self._page(q, offset)
            found: list[dict[str, Any]] = (answer.get("web") or {}).get("results") or []
            results.extend(
                SearchResult(url=item["url"], title=None)
                for item in found
                if isinstance(item.get("url"), str)
            )
            more = (answer.get("query") or {}).get("more_results_available", True)
            if len(found) < self.PAGE_SIZE or not more:
                break  # the last page
        return results

    async def _page(self, q: str, offset: int) -> dict[str, Any]:
        await self._pace()
        return await _ask(
            "Brave",
            self._http,
            "GET",
            self.URL,
            retry_wait_seconds=self._retry_wait_seconds,
            headers={
                "X-Subscription-Token": self._api_key.get_secret_value(),
                "Accept": "application/json",
            },
            params={"q": q, "count": self.PAGE_SIZE, "offset": offset},
        )

    async def _pace(self) -> None:
        loop = asyncio.get_running_loop()
        wait = self._next_request_at - loop.time()
        if wait > 0:
            await asyncio.sleep(wait)
        self._next_request_at = loop.time() + self._interval


@asynccontextmanager
async def configured(
    settings: EtlSettings, *, transport: httpx2.AsyncBaseTransport | None = None
) -> AsyncIterator[list[SearchProvider]]:
    """The providers whose keys `settings` holds, Serper first, sending their requests over
    `transport` when given (in tests)."""
    async with httpx2.AsyncClient(timeout=_TIMEOUT, transport=transport) as http:
        providers: list[SearchProvider] = []
        if settings.serper_api_key is not None:
            providers.append(
                Serper(
                    http,
                    settings.serper_api_key,
                    retry_wait_seconds=settings.search_retry_wait_seconds,
                )
            )
        if settings.brave_api_key is not None:
            providers.append(
                Brave(
                    http,
                    settings.brave_api_key,
                    retry_wait_seconds=settings.search_retry_wait_seconds,
                    request_interval_seconds=settings.brave_request_interval_seconds,
                )
            )
        yield providers


async def _ask(
    provider: str,
    http: httpx2.AsyncClient,
    method: str,
    url: str,
    *,
    retry_wait_seconds: float,
    **kwargs: Any,
) -> dict[str, Any]:
    """The provider's JSON answer to one request. Raises `SearchFailed`."""
    try:
        response = await retries.request(
            http, method, url, attempts=ATTEMPTS, wait_seconds=retry_wait_seconds, **kwargs
        )
    except httpx2.TransportError as error:
        raise SearchFailed(f"{provider} could not be reached: {type(error).__name__}") from error
    if not response.is_success:
        detail = response.text.strip()[:_DETAIL_LENGTH]
        raise SearchFailed(f"{provider} answered {response.status_code}: {detail}")
    try:
        answer = response.json()
    except ValueError as error:
        raise SearchFailed(f"{provider} answered with something other than JSON") from error
    if not isinstance(answer, dict):
        raise SearchFailed(f"{provider} answered with JSON of an unknown shape")
    return answer
