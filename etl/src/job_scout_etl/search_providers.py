"""The search providers Discovery runs its Searches on, behind one interface: Serper, the
default, and Brave, a second source. The webapp hands over the ones to run, with their keys,
which stay in memory only: never in a log, a task's result or an XCom (ADR 0006).

A provider reads up to the pages of ranked results the webapp says, page by page. Serper can
also ask only for pages published recently, such as in the past week (a Fresh Run); Brave
runs every query with no such filter (a Full Sweep), since its filter hides most ATS results.
It keeps a result's title only where its terms allow storing it: Serper's
results carry their title, Brave's are URLs only. Neither keeps a snippet.

A query is run in two steps: `search` finds its results, and `with_real_links` then replaces
the links that are not the results' own. Only Serper has any: the Google links it may give
instead (see `serper_links`), which can take minutes to resolve, so the caller can search on
in the meantime.

Every search request is retried when the provider could not answer it (see `retries`); any other
error answer, one still unanswered after the last attempt, or one of a shape the provider
does not document, fails the query as `SearchFailed`. So does reaching the most requests the
query may make, retries included, the webapp's share of the Monthly Cap for it: no request is
made past it, and what the pages before found is kept. A failure's message never holds the
provider's key, even when the provider's answer repeats it.
"""

import asyncio
import logging
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

import httpx2
from pydantic import SecretStr

from job_scout_etl import retries, serper_links
from job_scout_etl.clock import Clock
from job_scout_etl.config import EtlSettings
from job_scout_etl.retries import Answered

log = logging.getLogger(__name__)

# How many times a request is made before the query fails
ATTEMPTS = 3

# A provider that takes longer than this to answer a page has failed to answer it
_TIMEOUT = httpx2.Timeout(30.0, connect=10.0)

# How much of a provider's error answer a failure quotes
_DETAIL_LENGTH = 300

# What a failure's message shows in place of the provider's key
_KEY_SHOWN_AS = "[key]"


# How old a page a query asks for at most, as the webapp names it: none for no filter
type Freshness = Literal["past_day", "past_week", "past_month", "none"]

# Each filter as Google's `tbs` parameter sets it
_GOOGLE_TBS: dict[Freshness, str] = {
    "past_day": "qdr:d",
    "past_week": "qdr:w",
    "past_month": "qdr:m",
}


@dataclass(frozen=True)
class SearchResult:
    """One search result: its URL, and its title when the provider's terms let it be kept."""

    url: str
    title: str | None
    # The result as the provider gave it, while its URL is a link still to be resolved
    unresolved: dict[str, Any] | None = field(default=None, repr=False)


@dataclass(frozen=True)
class SearchProviderKey:
    """A search provider to run Searches on, by its name in the webapp, and its API key."""

    provider: str
    api_key: SecretStr


class SearchFailed(Exception):
    """A query failed: the message says which provider's, and why. `found` holds the results
    it can still be trusted for, if any, such as those of the pages before the one that
    failed."""

    def __init__(self, message: str, *, found: Sequence[SearchResult] = ()) -> None:
        super().__init__(message)
        self.found = found


class SearchProvider(Protocol):
    """A search API Discovery runs queries on."""

    # The provider's name, as the webapp reads it with each run's results
    name: str

    async def search(
        self,
        phrases: Sequence[str],
        site: str,
        answered: Answered,
        *,
        pages: int,
        freshness: Freshness = "none",
    ) -> list[SearchResult]:
        """The results, in ranking order, for pages on `site` (and its subdomains) holding
        each of `phrases` exactly, published within `freshness`, reading at most `pages` pages.
        Counts in `answered` the requests the provider answered, retries included, whether the
        query fails or not. Raises `SearchFailed`."""
        ...

    async def with_real_links(
        self, results: Sequence[SearchResult], *, run: str
    ) -> Sequence[SearchResult]:
        """The results `search` found, in the same order, each still `unresolved` given its
        real link or, failing that, its board's, or left out. What it logs names the `run`.
        Makes no request that counts toward the Monthly Cap. Raises `SearchFailed` when too
        many are left out."""
        ...


def site_query(phrases: Sequence[str], site: str) -> str:
    """The query both providers understand: each phrase quoted, then `site:`. A double quote
    inside a phrase would end it early, so it is left out."""
    quoted = " ".join(f'"{phrase.replace(chr(34), "").strip()}"' for phrase in phrases)
    return f"{quoted} site:{site}"


class Serper:
    """Serper's Google search API: pages of 10 results, each kept with its title, only those
    published within a freshness filter when one is given (Google's `tbs=qdr:`). A result
    Serper links through Google gets the link Serper resolves it to, within a time limit for
    the whole query, else its board's URL when Serper shows it, else is left out. A query fails
    when more than half of its Google links are left out, still giving the rest."""

    name = "serper"
    URL = "https://google.serper.dev/search"
    PAGE_SIZE = 10

    def __init__(
        self,
        http: httpx2.AsyncClient,
        api_key: SecretStr,
        *,
        retry_wait_seconds: float,
        resolve_limit_seconds: float,
        clock: Clock,
    ) -> None:
        self._http = http
        self._api_key = api_key
        self._retry_wait_seconds = retry_wait_seconds
        self._resolve_limit_seconds = resolve_limit_seconds
        self._clock = clock

    async def search(
        self,
        phrases: Sequence[str],
        site: str,
        answered: Answered,
        *,
        pages: int,
        freshness: Freshness = "none",
    ) -> list[SearchResult]:
        q = site_query(phrases, site)
        tbs = _GOOGLE_TBS.get(freshness)
        results: list[SearchResult] = []
        try:
            for page in range(1, pages + 1):
                organic = await self._page(q, page, tbs, answered)
                if page == 1 and not organic and not answered.used_up:
                    # Serper now and then answers a first page with nothing; asked again, it
                    # answers it properly. With no request left for it, nothing is what it
                    # found
                    organic = await self._page(q, page, tbs, answered)
                results += _serper_results(organic)
                answered.pages += 1
                if len(organic) < self.PAGE_SIZE:
                    break  # the last page
        except SearchFailed as failure:
            failure.found = results
            raise
        return results

    async def with_real_links(
        self, results: Sequence[SearchResult], *, run: str
    ) -> Sequence[SearchResult]:
        items = {r.url: r.unresolved for r in results if r.unresolved is not None}
        if not items:
            return results
        resolved = await serper_links.resolve(
            self._http,
            self._api_key,
            items,
            limit_seconds=self._resolve_limit_seconds,
            clock=self._clock,
            run=run,
        )
        boards: dict[str, str] = {}
        for r in results:  # not `items`: of two results with one link, one may show no board
            if r.unresolved is not None and r.url not in resolved and r.url not in boards:
                board = serper_links.board_url(r.unresolved.get("displayedLink"))
                if board is not None:
                    boards[r.url] = board
        left_out = len(items) - len(resolved) - len(boards)
        log.log(
            logging.WARNING if left_out else logging.INFO,
            "%s: of Serper's %d Google links, %d were resolved, %d replaced by their board and"
            " %d left out",
            run,
            len(items),
            len(resolved),
            len(boards),
            left_out,
        )
        links = resolved | boards
        real = [
            r if r.unresolved is None else SearchResult(url=links[r.url], title=r.title)
            for r in results
            if r.unresolved is None or r.url in links
        ]
        if left_out * 2 > len(items):
            raise SearchFailed(
                f"{left_out} of Serper's {len(items)} Google links were left out: they were not"
                " resolved, and name no board",
                found=real,
            )
        return real

    async def _page(
        self, q: str, page: int, tbs: str | None, answered: Answered
    ) -> list[dict[str, Any]]:
        body: dict[str, Any] = {"q": q, "num": self.PAGE_SIZE, "page": page}
        if tbs is not None:
            body["tbs"] = tbs
        answer = await _ask(
            "Serper",
            self._http,
            "POST",
            self.URL,
            key=self._api_key,
            retry_wait_seconds=self._retry_wait_seconds,
            answered=answered,
            headers={"X-API-KEY": self._api_key.get_secret_value()},
            json=body,
        )
        return _objects(answer.get("organic"), "Serper")


def _serper_results(organic: list[dict[str, Any]]) -> list[SearchResult]:
    """One page's results that have a link, with their titles, those with one of Google's
    still to be resolved."""
    results = []
    for item in organic:
        url = _url(item, "link", "Serper")
        if url is not None:
            title = item.get("title")
            title = (title.strip() or None) if isinstance(title, str) else None
            unresolved = item if serper_links.is_google_link(url) else None
            results.append(SearchResult(url=url, title=title, unresolved=unresolved))
    return results


class Brave:
    """Brave's web search API: pages of 20 results, each kept as its URL alone, as Brave's
    terms ask, with no freshness filter: a query given one fails, Brave running Full Sweeps
    only. A page may hold fewer than 20 with more to follow, so paging stops
    only when Brave says no more follow (or, when it does not say, at a short page). Brave
    limits requests per second, so each page's request waits until
    `request_interval_seconds` after the previous page's request ended, retries included.
    A retry of one page waits its own backoff (`search_retry_wait_seconds`) instead."""

    name = "brave"
    URL = "https://api.search.brave.com/res/v1/web/search"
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

    async def search(
        self,
        phrases: Sequence[str],
        site: str,
        answered: Answered,
        *,
        pages: int,
        freshness: Freshness = "none",
    ) -> list[SearchResult]:
        if freshness != "none":
            raise SearchFailed(
                "Brave runs no Fresh Runs: its freshness filter hides most ATS results"
            )
        q = site_query(phrases, site)
        results: list[SearchResult] = []
        try:
            for offset in range(pages):
                answer = await self._page(q, offset, answered)
                found = _objects(_object(answer.get("web"), "Brave").get("results"), "Brave")
                urls = [_url(item, "url", "Brave") for item in found]
                more = _object(answer.get("query"), "Brave").get("more_results_available")
                if more is not None and not isinstance(more, bool):
                    raise _unknown_shape("Brave")
                results += [SearchResult(url=url, title=None) for url in urls if url is not None]
                answered.pages += 1
                if not found or more is False or (more is None and len(found) < self.PAGE_SIZE):
                    break  # the last page
        except SearchFailed as failure:
            failure.found = results
            raise
        return results

    async def with_real_links(
        self, results: Sequence[SearchResult], *, run: str
    ) -> Sequence[SearchResult]:
        return results  # Brave gives no others

    async def _page(self, q: str, offset: int, answered: Answered) -> dict[str, Any]:
        loop = asyncio.get_running_loop()
        wait = self._next_request_at - loop.time()
        if wait > 0:
            await asyncio.sleep(wait)
        try:
            return await _ask(
                "Brave",
                self._http,
                "GET",
                self.URL,
                key=self._api_key,
                retry_wait_seconds=self._retry_wait_seconds,
                answered=answered,
                headers={
                    "X-Subscription-Token": self._api_key.get_secret_value(),
                    "Accept": "application/json",
                },
                params={"q": q, "count": self.PAGE_SIZE, "offset": offset},
            )
        finally:
            # From when the last attempt ended, however many retries it took
            self._next_request_at = loop.time() + self._interval


@asynccontextmanager
async def connect(
    keys: Sequence[SearchProviderKey],
    settings: EtlSettings,
    *,
    clock: Clock,
    transport: httpx2.AsyncBaseTransport | None = None,
) -> AsyncIterator[list[SearchProvider]]:
    """The providers `keys` are for, in their order, sending their requests over `transport`
    when given (in tests)."""
    async with httpx2.AsyncClient(timeout=_TIMEOUT, transport=transport) as http:
        yield [_connected(key, http, settings, clock) for key in keys]


def _connected(
    key: SearchProviderKey, http: httpx2.AsyncClient, settings: EtlSettings, clock: Clock
) -> SearchProvider:
    match key.provider:
        case Serper.name:
            return Serper(
                http,
                key.api_key,
                retry_wait_seconds=settings.search_retry_wait_seconds,
                resolve_limit_seconds=settings.search_resolve_limit_seconds,
                clock=clock,
            )
        case Brave.name:
            return Brave(
                http,
                key.api_key,
                retry_wait_seconds=settings.search_retry_wait_seconds,
                request_interval_seconds=settings.brave_request_interval_seconds,
            )
        case unknown:
            raise ValueError(f"The ETL cannot search on {unknown}")


async def _ask(
    provider: str,
    http: httpx2.AsyncClient,
    method: str,
    url: str,
    *,
    key: SecretStr,
    retry_wait_seconds: float,
    answered: Answered,
    **kwargs: Any,
) -> dict[str, Any]:
    """The provider's JSON answer to one request, each attempt it answered counted in
    `answered`. Raises `SearchFailed`, quoting the
    provider's error answer with `key` left out."""
    try:
        response = await retries.request(
            http,
            method,
            url,
            attempts=ATTEMPTS,
            wait_seconds=retry_wait_seconds,
            answered=answered,
            **kwargs,
        )
    except retries.AllowanceUsed as used:
        raise SearchFailed(
            f"Stopped after {answered.count} requests to {provider}, the most this run may make"
            " of the Monthly Cap, before every page was read"
        ) from used
    except httpx2.TransportError as error:
        raise SearchFailed(f"{provider} could not be reached: {type(error).__name__}") from error
    except httpx2.RequestError as error:  # an answer that could not be read, such as one
        # whose body is not encoded as its headers say: not retried
        raise SearchFailed(
            f"{provider}'s answer could not be read: {type(error).__name__}"
        ) from error
    if not response.is_success:
        detail = _without_key(response.text, key).strip()[:_DETAIL_LENGTH]
        raise SearchFailed(
            f"{provider} answered {response.status_code}" + (f": {detail}" if detail else "")
        )
    try:
        answer = response.json()
    except ValueError as error:
        raise SearchFailed(f"{provider} answered with something other than JSON") from error
    if not isinstance(answer, dict):
        raise _unknown_shape(provider)
    return answer


def _without_key(text: str, key: SecretStr) -> str:
    """The text with the key left out. NULs go first: UTF-16 that does not say so is read with
    one between every two characters, and the webapp drops them, which would restore the key."""
    text = text.replace("\x00", "")
    secret = key.get_secret_value()
    return text.replace(secret, _KEY_SHOWN_AS) if secret else text


def _unknown_shape(provider: str) -> SearchFailed:
    return SearchFailed(f"{provider} answered with JSON of an unknown shape")


def _object(value: object, provider: str) -> dict[str, Any]:
    """A JSON object from the answer, or an empty one when it is left out."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise _unknown_shape(provider)
    return value


def _objects(value: object, provider: str) -> list[dict[str, Any]]:
    """A list of JSON objects from the answer, or an empty one when it is left out."""
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise _unknown_shape(provider)
    return value


def _url(item: dict[str, Any], field: str, provider: str) -> str | None:
    """A result's URL, or None when it has none."""
    url = item.get(field)
    if url is not None and not isinstance(url, str):
        raise _unknown_shape(provider)
    return url
