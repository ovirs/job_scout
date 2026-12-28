"""Helpers for tests that pull boards as the ETL does: submitting a board snapshot
(Endpoint 2) or a pull that produced none (Endpoint 3)."""

import gzip
import json
import uuid
from typing import Any

import httpx
from test_etl_api import ETL

SNAPSHOTS = "/api/etl/boards/snapshots"
OUTCOMES = "/api/etl/boards/outcomes"


def pulled(ats_posting_id: str, **fields: Any) -> dict[str, Any]:
    """A posting on a board, as an adapter maps it."""
    return {
        "ats_posting_id": ats_posting_id,
        "title": "Data Engineer",
        "location_text": "New York, NY",
        "workplace_type": None,
        "description": "Build pipelines.",
        "url": f"https://jobs.example.com/{ats_posting_id}",
        "ats_published_at": "2026-11-02T09:30:00Z",
        "raw_payload": {"id": ats_posting_id},
        **fields,
    }


def many(count: int) -> list[dict[str, Any]]:
    return [pulled(f"p{n}", title=f"Data Engineer {n}") for n in range(count)]


def snapshot(
    *postings: dict[str, Any], ats: str = "lever", ats_board: str = "acme", **fields: Any
) -> dict[str, Any]:
    """The snapshot of a new pull, unless given its `pull_id`."""
    return {
        "pull_id": str(uuid.uuid4()),
        "ats": ats,
        "ats_board": ats_board,
        "complete": True,
        "includes_descriptions": True,
        "postings": list(postings),
        **fields,
    }


async def submit_gzipped(
    client: httpx.AsyncClient, body: bytes, headers: dict[str, str] = ETL
) -> httpx.Response:
    return await client.post(
        SNAPSHOTS,
        content=gzip.compress(body, compresslevel=1),
        headers={"Content-Encoding": "gzip", "Content-Type": "application/json", **headers},
    )


async def submit(client: httpx.AsyncClient, body: dict[str, Any]) -> httpx.Response:
    return await submit_gzipped(client, json.dumps(body).encode())


async def ingested(
    client: httpx.AsyncClient, *postings: dict[str, Any], **fields: Any
) -> dict[str, int]:
    """Submit a complete snapshot of the postings, which must be taken in; what it came to."""
    response = await submit(client, snapshot(*postings, **fields))
    assert response.status_code == 200, response.text
    came_to = response.json()
    assert came_to.pop("board") == "ingested"
    counts: dict[str, int] = came_to
    return counts


async def report(
    client: httpx.AsyncClient,
    outcome: str = "failed",
    error: str = "Lever answered 500",
    *,
    ats: str = "lever",
    ats_board: str = "acme",
    pull_id: str | None = None,
) -> httpx.Response:
    """Report a new pull, unless given its `pull_id`, that produced no snapshot."""
    return await client.post(
        OUTCOMES,
        json={
            "pull_id": pull_id or str(uuid.uuid4()),
            "ats": ats,
            "ats_board": ats_board,
            "outcome": outcome,
            "error": error,
        },
        headers=ETL,
    )


async def fail(client: httpx.AsyncClient, times: int) -> None:
    """This many pulls of the board fail in a row."""
    for _ in range(times):
        assert (await report(client)).status_code == 204


async def board_postings(client: httpx.AsyncClient) -> dict[str, dict[str, Any]]:
    """Every stored posting, by the last part of its URL: the ATS's id of a pulled one."""
    response = await client.get("/api/job-postings")
    assert response.status_code == 200
    return {str(posting["url"]).rsplit("/", 1)[-1]: posting for posting in response.json()}


async def in_full(client: httpx.AsyncClient, listed: dict[str, Any]) -> dict[str, Any]:
    """A posting on a list, which leaves its full text out, as its own page has it."""
    response = await client.get(f"/api/job-postings/{listed['id']}")
    assert response.status_code == 200, response.text
    found: dict[str, Any] = response.json()
    return found


async def open_ids(client: httpx.AsyncClient) -> set[str]:
    return {
        ats_posting_id
        for ats_posting_id, posting in (await board_postings(client)).items()
        if posting["closed_at"] is None
    }
