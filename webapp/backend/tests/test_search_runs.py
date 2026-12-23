"""Search Runs: the ETL reports one per Search, search host and Search Provider (Endpoints 5
and 6). Each is recorded once, however often its report is retried; a Watchlist entry keeps the
run that found it and whether that was in its ATS's First Run; and the Searches screen shows
how each Search's latest runs went."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import psycopg
import pytest
from psycopg.rows import dict_row
from test_discovery import (
    a_search,
    boards,
    filed,
    greenhouse,
    result,
    run_sql,
    searches_for,
    set_limit,
    submit,
)
from test_etl_api import report_adapters
from test_screening_rules import REMOTE_US, STAFF, location, saved, set_frequency, title
from test_searches import GREENHOUSE, ids, report_failure, screen

from job_scout import migrations
from job_scout.config import Settings

LEVER = "jobs.lever.co"
OLD_GREENHOUSE = "boards.greenhouse.io"


@pytest.fixture
async def api(client: httpx.AsyncClient) -> httpx.AsyncClient:
    """The API after the ETL reported its adapters: Lever's, searched on one host, and
    Greenhouse's, on two."""
    await report_adapters(client, "greenhouse", "lever")
    return client


def rows(settings: Settings, sql: str) -> list[dict[str, Any]]:
    """What is stored that no API shows yet."""
    with psycopg.connect(settings.database_url, row_factory=dict_row) as conn:
        return conn.execute(sql).fetchall()


def recorded(settings: Settings) -> list[dict[str, Any]]:
    """The Search Runs recorded, in order."""
    return rows(settings, "SELECT * FROM search_runs ORDER BY id")


def first_run_boards(settings: Settings) -> list[str]:
    """The boards on the Watchlist that belong to their ATS's First Run."""
    found = rows(
        settings, "SELECT ats_board FROM watchlist_entries WHERE in_first_run ORDER BY ats_board"
    )
    return [row["ats_board"] for row in found]


def a_day_passes(settings: Settings) -> None:
    for change in (
        "watchlist_entries SET discovered_at = discovered_at - interval '1 day'",
        "search_runs SET ran_at = ran_at - interval '1 day'",
        "first_runs SET ended_on = ended_on - 1, left_out_on = left_out_on - 1",
    ):
        run_sql(settings, f"UPDATE {change} WHERE owner_id = %(owner)s")


def lever(n: int) -> dict[str, Any]:
    return result(f"https://jobs.lever.co/company-{n:03}")


# What is recorded of a run


async def test_a_run_is_recorded_with_what_it_used_and_what_it_came_to(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    await set_limit(api, 2)
    search_id = await a_search(api)
    before = datetime.now(UTC)

    await filed(
        api,
        search_id,
        *(greenhouse(n) for n in range(5)),
        result("https://example.com/careers"),
        run_id="run-1",
        host=GREENHOUSE,
        provider="brave",
        requests=3,
        pages=2,
    )

    (run,) = recorded(settings)
    assert timedelta() <= run.pop("ran_at") - before < timedelta(minutes=1)
    del run["id"], run["owner_id"]
    assert run == {
        "run_id": "run-1",
        "search_id": search_id,
        "host": GREENHOUSE,
        "search_provider": "brave",
        "kind": "full",
        "freshness": "none",
        "requests": 3,
        "pages": 2,
        "results": 6,
        "companies_added": 2,
        "companies_over_limit": 3,
        "status": "ok",
        "error": None,
        "ats_supported": True,
    }


async def test_a_failed_run_is_recorded_with_the_requests_it_used_and_its_error(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    search_id = await a_search(api)

    # NUL, which Postgres cannot store, may come in an error a Search Provider answered
    response = await report_failure(api, search_id, "Serper\x00 answered 429", requests=3)

    assert response.status_code == 204
    (run,) = recorded(settings)
    assert (run["status"], run["error"]) == ("failed", "Serper answered 429")
    assert (run["host"], run["search_provider"], run["requests"]) == (GREENHOUSE, "serper", 3)
    assert (run["results"], run["companies_added"], run["companies_over_limit"]) == (None, 0, 0)
    assert run["ran_at"] is not None


async def test_a_retried_submission_is_counted_once(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    await set_limit(api, 1)
    search_id = await a_search(api)
    run: dict[str, Any] = {"run_id": "run-1", "requests": 2}
    await filed(api, search_id, greenhouse(1), greenhouse(2), **run)
    before = recorded(settings)

    # Even retried once the limit has room again
    await set_limit(api, None)
    retried = await filed(api, search_id, greenhouse(1), greenhouse(2), **run)

    assert retried == {"companies_added": 0, "companies_over_limit": 0, "leads": 0, "dropped": 0}
    assert recorded(settings) == before
    assert await boards(api) == ["company-001"]


async def test_a_retry_that_overlaps_the_first_attempt_is_counted_once(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    search_id = await a_search(api)
    run: dict[str, Any] = {"run_id": "run-1"}

    answers = await asyncio.gather(
        *(filed(api, search_id, greenhouse(1), greenhouse(2), **run) for _ in range(4))
    )

    assert sorted(answer["companies_added"] for answer in answers) == [0, 0, 0, 2]
    assert [run["companies_added"] for run in recorded(settings)] == [2]


async def test_a_failed_run_that_found_something_is_one_run_whatever_is_retried(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    search_id = await a_search(api)
    run: dict[str, Any] = {"run_id": "run-1", "requests": 4}
    await report_failure(api, search_id, "Serper answered 500", **run)
    await report_failure(api, search_id, "Serper answered 500", **run)
    came_to = await filed(api, search_id, greenhouse(1), **run)
    assert came_to["companies_added"] == 1
    before = recorded(settings)

    await filed(api, search_id, greenhouse(1), **run)
    await report_failure(api, search_id, "Serper answered 500", **run)

    assert recorded(settings) == before
    (only,) = before
    assert (only["status"], only["error"]) == ("failed", "Serper answered 500")
    assert (only["requests"], only["results"], only["companies_added"]) == (4, 1, 1)


async def test_runs_are_kept_when_their_search_is_dropped_and_recorded_after_it_is(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    first = await saved(api, [title(STAFF)], [location(REMOTE_US, search_words=["remote"])])
    (search_id,) = (await ids(api)).values()
    await filed(api, search_id, greenhouse(1))
    (staff,) = first["target_titles"]

    await set_frequency(api, staff["id"], "off")
    await filed(api, search_id, greenhouse(2))

    assert await screen(api) == []
    assert [run["search_id"] for run in recorded(settings)] == [search_id, search_id]


@pytest.mark.parametrize(
    "wrong",
    [
        {"run_id": " "},
        {"host": "example.com"},
        {"host": "job-boards.eu.greenhouse.io"},
        {"provider": "bing"},
        {"kind": "partial"},
        {"requests": -1},
        {"requests": None},
        {"pages": -1},
        {"pages": None},
    ],
    ids=str,
)
async def test_a_run_that_makes_no_sense_is_refused_and_not_recorded(
    api: httpx.AsyncClient, settings: Settings, wrong: dict[str, Any]
) -> None:
    search_id = await a_search(api)

    submitted = await submit(api, search_id, greenhouse(1), **wrong)
    failure = await report_failure(api, search_id, "Timed out", **wrong)

    assert (submitted.status_code, failure.status_code) == (422, 422)
    assert recorded(settings) == []
    assert await boards(api) == []


# The run that found a Watchlist entry


async def test_a_watchlist_entry_keeps_the_run_that_found_it_first(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    first, second = await searches_for(api, "remote", "United States")
    await filed(api, first, greenhouse(1), run_id="run-1")
    await filed(api, first, greenhouse(1), run_id="run-2", provider="brave")
    await filed(api, second, greenhouse(1), greenhouse(2), run_id="run-3")
    await api.post("/api/watchlist", json={"url": "https://jobs.lever.co/pasted"})

    found_by = rows(
        settings,
        "SELECT ats_board, run_id FROM watchlist_entries"
        " LEFT JOIN search_runs ON search_runs.id = discovered_by_search_run_id"
        " ORDER BY ats_board",
    )

    assert [tuple(row.values()) for row in found_by] == [
        ("company-001", "run-1"),
        ("company-002", "run-3"),
        ("pasted", None),
    ]


# An ATS's First Run


async def test_a_first_run_covers_its_first_day_and_ends_with_it_when_nothing_was_left(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    search_id = await a_search(api)
    await filed(api, search_id, lever(1), host=LEVER)
    await filed(api, search_id, lever(2), host=LEVER, provider="brave")  # still the same day
    await api.post("/api/watchlist", json={"url": "https://jobs.lever.co/pasted"})
    a_day_passes(settings)

    await filed(api, search_id, lever(3), host=LEVER)

    assert first_run_boards(settings) == ["company-001", "company-002"]


async def test_a_first_run_goes_on_until_a_day_the_limit_leaves_no_company_out(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    await set_limit(api, 2)
    search_id = await a_search(api)
    found = [lever(n) for n in range(5)]
    for _ in range(3):  # two companies a day, and the last one on the third
        await filed(api, search_id, *found, host=LEVER)
        a_day_passes(settings)

    await filed(api, search_id, *found, lever(5), host=LEVER)

    assert await boards(api) == [f"company-{n:03}" for n in range(6)]
    assert first_run_boards(settings) == [f"company-{n:03}" for n in range(5)]


async def test_a_run_that_leaves_companies_out_undoes_the_end_an_earlier_one_made_that_day(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    await set_limit(api, 1)
    search_id = await a_search(api)
    await filed(api, search_id, lever(1), host=LEVER)
    await filed(api, search_id, lever(2), host=LEVER, provider="brave")
    a_day_passes(settings)

    await filed(api, search_id, lever(2), host=LEVER)

    assert first_run_boards(settings) == ["company-001", "company-002"]


async def test_a_first_run_goes_on_until_a_day_every_search_ran_on_every_host_of_the_ats(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    first, second = await searches_for(api, "remote", "United States")
    every = [(search, host) for search in (first, second) for host in (GREENHOUSE, OLD_GREENHOUSE)]
    # The first day one Search does not run on one host; the second, that run fails
    for search, host in every[:3]:
        await filed(api, search, greenhouse(1), host=host)
    a_day_passes(settings)
    for search, host in every[:3]:
        await filed(api, search, greenhouse(2), host=host)
    await report_failure(api, second, "Timed out", host=OLD_GREENHOUSE)
    a_day_passes(settings)
    # The third, it fails on one Search Provider and not on the other
    for search, host in every:
        await filed(api, search, greenhouse(3), host=host)
    await report_failure(api, second, "Timed out", host=OLD_GREENHOUSE, provider="brave")
    a_day_passes(settings)

    await filed(api, first, greenhouse(4))

    assert first_run_boards(settings) == ["company-001", "company-002", "company-003"]


async def test_a_first_run_ends_once_each_search_succeeded_on_each_host_on_whatever_days(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    # Searches run on staggered schedules: one a day, the other not until the third day
    first, second = await searches_for(api, "remote", "United States")
    await filed(api, first, lever(1), host=LEVER)
    a_day_passes(settings)
    await filed(api, first, lever(2), host=LEVER)  # the second Search still to succeed
    a_day_passes(settings)
    await report_failure(api, second, "Timed out", host=LEVER)
    await filed(api, first, lever(3), host=LEVER)  # a failure is no success
    a_day_passes(settings)

    await filed(api, second, lever(4), host=LEVER)  # which ends it, that day
    await filed(api, first, lever(5), host=LEVER)
    a_day_passes(settings)
    await filed(api, second, lever(6), host=LEVER)

    assert first_run_boards(settings) == [f"company-{n:03}" for n in range(1, 6)]


async def test_a_first_run_ends_once_each_host_of_its_ats_had_a_success_on_whatever_days(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    search_id = await a_search(api)
    await filed(api, search_id, greenhouse(1), host=GREENHOUSE)
    a_day_passes(settings)
    await filed(api, search_id, greenhouse(2), host=GREENHOUSE)  # the other host still to come
    a_day_passes(settings)

    await filed(api, search_id, greenhouse(3), host=OLD_GREENHOUSE, provider="brave")
    a_day_passes(settings)
    await filed(api, search_id, greenhouse(4), host=GREENHOUSE)

    assert first_run_boards(settings) == ["company-001", "company-002", "company-003"]


async def test_a_staggered_first_run_stays_open_while_the_limit_leaves_companies_out(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    await set_limit(api, 1)
    first, second = await searches_for(api, "remote", "United States")
    await filed(api, first, lever(1), host=LEVER)
    a_day_passes(settings)
    # Every Search has now succeeded, but the limit leaves a company out that day
    await filed(api, second, lever(2), lever(3), host=LEVER)
    a_day_passes(settings)

    await filed(api, first, lever(3), host=LEVER)  # nothing left out: it ends
    a_day_passes(settings)
    await filed(api, second, lever(4), host=LEVER)

    assert await boards(api) == [f"company-{n:03}" for n in range(1, 5)]
    assert first_run_boards(settings) == ["company-001", "company-002", "company-003"]


async def test_a_first_run_begins_with_the_first_run_on_its_ats_once_it_is_supported(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    # A success while the ATS was unsupported found Leads, not companies: it does not count
    first, second = await searches_for(client, "remote", "United States")
    await filed(client, second, lever(1), host=LEVER)
    a_day_passes(settings)
    await report_adapters(client, "lever")
    await filed(client, first, lever(2), host=LEVER)
    a_day_passes(settings)

    await filed(client, second, lever(3), host=LEVER)  # which ends it
    a_day_passes(settings)
    await filed(client, first, lever(4), host=LEVER)

    assert first_run_boards(settings) == ["company-002", "company-003"]


async def test_a_success_while_the_ats_lost_its_adapter_does_not_count_toward_its_first_run(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    first, second = await searches_for(api, "remote", "United States")
    await filed(api, first, lever(1), host=LEVER)
    a_day_passes(settings)
    await report_adapters(api, "greenhouse")  # Lever's adapter gone for a day
    await filed(api, second, lever(2), host=LEVER)  # Leads at most: no company is added
    a_day_passes(settings)
    await report_adapters(api, "greenhouse", "lever")

    await filed(api, first, lever(3), host=LEVER)  # the second Search still to succeed
    a_day_passes(settings)
    await filed(api, second, lever(4), host=LEVER)  # which ends it
    a_day_passes(settings)
    await filed(api, first, lever(5), host=LEVER)

    assert first_run_boards(settings) == ["company-001", "company-003", "company-004"]


async def test_a_failed_run_does_not_end_the_first_run_with_what_it_had_found(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    search_id = await a_search(api)
    run: dict[str, Any] = {"run_id": "run-1", "host": LEVER}
    await report_failure(api, search_id, "None of Serper's redirects resolved", **run)
    await filed(api, search_id, lever(1), **run)
    a_day_passes(settings)

    await filed(api, search_id, lever(2), host=LEVER)

    assert first_run_boards(settings) == ["company-001", "company-002"]


async def test_results_filed_after_midnight_count_on_the_day_of_their_run(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    await set_limit(api, 1)
    search_id = await a_search(api)
    run: dict[str, Any] = {"run_id": "run-1", "host": LEVER, "provider": "brave"}
    await report_failure(api, search_id, "Brave answered 500", **run)
    await filed(api, search_id, lever(1), host=LEVER)  # which ends the First Run that day
    a_day_passes(settings)

    # It left a company out that day, so the First Run did not end then after all
    await filed(api, search_id, lever(2), lever(3), **run)
    a_day_passes(settings)
    await filed(api, search_id, lever(3), host=LEVER)

    assert first_run_boards(settings) == ["company-001", "company-002", "company-003"]


async def test_a_failed_runs_late_results_leave_an_ended_first_run_ended(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    first = await a_search(api)
    run: dict[str, Any] = {"run_id": "run-1", "host": LEVER, "provider": "brave"}
    await filed(api, first, lever(1), host=LEVER)
    await report_failure(api, first, "Brave answered 500", **run)
    a_day_passes(settings)
    _, added = await searches_for(api, "remote", "New York")

    await filed(api, first, lever(1), **run)
    await filed(api, added, lever(2), host=LEVER)

    assert first_run_boards(settings) == ["company-001"]


async def test_results_filed_late_do_not_hide_a_company_left_out_since(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    await set_limit(api, 1)
    search_id = await a_search(api)
    run: dict[str, Any] = {"run_id": "run-1", "host": LEVER, "provider": "brave"}
    await report_failure(api, search_id, "Brave answered 500", **run)
    a_day_passes(settings)
    await filed(api, search_id, lever(1), lever(2), host=LEVER)
    await filed(api, search_id, lever(3), **run)
    await filed(api, search_id, host=LEVER)
    a_day_passes(settings)

    await filed(api, search_id, lever(2), host=LEVER)

    assert first_run_boards(settings) == ["company-001", "company-002"]


async def test_a_company_left_out_keeps_its_own_atss_first_run_going_wherever_it_was_found(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    await set_limit(api, 1)
    search_id = await a_search(api)
    await filed(api, search_id, greenhouse(1), host=GREENHOUSE)
    await filed(api, search_id, host=OLD_GREENHOUSE)
    await filed(api, search_id, greenhouse(2), host=LEVER)
    # Greenhouse searched again, with nothing new: the company is still to be added
    await filed(api, search_id, greenhouse(1), host=GREENHOUSE, provider="brave")
    a_day_passes(settings)
    await set_limit(api, None)

    await filed(api, search_id, greenhouse(2), lever(3), host=LEVER)

    # Lever's own First Run left nothing out, and ended
    assert await boards(api) == ["company-001", "company-002", "company-003"]
    assert first_run_boards(settings) == ["company-001", "company-002"]


async def test_each_ats_has_its_own_first_run(api: httpx.AsyncClient, settings: Settings) -> None:
    search_id = await a_search(api)
    await filed(api, search_id, lever(1), host=LEVER)
    a_day_passes(settings)

    await filed(api, search_id, lever(2), host=LEVER)
    await filed(api, search_id, greenhouse(3), host=GREENHOUSE)

    assert first_run_boards(settings) == ["company-001", "company-003"]


async def test_a_first_run_does_not_end_while_the_ats_is_unsupported(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    # What it finds then are Leads: its companies are all still to be added
    search_id = await a_search(client)
    await filed(client, search_id, lever(1), host=LEVER)
    a_day_passes(settings)
    await report_adapters(client, "lever")

    await filed(client, search_id, lever(1), host=LEVER)

    assert first_run_boards(settings) == ["company-001"]


async def test_a_search_added_after_a_first_run_ended_does_not_start_it_again(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    first = await a_search(api)
    await filed(api, first, lever(1), host=LEVER)
    a_day_passes(settings)
    _, added = await searches_for(api, "remote", "New York")
    await report_failure(api, first, "Timed out", host=LEVER)

    await filed(api, added, lever(2), host=LEVER)
    a_day_passes(settings)
    await filed(api, added, lever(3), host=LEVER)

    assert first_run_boards(settings) == ["company-001"]


# How each Search last ran


async def last_run(client: httpx.AsyncClient) -> tuple[str | None, str | None]:
    (search,) = (await screen(client))[0]["searches"]
    assert (search["last_run_at"] is None) == (search["last_run_status"] is None)
    return search["last_run_status"], search["last_run_error"]


async def save_key(client: httpx.AsyncClient, search_provider: str) -> None:
    response = await client.put(
        f"/api/settings/search-providers/{search_provider}/key", json={"api_key": "a-key"}
    )
    assert response.status_code == 200, response.text


async def test_a_search_is_shown_failed_while_any_of_its_latest_runs_failed(
    api: httpx.AsyncClient,
) -> None:
    search_id = await a_search(api)
    await report_failure(api, search_id, "Serper answered 500", host=GREENHOUSE)
    await filed(api, search_id, host=LEVER)
    await report_failure(api, search_id, "Brave answered 429", host=LEVER, provider="brave")

    assert await last_run(api) == (
        "failed",
        "Serper answered 500 (on job-boards.greenhouse.io); Brave answered 429 (on jobs.lever.co)",
    )

    await filed(api, search_id, host=GREENHOUSE)
    assert await last_run(api) == ("failed", "Brave answered 429 (on jobs.lever.co)")

    await filed(api, search_id, host=LEVER, provider="brave")
    assert await last_run(api) == ("ok", None)


async def test_a_failure_where_discovery_no_longer_searches_is_not_shown(
    client: httpx.AsyncClient,
) -> None:
    await report_adapters(client, "greenhouse", "lever")
    for search_provider in ("serper", "brave"):
        await save_key(client, search_provider)
    search_id = await a_search(client)
    await filed(client, search_id, host=GREENHOUSE)
    await report_failure(client, search_id, "Serper answered 500", host=LEVER)
    await report_failure(client, search_id, "Brave answered 401", provider="brave")

    await client.delete("/api/settings/search-providers/brave/key")
    assert await last_run(client) == ("failed", "Serper answered 500 (on jobs.lever.co)")

    await report_adapters(client, "greenhouse")
    assert await last_run(client) == ("ok", None)

    # With no Search Provider left, its last runs are all there is to show
    await client.delete("/api/settings/search-providers/serper/key")
    assert (await last_run(client))[0] == "failed"


# What was stored before runs were recorded


async def test_what_discovery_found_before_runs_were_recorded_is_kept_as_its_first_run(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    search_id = await a_search(api)
    await filed(api, search_id, lever(1), host=LEVER)
    await api.post("/api/watchlist", json={"url": "https://jobs.lever.co/pasted"})
    migrations.downgrade(settings.database_url, "0025")
    run_sql(
        settings,
        "UPDATE searches SET last_run_at = now(), last_run_status = 'failed',"
        " last_run_error = 'Serper answered 500' WHERE owner_id = %(owner)s",
    )

    migrations.upgrade(settings.database_url)

    assert first_run_boards(settings) == ["company-001"]
    assert await last_run(api) == ("failed", "Serper answered 500")
    await filed(api, search_id, lever(2), host=LEVER)
    assert first_run_boards(settings) == ["company-001", "company-002"]
    assert await last_run(api) == ("ok", None)
