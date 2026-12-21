"""The ETL's client for the webapp's ETL-facing API: the only way the ETL reaches application
data (ADR 0001).

Every call presents the service credential, and every call is retried when the webapp could
not answer it (see `retries`). The webapp makes each ETL-facing endpoint idempotent, so
retrying is safe even when the first attempt was applied and only its answer was lost. Any
other error answer (a refusal, such as a 401 or a 422, or a 5xx that retrying cannot fix,
such as a 501) is not retried.
"""

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
from typing import Any, Literal

import httpx2
from pydantic import SecretStr

from job_scout_etl import retries
from job_scout_etl.config import EtlSettings
from job_scout_etl.search_providers import SearchProviderKey, SearchResult

# How many times a call is made before the ETL gives up on it
ATTEMPTS = 3

# A slow answer is a failed attempt; a bulk upload may take a while
_TIMEOUT = httpx2.Timeout(60.0, connect=10.0)


class WebappRefused(Exception):
    """The webapp answered a call with an error, after any retries."""

    def __init__(self, method: str, path: str, status_code: int, detail: object) -> None:
        super().__init__(f"The webapp answered {method} {path} with {status_code}: {detail}")
        self.status_code = status_code
        self.detail = detail


@dataclass(frozen=True)
class Search:
    """One Target Title paired with one search word, which Discovery runs on every search
    host."""

    id: int
    target_title: str
    location_word: str


@dataclass(frozen=True)
class Searches:
    """What Discovery runs: each active Search on each search host, through each search
    provider the user has given a key for."""

    search_providers: list[SearchProviderKey]
    searches: list[Search]
    search_hosts: list[str]  # the supported ATSs'; empty while there is none


@dataclass(frozen=True)
class SearchRun:
    """One Search, run on one search host through one search provider, as the webapp records
    it."""

    run_id: str  # the same on every report of the run, so that it is counted once
    search_id: int
    host: str
    provider: str
    kind: Literal["full"]  # no limit on how old a page may be, the only kind yet
    requests: int  # those the provider answered, retries included


class WebappApi:
    """The webapp's ETL-facing endpoints, one method each."""

    def __init__(self, http: httpx2.AsyncClient, *, retry_wait_seconds: float) -> None:
        self._http = http
        self._retry_wait_seconds = retry_wait_seconds

    @classmethod
    @asynccontextmanager
    async def open(
        cls, settings: EtlSettings, *, transport: httpx2.AsyncBaseTransport | None = None
    ) -> AsyncIterator["WebappApi"]:
        """A client for the webapp `settings` name, over `transport` when given (in tests)."""
        token = settings.etl_service_token.get_secret_value()
        async with httpx2.AsyncClient(
            base_url=settings.job_scout_api_url,
            headers={"Authorization": f"Bearer {token}"},
            timeout=_TIMEOUT,
            transport=transport,
        ) as http:
            yield cls(http, retry_wait_seconds=settings.api_retry_wait_seconds)

    async def report_adapters(self, adapters: Sequence[str]) -> list[str]:
        """Endpoint 7: report the ATSs the ETL has adapters for, which the webapp then supports,
        those and only those. Returns the supported ATSs, by name."""
        answer = await self._call("POST", "/api/etl/adapters", json={"adapters": list(adapters)})
        supported: list[str] = answer["supported"]
        return supported

    async def searches(self) -> Searches:
        """Endpoint 4: the search providers to run with their keys, the active Searches, and
        the supported ATSs' search hosts."""
        answer = await self._call("GET", "/api/etl/searches")
        return Searches(
            search_providers=[
                SearchProviderKey(provider=p["provider"], api_key=SecretStr(p["api_key"]))
                for p in answer["search_providers"]
            ],
            searches=[
                Search(id=s["id"], target_title=s["target_title"], location_word=s["location_word"])
                for s in answer["searches"]
            ],
            search_hosts=list(answer["search_hosts"]),
        )

    async def submit_search_results(self, run: SearchRun, results: Sequence[SearchResult]) -> None:
        """Endpoint 5: a Search Run's raw results, in the provider's ranking order. The webapp
        files them, and records the run as a success unless it was reported failed."""
        await self._call(
            "POST",
            "/api/etl/searches/results",
            json={
                **asdict(run),
                "results": [{"url": r.url, "title": r.title} for r in results],
            },
        )

    async def report_search_failure(self, run: SearchRun, error: str) -> None:
        """Endpoint 6: a Search Run failed, and why. One that had found something submits its
        results after."""
        await self._call("POST", "/api/etl/searches/failures", json={**asdict(run), "error": error})

    async def _call(self, method: str, path: str, *, json: object = None) -> Any:
        response = await retries.request(
            self._http,
            method,
            path,
            attempts=ATTEMPTS,
            wait_seconds=self._retry_wait_seconds,
            json=json,
        )
        return _answer(method, path, response)


def _answer(method: str, path: str, response: httpx2.Response) -> Any:
    """The answer's JSON body, or WebappRefused when it is an error."""
    if not response.is_success:
        raise WebappRefused(method, path, response.status_code, _detail(response))
    return response.json() if response.content else None


def _detail(response: httpx2.Response) -> object:
    """Why the webapp refused: FastAPI's `detail`, else the body as text."""
    try:
        return response.json()["detail"]
    except (ValueError, KeyError, TypeError):
        return response.text
