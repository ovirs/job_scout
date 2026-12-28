"""How the ETL retries an HTTP call the other side could not answer: a dropped connection, a
timeout, or a 429, 500, 502, 503 or 504. Any other answer, a refusal (such as a 401 or a 422)
or a 5xx that retrying cannot fix (such as a 501), is the call's answer, and is not retried.
"""

import asyncio
import logging
from typing import Any

import httpx2

log = logging.getLogger(__name__)

# Answers that mean the other side could not handle the call, rather than refused it
RETRIED_STATUSES = frozenset({429, 500, 502, 503, 504})

# The most read of an error answer's text
_ERROR_TEXT_BYTES = 64 * 1024


class Answered:
    """How many requests the other side answered, whatever it answered: each attempt counts.
    With a `limit`, no attempt is made once that many were answered. A caller that reads pages
    of results counts in `pages` those it read, whatever their requests were."""

    def __init__(self, limit: int | None = None) -> None:
        self.count = 0
        self.limit = limit
        self.pages = 0

    @property
    def used_up(self) -> bool:
        return self.limit is not None and self.count >= self.limit


class TooLarge(Exception):
    """The answer holds more than the caller reads. It is not read further, nor retried."""


class AllowanceUsed(Exception):
    """No attempt was made: as many requests were answered as the limit allows."""


async def request(
    http: httpx2.AsyncClient,
    method: str,
    url: str,
    *,
    attempts: int,
    wait_seconds: float,
    answered: Answered | None = None,
    max_bytes: int | None = None,
    **kwargs: Any,
) -> httpx2.Response:
    """Make the call, up to `attempts` times while it goes unanswered: the first retry waits
    `wait_seconds`, and each later one twice as long as the one before. Returns the last
    answer, whatever its status, or raises the last attempt's transport error. Counts the
    answers in `answered`, when given, and raises `AllowanceUsed` instead of making an attempt
    past its limit. With `max_bytes`, raises `TooLarge` for a successful answer that holds
    more."""
    answered = answered or Answered()
    for attempt in range(attempts - 1):
        try:
            response = await _attempt(http, method, url, answered, max_bytes, kwargs)
        except httpx2.TransportError:
            pass  # no answer: retried
        else:
            if response.status_code not in RETRIED_STATUSES:
                return response
        if answered.used_up:
            raise AllowanceUsed  # with no attempt left, without waiting for one
        await asyncio.sleep(wait_seconds * 2**attempt)
    return await _attempt(http, method, url, answered, max_bytes, kwargs)


async def _attempt(
    http: httpx2.AsyncClient,
    method: str,
    url: str,
    answered: Answered,
    max_bytes: int | None,
    kwargs: dict[str, Any],
) -> httpx2.Response:
    """One attempt, its answer read in full when it is a success. An answer counts from its
    headers on, so one that then breaks off, or cannot be read, is an answer too."""
    if answered.used_up:
        raise AllowanceUsed
    async with http.stream(method, url, **kwargs) as response:
        answered.count += 1
        if not response.is_success:
            return await _error_answer(response)
        if max_bytes is None:
            await response.aread()
            return response
        content = bytearray()
        async for chunk in response.aiter_bytes():
            content += chunk
            if len(content) > max_bytes:
                raise TooLarge(f"The answer is over {max_bytes} bytes")
        return httpx2.Response(
            response.status_code, content=bytes(content), request=response.request
        )


async def _error_answer(response: httpx2.Response) -> httpx2.Response:
    """An answer that is no success. Its status is the answer from the moment it is there, and
    its text only says more about it: as much is kept as arrives and can be read, and it is
    text in UTF-8 whatever its headers say, so that nothing about it can hide the status."""
    text = bytearray()
    try:
        async for chunk in response.aiter_bytes():
            text += chunk
            if len(text) >= _ERROR_TEXT_BYTES:
                break
    except Exception as error:  # whatever it is, the status is there
        log.info("The text of a %d answer broke off: %r", response.status_code, error)
    headers = httpx2.Headers(response.headers)
    for name in ("Content-Encoding", "Content-Length", "Transfer-Encoding"):
        headers.pop(name, None)  # those of the content as it was sent
    answer = httpx2.Response(
        response.status_code,
        headers=headers,
        content=bytes(text[:_ERROR_TEXT_BYTES]),
        request=response.request,
    )
    answer.encoding = "utf-8"
    return answer
