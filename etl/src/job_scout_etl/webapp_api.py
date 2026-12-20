"""The ETL's client for the webapp's ETL-facing API: the only way the ETL reaches application
data (ADR 0001).

Every call presents the service credential, and every call is retried when the webapp could
not answer it: a dropped connection, a timeout, or a 429, 500, 502, 503 or 504. The webapp
makes each ETL-facing endpoint idempotent, so retrying is safe even when the first attempt
was applied and only its answer was lost. Any other error answer (a refusal, such as a 401
or a 422, or a 5xx that retrying cannot fix, such as a 501) is not retried.
"""

import asyncio
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any

import httpx2

from job_scout_etl.config import EtlSettings

# How many times a call is made before the ETL gives up on it
ATTEMPTS = 3

# Answers that mean the webapp could not handle the call, rather than refused it
_RETRIED_STATUSES = frozenset({429, 500, 502, 503, 504})

# A slow answer is a failed attempt; a bulk upload may take a while
_TIMEOUT = httpx2.Timeout(60.0, connect=10.0)


class WebappRefused(Exception):
    """The webapp answered a call with an error, after any retries."""

    def __init__(self, method: str, path: str, status_code: int, detail: object) -> None:
        super().__init__(f"The webapp answered {method} {path} with {status_code}: {detail}")
        self.status_code = status_code
        self.detail = detail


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

    async def _call(self, method: str, path: str, *, json: object = None) -> Any:
        for attempt in range(ATTEMPTS - 1):
            try:
                response = await self._http.request(method, path, json=json)
            except httpx2.TransportError:
                pass  # no answer: retried
            else:
                if response.status_code not in _RETRIED_STATUSES:
                    return _answer(method, path, response)
            await asyncio.sleep(self._retry_wait_seconds * 2**attempt)
        return _answer(method, path, await self._http.request(method, path, json=json))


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
