"""Board pulls: the ETL submits each watched board's snapshot (Endpoint 2) or reports a pull
that produced none (Endpoint 3), and the webapp stores the postings and keeps the lifecycle
of the postings and of the board."""

import asyncio
import gzip
import json
from typing import Any

import httpx
import psycopg
import pytest
from board_helpers import (
    SNAPSHOTS,
    board_postings,
    fail,
    in_full,
    ingested,
    many,
    open_ids,
    pulled,
    report,
    snapshot,
    submit,
    submit_gzipped,
)
from test_discovery import filed, result, searches_for
from test_etl_api import ETL, etl_watchlist, report_adapters
from test_watchlist import WAVE_1, paste, rename, watched, watchlist

from job_scout.config import Settings

ACME = "https://jobs.lever.co/acme"
MB = 1024 * 1024


@pytest.fixture
async def api(client: httpx.AsyncClient) -> httpx.AsyncClient:
    """The API with one company watched: Acme, on Lever."""
    await report_adapters(client, *WAVE_1)
    await watched(client, ACME)
    return client


async def entry(client: httpx.AsyncClient) -> dict[str, Any]:
    [only] = await watchlist(client)
    return only


# Storing a snapshot


async def test_a_gzipped_snapshot_stores_every_posting_with_its_envelope(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    raw = {"id": "p1", "text": "Data Engineer", "categories": {"team": "Data"}}

    came_to = await ingested(
        api,
        pulled("p1", workplace_type="hybrid", raw_payload=raw),
        pulled("p2", title="Chef", location_text=None, ats_published_at=None),
    )

    assert came_to == {"new": 2, "changed": 0, "unchanged": 0, "reopened": 0, "closed": 0}
    postings = await board_postings(api)
    assert set(postings) == {"p1", "p2"}
    first = postings["p1"]
    assert first["source"] == "lever"
    assert first["company"] == "Acme"
    assert first["title"] == "Data Engineer"
    assert first["location_text"] == "New York, NY"
    assert first["workplace_type"] == "hybrid"
    assert (await in_full(api, first))["description"] == "Build pipelines."
    assert first["url"] == "https://jobs.example.com/p1"
    assert first["ats_published_at"] == "2026-11-02T09:30:00Z"
    assert first["created_at"] == first["last_seen_at"] > "2026-11-03"
    assert first["closed_at"] is None
    assert postings["p2"]["location_text"] is None
    assert postings["p2"]["ats_published_at"] is None
    assert raw_payload(settings, "p1") == raw


def raw_payload(settings: Settings, ats_posting_id: str) -> Any:
    """What the ATS sent, which no API shows."""
    with psycopg.connect(settings.database_url) as conn:
        row = conn.execute(
            "SELECT raw_ats_payload FROM job_postings WHERE ats_posting_id = %s", [ats_posting_id]
        ).fetchone()
    assert row is not None
    return row[0]


async def test_a_snapshot_may_come_uncompressed(api: httpx.AsyncClient) -> None:
    response = await api.post(SNAPSHOTS, json=snapshot(pulled("p1")), headers=ETL)

    assert response.status_code == 200
    assert await open_ids(api) == {"p1"}


async def test_new_postings_stay_unscreened_and_no_llm_work_is_queued(
    api: httpx.AsyncClient, queued_tasks: Any
) -> None:
    await ingested(api, pulled("p1"))

    rerun = await api.post("/api/evaluations/rerun-unacted")

    # Not even by re-running every posting not acted on: only Screening lets one through
    assert (rerun.status_code, rerun.json()) == (201, [])
    assert await queued_tasks() == []
    posting = (await board_postings(api))["p1"]
    assert posting["evaluation_status"] is None
    assert posting["extracted_fields"] is None


async def test_the_same_snapshot_again_changes_nothing_but_when_postings_were_seen(
    api: httpx.AsyncClient,
) -> None:
    await ingested(api, pulled("p1"), pulled("p2"))
    before = await board_postings(api)

    came_to = await ingested(api, pulled("p1"), pulled("p2"))

    assert came_to == {"new": 0, "changed": 0, "unchanged": 2, "reopened": 0, "closed": 0}
    after = await board_postings(api)
    assert after["p1"]["last_seen_at"] > before["p1"]["last_seen_at"]
    assert without_last_seen(after) == without_last_seen(before)


def without_last_seen(postings: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {key: {**posting, "last_seen_at": None} for key, posting in postings.items()}


async def test_a_posting_listed_twice_in_a_snapshot_is_stored_once(api: httpx.AsyncClient) -> None:
    came_to = await ingested(api, pulled("p1"), pulled("p1"))

    assert came_to["new"] == 1
    assert len((await api.get("/api/job-postings")).json()) == 1


async def test_two_snapshots_of_a_board_at_once_store_each_posting_once(
    api: httpx.AsyncClient,
) -> None:
    both = await asyncio.gather(ingested(api, *many(20)), ingested(api, *many(20)))

    assert sorted(came_to["new"] for came_to in both) == [0, 20]
    assert len(await open_ids(api)) == 20


async def test_the_same_posting_id_on_two_boards_is_two_postings(api: httpx.AsyncClient) -> None:
    await watched(api, "https://jobs.lever.co/globex")

    await ingested(api, pulled("p1"))
    await ingested(api, pulled("p1"), ats_board="globex")

    companies = {p["company"] for p in (await api.get("/api/job-postings")).json()}
    assert companies == {"Acme", "Globex"}


async def test_a_nul_character_does_not_keep_a_board_out(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    await ingested(
        api, pulled("p1", description="Build\x00 pipelines.", raw_payload={"a": ["x\x00"]})
    )

    first = (await board_postings(api))["p1"]
    assert (await in_full(api, first))["description"] == "Build pipelines."
    assert raw_payload(settings, "p1") == {"a": ["x"]}


# Updating a stored posting


@pytest.mark.parametrize(
    "edit",
    [
        {"title": "Senior Data Engineer"},
        {"location_text": "Boston, MA"},
        {"description": "Build pipelines in Python."},
    ],
)
async def test_a_changed_posting_has_its_envelope_overwritten(
    api: httpx.AsyncClient, settings: Settings, edit: dict[str, Any]
) -> None:
    await ingested(api, pulled("p1", workplace_type="hybrid"))
    before = await in_full(api, (await board_postings(api))["p1"])
    changed = {
        **edit,
        "workplace_type": "remote",
        "ats_published_at": "2026-12-01T00:00:00Z",
        "raw_payload": {"v": 2},
    }

    came_to = await ingested(api, pulled("p1", **changed))

    assert (came_to["changed"], came_to["unchanged"]) == (1, 0)
    after = await in_full(api, (await board_postings(api))["p1"])
    assert {**after, "last_seen_at": None} == {
        **before,
        **edit,
        "workplace_type": "remote",
        "ats_published_at": "2026-12-01T00:00:00Z",
        "last_seen_at": None,
    }
    assert raw_payload(settings, "p1") == {"v": 2}


async def test_a_changed_posting_loses_a_workplace_type_the_ats_does_not_give(
    api: httpx.AsyncClient,
) -> None:
    await ingested(api, pulled("p1", workplace_type="hybrid"))

    await ingested(api, pulled("p1", description="Rewritten.", workplace_type=None))

    assert (await board_postings(api))["p1"]["workplace_type"] is None


async def test_an_unchanged_posting_only_has_its_raw_payload_refreshed(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    await ingested(api, pulled("p1", workplace_type="hybrid"))
    before = await board_postings(api)

    # The published date is no part of what makes a posting changed
    came_to = await ingested(
        api,
        pulled(
            "p1",
            workplace_type=None,
            ats_published_at="2026-12-01T00:00:00Z",
            raw_payload={"v": 2},
        ),
    )

    assert (came_to["changed"], came_to["unchanged"]) == (0, 1)
    assert without_last_seen(await board_postings(api)) == without_last_seen(before)
    assert raw_payload(settings, "p1") == {"v": 2}


# The company's name


async def test_the_boards_own_name_renames_the_company_and_its_postings(
    api: httpx.AsyncClient,
) -> None:
    await ingested(api, pulled("p1"))

    await ingested(api, pulled("p1"), pulled("p2"), board_name=" Acme Robotics ")

    assert (await entry(api))["company_name"] == "Acme Robotics"
    assert (await entry(api))["user_renamed"] is False
    assert {p["company"] for p in (await board_postings(api)).values()} == {"Acme Robotics"}


async def test_the_boards_own_name_never_replaces_the_users(api: httpx.AsyncClient) -> None:
    await rename(api, (await entry(api))["id"], "ACME")

    await ingested(api, pulled("p1"), board_name="Acme Robotics")

    assert (await entry(api))["company_name"] == "ACME"
    assert (await board_postings(api))["p1"]["company"] == "ACME"


async def test_a_snapshot_without_a_board_name_keeps_the_entrys(api: httpx.AsyncClient) -> None:
    for board_name in (None, "  "):
        await ingested(api, pulled("p1"), board_name=board_name)

        assert (await entry(api))["company_name"] == "Acme"


# Closing and reopening


async def test_a_complete_snapshot_closes_the_postings_it_no_longer_contains(
    api: httpx.AsyncClient,
) -> None:
    await ingested(api, *many(6))

    came_to = await ingested(api, *many(4))

    assert came_to == {"new": 0, "changed": 0, "unchanged": 4, "reopened": 0, "closed": 2}
    assert await open_ids(api) == {"p0", "p1", "p2", "p3"}


async def test_closing_a_board_leaves_other_boards_and_manual_entries_alone(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    await watched(api, "https://jobs.lever.co/globex")
    await ingested(api, pulled("theirs"), ats_board="globex")
    await ingested(api, pulled("ours"))
    with psycopg.connect(settings.database_url) as conn:
        conn.execute(
            "INSERT INTO job_postings (owner_id, source, source_posting_id, company, title,"
            " description, content_hash, url) SELECT owner_id, 'manual', 'm', company, title,"
            " description, content_hash, 'https://jobs.example.com/by-hand'"
            " FROM job_postings WHERE ats_posting_id = 'ours'"
        )

    await ingested(api)

    assert await open_ids(api) == {"theirs", "by-hand"}


async def test_an_incomplete_snapshot_closes_nothing(api: httpx.AsyncClient) -> None:
    await ingested(api, *many(3))

    assert (await ingested(api, *many(1), complete=False))["closed"] == 0
    for _ in range(3):
        assert (await ingested(api, complete=False))["closed"] == 0

    assert len(await open_ids(api)) == 3


async def test_a_closed_posting_that_reappears_is_reopened(api: httpx.AsyncClient) -> None:
    await ingested(api, *many(3))
    await ingested(api, *many(1))
    before = await board_postings(api)
    assert before["p1"]["closed_at"] is not None

    came_to = await ingested(api, *many(2), pulled("p2", title="Rewritten"))

    assert came_to == {"new": 0, "changed": 1, "unchanged": 2, "reopened": 2, "closed": 0}
    after = await board_postings(api)
    assert await open_ids(api) == {"p0", "p1", "p2"}
    assert after["p1"]["id"] == before["p1"]["id"]
    assert after["p1"]["created_at"] == before["p1"]["created_at"]


async def test_a_posting_still_missing_keeps_the_date_it_closed_on(api: httpx.AsyncClient) -> None:
    await ingested(api, *many(2))
    await ingested(api, *many(1))
    closed_at = (await board_postings(api))["p1"]["closed_at"]

    assert (await ingested(api, *many(1)))["closed"] == 0

    assert (await board_postings(api))["p1"]["closed_at"] == closed_at


# The empty-snapshot guard


async def test_a_board_with_under_5_open_postings_closes_on_the_first_empty_snapshot(
    api: httpx.AsyncClient,
) -> None:
    await ingested(api, *many(4))

    assert (await ingested(api))["closed"] == 4

    assert await open_ids(api) == set()


async def test_a_board_with_5_open_postings_closes_on_the_second_empty_snapshot_in_a_row(
    api: httpx.AsyncClient,
) -> None:
    await ingested(api, *many(5))

    assert (await ingested(api))["closed"] == 0
    assert len(await open_ids(api)) == 5
    assert (await ingested(api))["closed"] == 5

    assert await open_ids(api) == set()


async def test_an_empty_snapshot_submitted_again_counts_once(api: httpx.AsyncClient) -> None:
    await ingested(api, *many(5))

    for _ in range(3):
        assert (await ingested(api, pull_id="monday"))["closed"] == 0

    assert (await ingested(api, pull_id="tuesday"))["closed"] == 5


@pytest.mark.parametrize("complete", [True, False])
async def test_a_snapshot_with_postings_between_two_empty_ones_starts_the_count_again(
    api: httpx.AsyncClient, complete: bool
) -> None:
    await ingested(api, *many(5))
    await ingested(api)
    await ingested(api, *many(5), complete=complete)

    assert (await ingested(api))["closed"] == 0


async def test_a_failed_pull_between_two_empty_snapshots_neither_counts_nor_resets(
    api: httpx.AsyncClient,
) -> None:
    await ingested(api, *many(5))
    await ingested(api)
    await report(api)
    assert len(await open_ids(api)) == 5

    assert (await ingested(api))["closed"] == 5


async def test_an_empty_snapshot_retried_after_the_user_closed_a_posting_closes_nothing(
    api: httpx.AsyncClient,
) -> None:
    await ingested(api, *many(5))
    await ingested(api, pull_id="monday")
    await close_by_hand(api, "p0")  # under the guard's 5 now

    assert (await ingested(api, pull_id="monday"))["closed"] == 0
    assert await open_ids(api) == {"p1", "p2", "p3", "p4"}

    assert (await ingested(api, pull_id="tuesday"))["closed"] == 4


async def test_a_retried_snapshot_does_not_undo_what_the_user_did_since(
    api: httpx.AsyncClient,
) -> None:
    await ingested(api, *many(2), pull_id="monday")
    await close_by_hand(api, "p0")
    before = (await board_postings(api), await entry(api))

    retried = await ingested(api, *many(2), pull_id="monday")

    assert retried == {"new": 0, "changed": 0, "unchanged": 0, "reopened": 0, "closed": 0}
    assert (await board_postings(api), await entry(api)) == before
    # The next pull still finds it on the board
    assert (await ingested(api, *many(2), pull_id="tuesday"))["reopened"] == 1


async def close_by_hand(client: httpx.AsyncClient, ats_posting_id: str) -> None:
    posting = (await board_postings(client))[ats_posting_id]
    assert (await client.post(f"/api/job-postings/{posting['id']}/close")).status_code == 200


async def test_only_open_postings_count_toward_the_guard(api: httpx.AsyncClient) -> None:
    await ingested(api, *many(6))
    await ingested(api, *many(4))  # two closed

    assert (await ingested(api))["closed"] == 4


# What is refused


async def test_a_board_not_on_the_watchlist_is_refused(api: httpx.AsyncClient) -> None:
    for ats, ats_board in [("lever", "globex"), ("ashby", "acme"), ("taleo", "acme")]:
        refused = await submit(api, snapshot(pulled("p1"), ats=ats, ats_board=ats_board))
        assert refused.status_code == 409
        assert "not an active Watchlist entry" in refused.json()["detail"]
        for outcome in ("failed", "rate_limited"):
            reported = await report(api, outcome, ats=ats, ats_board=ats_board)
            assert reported.status_code == 409

    assert await board_postings(api) == {}


async def test_a_removed_board_is_refused(api: httpx.AsyncClient) -> None:
    await ingested(api, pulled("p1"))
    await api.delete(f"/api/watchlist/{(await entry(api))['id']}")

    assert (await submit(api, snapshot())).status_code == 409
    assert (await report(api)).status_code == 409
    assert await open_ids(api) == {"p1"}


async def test_a_board_rejected_by_discovery_is_refused(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    with psycopg.connect(settings.database_url) as conn:  # which no API does yet
        conn.execute("UPDATE watchlist_entries SET status = 'rejected_by_discovery'")

    assert (await submit(api, snapshot(pulled("p1")))).status_code == 409
    assert (await report(api)).status_code == 409


async def test_a_broken_board_is_refused_a_snapshot(api: httpx.AsyncClient) -> None:
    await fail(api, 7)

    assert (await submit(api, snapshot(pulled("p1")))).status_code == 409


@pytest.mark.parametrize(
    ("body", "complaint"),
    [
        (snapshot(pulled("p1", description=None)), "p1"),
        (snapshot(pulled("p1", description=None), includes_descriptions=False), "not ingested yet"),
        (snapshot(pulled("p1", title=" ")), "title"),
        (snapshot(pulled("p1", title="\x00")), "title"),
        (snapshot(pulled(" ")), "ats_posting_id"),
        (snapshot(pulled("p1"), pulled("p1\x00")), "ats_posting_id"),
        (snapshot(pulled("p1"), ats_board="acme\x00"), "ats_board"),
        (snapshot(pulled("p1"), pull_id=" "), "pull_id"),
        (snapshot(pulled("p1", workplace_type="office")), "workplace_type"),
        (snapshot(pulled("p1", ats_published_at="2026-12-01T00:00:00")), "ats_published_at"),
        ({"ats": "lever", "ats_board": "acme"}, "postings"),
    ],
)
async def test_a_malformed_snapshot_is_refused_whole(
    api: httpx.AsyncClient, body: dict[str, Any], complaint: str
) -> None:
    refused = await submit(api, body)

    assert refused.status_code == 422
    assert complaint in refused.text
    assert await board_postings(api) == {}
    assert (await entry(api))["last_pull_at"] is None


async def test_a_body_that_is_not_json_is_refused(api: httpx.AsyncClient) -> None:
    assert (await submit_gzipped(api, b"<html>")).status_code == 422


async def test_a_body_that_is_not_the_gzip_it_claims_is_refused(api: httpx.AsyncClient) -> None:
    whole = gzip.compress(json.dumps(snapshot(pulled("p1"))).encode())
    for body in (b"not gzip", whole[:-10], whole + b"more", b""):
        refused = await api.post(
            SNAPSHOTS, content=body, headers={"Content-Encoding": "gzip", **ETL}
        )
        assert refused.status_code == 400

    other = await api.post(SNAPSHOTS, content=whole, headers={"Content-Encoding": "br", **ETL})
    assert other.status_code == 415
    assert await board_postings(api) == {}


async def test_a_snapshot_is_accepted_up_to_150_mb_uncompressed_and_refused_past_it(
    api: httpx.AsyncClient,
) -> None:
    body = json.dumps(snapshot(pulled("p1"))).encode()

    assert (await submit_gzipped(api, body.ljust(150 * MB))).status_code == 200
    over = await submit_gzipped(api, body.ljust(150 * MB + 1))

    assert over.status_code == 413
    assert "150 MB" in over.json()["detail"]


async def test_a_snapshot_past_the_limit_is_refused_without_decompressing_the_rest(
    api: httpx.AsyncClient,
) -> None:
    compressed = bytearray(gzip.compress(b" " * (160 * MB)))
    compressed[-8] ^= 0xFF  # its checksum is wrong, which only shows once all is decompressed

    refused = await api.post(
        SNAPSHOTS, content=bytes(compressed), headers={"Content-Encoding": "gzip", **ETL}
    )

    assert refused.status_code == 413


async def test_the_credential_is_checked_before_the_body_is_read(api: httpx.AsyncClient) -> None:
    refused = await submit_gzipped(api, b" " * (150 * MB + 1), headers={})

    assert refused.status_code == 401


# The record of each pull


async def test_an_entry_shows_no_pull_before_its_first(api: httpx.AsyncClient) -> None:
    shown = await entry(api)

    assert shown["last_pull_at"] is shown["last_pull_status"] is shown["last_pull_error"] is None


async def test_the_first_successful_pull_verifies_the_entry(api: httpx.AsyncClient) -> None:
    await report(api, "failed", "Lever answered 500")
    failed = await entry(api)
    assert (failed["verified"], failed["status"]) == (False, "active")
    assert (failed["last_pull_status"], failed["last_pull_error"]) == (
        "failed",
        "Lever answered 500",
    )
    assert failed["last_pull_at"] is not None

    await ingested(api, pulled("p1"))

    shown = await entry(api)
    assert (shown["verified"], shown["last_pull_status"]) == (True, "ok")
    assert shown["last_pull_error"] is None
    assert shown["last_pull_at"] > failed["last_pull_at"]
    assert [e["verified"] for e in (await etl_watchlist(api)).json()] == [True]


async def test_a_rate_limited_pull_is_only_recorded(api: httpx.AsyncClient) -> None:
    await ingested(api, pulled("p1"))

    for _ in range(10):
        assert (await report(api, "rate_limited", "Too Many Requests")).status_code == 204

    shown = await entry(api)
    assert (shown["status"], shown["verified"]) == ("active", True)
    assert (shown["last_pull_status"], shown["last_pull_error"]) == (
        "rate_limited",
        "Too Many Requests",
    )
    assert await open_ids(api) == {"p1"}


@pytest.mark.parametrize("outcome", ["failed", "rate_limited"])
async def test_an_outcome_reported_again_changes_nothing(
    api: httpx.AsyncClient, outcome: str
) -> None:
    await report(api, outcome, "The first", pull_id="monday")
    recorded = await entry(api)

    assert (await report(api, outcome, "The first", pull_id="monday")).status_code == 204
    assert await entry(api) == recorded

    await report(api, outcome, "The second", pull_id="tuesday")
    updated = await entry(api)
    assert updated["last_pull_error"] == "The second"
    assert updated["last_pull_at"] > recorded["last_pull_at"]


async def test_an_outcome_the_contract_does_not_name_is_refused(api: httpx.AsyncClient) -> None:
    assert (await report(api, "ok")).status_code == 422
    assert (await report(api, "failed", " ")).status_code == 422


# Broken boards


async def test_the_seventh_failed_pull_in_a_row_breaks_the_board_and_closes_its_postings(
    api: httpx.AsyncClient,
) -> None:
    await ingested(api, *many(2))
    await ingested(api, *many(1))
    closed_before = (await board_postings(api))["p1"]["closed_at"]

    await fail(api, 6)
    assert (await entry(api))["status"] == "active"
    assert await open_ids(api) == {"p0"}
    await fail(api, 1)

    broken = await entry(api)
    assert (broken["status"], broken["last_pull_status"]) == ("broken", "failed")
    assert (await etl_watchlist(api)).json() == []
    postings = await board_postings(api)
    assert postings["p0"]["closed_at"] == broken["last_pull_at"]
    assert postings["p1"]["closed_at"] == closed_before


async def test_a_failure_reported_again_counts_once(api: httpx.AsyncClient) -> None:
    for _ in range(10):
        assert (await report(api, pull_id="first")).status_code == 204
    assert (await entry(api))["status"] == "active"

    await fail(api, 5)
    assert (await entry(api))["status"] == "active"
    await report(api, pull_id="seventh")
    broken = await entry(api)
    assert broken["status"] == "broken"

    # The report that broke it, sent again because its answer was lost
    for outcome in ("failed", "rate_limited"):
        assert (await report(api, outcome, pull_id="seventh")).status_code == 204
        assert await entry(api) == broken


async def test_the_failure_that_broke_a_board_does_not_count_again_after_another_try(
    api: httpx.AsyncClient,
) -> None:
    await fail(api, 6)
    await report(api, pull_id="seventh")
    await paste_it_again(api)

    await report(api, pull_id="seventh")
    await fail(api, 6)

    assert (await entry(api))["status"] == "active"
    await fail(api, 1)
    assert (await entry(api))["status"] == "broken"


@pytest.mark.parametrize("outcome", ["failed", "rate_limited"])
async def test_a_pull_whose_snapshot_was_stored_stays_a_success(
    api: httpx.AsyncClient, outcome: str
) -> None:
    # An earlier attempt's report sent again, or the snapshot's answer lost
    await report(api, outcome, pull_id="monday")
    await ingested(api, pulled("p1"), pull_id="monday")
    stored = await entry(api)
    assert stored["last_pull_status"] == "ok"

    assert (await report(api, outcome, pull_id="monday")).status_code == 204

    assert await entry(api) == stored


async def test_a_pull_that_fails_then_succeeds_when_retried_is_a_success(
    api: httpx.AsyncClient,
) -> None:
    await fail(api, 5)
    await report(api, pull_id="sixth")

    await ingested(api, pulled("p1"), pull_id="sixth")

    assert (await entry(api))["last_pull_status"] == "ok"
    await fail(api, 6)
    assert (await entry(api))["status"] == "active"


async def test_a_successful_pull_starts_the_count_of_failures_again(api: httpx.AsyncClient) -> None:
    await fail(api, 6)
    await ingested(api, pulled("p1"))

    await fail(api, 6)

    assert (await entry(api))["status"] == "active"
    await fail(api, 1)
    assert (await entry(api))["status"] == "broken"


async def test_a_rate_limited_pull_does_not_start_the_count_of_failures_again(
    api: httpx.AsyncClient,
) -> None:
    await fail(api, 6)
    await report(api, "rate_limited", "Too Many Requests")

    await fail(api, 1)

    assert (await entry(api))["status"] == "broken"


async def paste_it_again(client: httpx.AsyncClient) -> None:
    assert (await paste(client, ACME)).status_code == 201


async def rediscover_it(client: httpx.AsyncClient) -> None:
    [search_id] = await searches_for(client, "remote")
    came_to = await filed(client, search_id, result(f"{ACME}/not-a-posting"))
    assert came_to == {"companies_added": 0, "companies_over_limit": 0, "leads": 0, "dropped": 0}


@pytest.mark.parametrize("give_another_try", [paste_it_again, rediscover_it])
async def test_a_broken_board_found_again_gets_another_try_from_scratch(
    api: httpx.AsyncClient, give_another_try: Any
) -> None:
    await ingested(api, pulled("p1"))
    added = await entry(api)
    await fail(api, 7)

    await give_another_try(api)

    again = await entry(api)
    assert (again["id"], again["origin"]) == (added["id"], "manual")
    assert (again["status"], again["verified"]) == ("active", False)
    assert [e["ats_board"] for e in (await etl_watchlist(api)).json()] == ["acme"]
    # Its failures are counted afresh, and a pull reopens what is still on the board
    await fail(api, 6)
    assert (await entry(api))["status"] == "active"
    assert (await ingested(api, pulled("p1")))["reopened"] == 1
    assert (await entry(api))["verified"] is True


async def test_rediscovery_never_brings_back_a_broken_board_the_user_removed(
    api: httpx.AsyncClient,
) -> None:
    await fail(api, 7)
    await api.delete(f"/api/watchlist/{(await entry(api))['id']}")

    await rediscover_it(api)

    assert await watchlist(api) == []
    assert (await etl_watchlist(api)).json() == []


async def test_rediscovery_leaves_a_working_board_as_it_is(api: httpx.AsyncClient) -> None:
    await ingested(api, pulled("p1"))
    await fail(api, 6)
    before = await entry(api)

    await rediscover_it(api)

    assert await entry(api) == before
    await fail(api, 1)
    assert (await entry(api))["status"] == "broken"
