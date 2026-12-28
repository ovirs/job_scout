"""The ETL's client for the webapp's ETL-facing API: the only way the ETL reaches application
data (ADR 0001).

Every call presents the service credential, and every call is retried when the webapp could
not answer it (see `retries`). The webapp makes each ETL-facing endpoint idempotent, so
retrying is safe even when the first attempt was applied and only its answer was lost. Any
other error answer (a refusal, such as a 401 or a 422, or a 5xx that retrying cannot fix,
such as a 501) is not retried. A board snapshot is sent gzip-compressed.
"""

import base64
import gzip
import json as jsonlib
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any, Literal

import httpx2
from pydantic import SecretStr

from job_scout_etl import retries, unstorable
from job_scout_etl.config import EtlSettings
from job_scout_etl.search_providers import Freshness, SearchProviderKey, SearchResult

# A Fresh Run, which asks only for pages published recently, or a Full Sweep, which asks for
# any, whenever they were published
type RunKind = Literal["fresh", "full"]

# How many times a call is made before the ETL gives up on it
ATTEMPTS = 3

# A slow answer is a failed attempt; a bulk upload may take a while
_TIMEOUT = httpx2.Timeout(60.0, connect=10.0)

# The first snapshot of a company Discovery found is answered once its board was checked,
# which the webapp gives two minutes
_SNAPSHOT_TIMEOUT = httpx2.Timeout(180.0, connect=10.0)


class WebappRefused(Exception):
    """The webapp answered a call with an error, after any retries."""

    def __init__(self, method: str, path: str, status_code: int, detail: object) -> None:
        super().__init__(f"The webapp answered {method} {path} with {status_code}: {detail}")
        self.status_code = status_code
        self.detail = detail


@dataclass(frozen=True)
class DueRun:
    """A Search Run the webapp says is due: one Target Title paired with one search word, run
    on one search host through one search provider."""

    # The webapp's, made as it handed the run out: the run is reported under it, and only
    # that report lets go of what the run holds of its provider's Monthly Cap
    run_id: str
    search_id: int
    target_title: str
    location_word: str
    host: str
    provider: str
    kind: RunKind
    freshness: Freshness  # how old a page to ask for at most: none for a Full Sweep
    max_pages: int  # the most pages of results to read
    # The most requests to make, retries included: what the run holds of its provider's
    # Monthly Cap until it is reported
    max_requests: int

    @property
    def combination(self) -> tuple[int, str, str]:
        """What it is a run of: its Search, host and provider."""
        return self.search_id, self.host, self.provider


@dataclass(frozen=True)
class Due:
    """What Discovery is to run now: the search providers in use with their keys, and the
    Search Runs that are due, in order."""

    search_providers: list[SearchProviderKey]
    search_runs: list[DueRun]


@dataclass(frozen=True)
class SearchRun:
    """One Search, run on one search host through one search provider, as the webapp records
    it."""

    run_id: str  # the one it was handed out under, on every report, so it is counted once
    search_id: int
    host: str
    provider: str
    kind: RunKind
    freshness: Freshness  # the filter it ran with: none for a Full Sweep
    requests: int  # those the provider answered, retries included
    pages: int  # of results it read


@dataclass(frozen=True)
class WatchedBoard:
    """A Watchlist entry to pull: a board on one ATS."""

    ats: str
    ats_board: str
    verified: bool  # whether a pull of it has succeeded yet
    company_name: str


@dataclass(frozen=True)
class LogoDue:
    """A board on whose page the company's logo is to be looked for."""

    ats: str
    ats_board: str


@dataclass(frozen=True)
class SnapshotPosting:
    """One posting on a board, as an ATS adapter maps it into the webapp's Envelope."""

    ats_posting_id: str  # the ATS's own id, unique on the board
    title: str
    location_text: str | None
    workplace_type: Literal["remote", "hybrid", "onsite"] | None  # only what the ATS says
    description: str | None  # the complete plain text; None only in a snapshot without
    url: str | None
    ats_published_at: datetime | None  # with its time zone
    raw_payload: dict[str, Any]  # the posting as the ATS sent it


@dataclass(frozen=True)
class Snapshot:
    """Everything one pull read from a board."""

    pull_id: str  # the same on every retry of the submission, so that it is counted once
    ats: str
    ats_board: str
    complete: bool  # whether these are all the board's postings: only then may others close
    includes_descriptions: bool
    board_name: str | None  # the company, as the ATS names it
    postings: list[SnapshotPosting]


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

    async def watchlist(self, ats: str) -> list[WatchedBoard]:
        """Endpoint 1: the Watchlist entries on `ats` to pull, neither removed nor broken."""
        answer = await self._call("GET", "/api/etl/watchlist", params={"ats": ats})
        return [
            WatchedBoard(
                ats=entry["ats"],
                ats_board=entry["ats_board"],
                verified=entry["verified"],
                company_name=entry["company_name"],
            )
            for entry in answer
        ]

    async def submit_snapshot(self, snapshot: Snapshot) -> None:
        """Endpoint 2: a pull's snapshot of a board, gzip-compressed. Any character that
        cannot be stored is left out of its texts first, so that one cannot keep the whole
        board out. The webapp checks a newly found company's board before it answers, and
        what that comes to is its own to keep."""
        body = jsonlib.dumps(
            unstorable.left_out_of_json(_snapshot_json(snapshot)), ensure_ascii=False
        ).encode()
        await self._call(
            "POST",
            "/api/etl/boards/snapshots",
            content=gzip.compress(body, mtime=0),
            headers={"Content-Type": "application/json", "Content-Encoding": "gzip"},
            timeout=_SNAPSHOT_TIMEOUT,
        )

    async def report_pull_outcome(
        self,
        board: WatchedBoard,
        *,
        pull_id: str,
        outcome: Literal["failed", "rate_limited"],
        error: str,
    ) -> None:
        """Endpoint 3: a pull of the board produced no snapshot, and why. Seven `failed` in a
        row mark the entry broken; `rate_limited` is only recorded."""
        await self._call(
            "POST",
            "/api/etl/boards/outcomes",
            json={
                "pull_id": pull_id,
                "ats": board.ats,
                "ats_board": board.ats_board,
                "outcome": outcome,
                "error": unstorable.left_out_of(error).strip() or outcome,
            },
        )

    async def logos_due(self, ats: str) -> list[LogoDue]:
        """Endpoint 8: the boards on `ats` whose company's logo is to be looked for."""
        answer = await self._call("GET", "/api/etl/logos/due", params={"ats": ats})
        return [LogoDue(ats=each["ats"], ats_board=each["ats_board"]) for each in answer]

    async def submit_logo_check(self, board: LogoDue, image: bytes | None) -> bool:
        """Endpoint 9: an image the board's page shows as the logo, or None when it shows none
        that the webapp keeps. Whether it kept the image: with one it does not, nothing is
        recorded."""
        answer = await self._call(
            "POST",
            "/api/etl/logos/checks",
            json={
                "ats": board.ats,
                "ats_board": board.ats_board,
                "image": None if image is None else base64.b64encode(image).decode(),
            },
        )
        kept: bool = answer["kept"]
        return kept

    async def due(self, batch_id: str) -> Due:
        """Endpoint 4: the search providers in use with their keys, and the Search Runs that
        are due and fit in their provider's Monthly Cap, in the order to run them, handed out
        to the Discovery run `batch_id`, each under the run id to report it by: asked again
        under it, the webapp hands out again, under the same run id, what it handed it, was
        not reported and is still due."""
        answer = await self._call("POST", "/api/etl/searches/due", json={"batch_id": batch_id})
        return Due(
            search_providers=[
                SearchProviderKey(provider=p["provider"], api_key=SecretStr(p["api_key"]))
                for p in answer["search_providers"]
            ],
            search_runs=[
                DueRun(
                    run_id=r["run_id"],
                    search_id=r["search_id"],
                    target_title=r["target_title"],
                    location_word=r["location_word"],
                    host=r["host"],
                    provider=r["provider"],
                    kind=r["kind"],
                    freshness=r["freshness"],
                    max_pages=r["max_pages"],
                    max_requests=r["max_requests"],
                )
                for r in answer["search_runs"]
            ],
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

    async def _call(self, method: str, path: str, **kwargs: Any) -> Any:
        response = await retries.request(
            self._http,
            method,
            path,
            attempts=ATTEMPTS,
            wait_seconds=self._retry_wait_seconds,
            **kwargs,
        )
        return _answer(method, path, response)


def _snapshot_json(snapshot: Snapshot) -> dict[str, Any]:
    """The snapshot as JSON, built field by field: `asdict` would copy every raw payload."""
    return {
        "pull_id": snapshot.pull_id,
        "ats": snapshot.ats,
        "ats_board": snapshot.ats_board,
        "complete": snapshot.complete,
        "includes_descriptions": snapshot.includes_descriptions,
        "board_name": snapshot.board_name,
        "postings": [
            {
                "ats_posting_id": posting.ats_posting_id,
                "title": posting.title,
                "location_text": posting.location_text,
                "workplace_type": posting.workplace_type,
                "description": posting.description,
                "url": posting.url,
                "ats_published_at": None
                if posting.ats_published_at is None
                else posting.ats_published_at.isoformat(),
                "raw_payload": posting.raw_payload,
            }
            for posting in snapshot.postings
        ],
    }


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
