"""Monthly Caps, as `discovery` meets them: the ETL is handed only the Search Runs that fit in
what is left of each search provider's cap, never makes more requests on a run than it holds,
retries included, and reports each run's requests once, however often a report is sent."""

import asyncio
import json
from datetime import UTC, date, datetime
from typing import Any

import httpx2
import psycopg
import pytest
from conftest import Etl
from job_scout.config import Settings
from test_discovery import (
    FakeBrave,
    FakeSerper,
    discover,
    hit,
    queries,
    query,
    save_keys,
    searches_for,
    serper_page,
    set_pages,
    support,
)

from job_scout_etl import tasks
from job_scout_etl.search_providers import ATTEMPTS

GREENHOUSE = "job-boards.greenhouse.io"
OLD_GREENHOUSE = "boards.greenhouse.io"


@pytest.fixture
def serper(etl: Etl) -> FakeSerper:
    return FakeSerper(etl)


@pytest.fixture
def brave(etl: Etl) -> FakeBrave:
    return FakeBrave(etl)


async def usage(user: httpx2.AsyncClient) -> dict[str, dict[str, Any]]:
    """What each search provider used of its Monthly Cap this month, as Settings and the
    Searches screen show it."""
    response = await user.get("/api/search-providers/usage")
    assert response.status_code == 200, response.text
    return {each["search_provider"]: each for each in response.json()}


async def leave(user: httpx2.AsyncClient, provider: str, requests: int) -> None:
    """Set the search provider's Monthly Cap so that `requests` are left of it this month."""
    used = (await usage(user))[provider]
    response = await user.put(
        f"/api/settings/search-providers/{provider}/monthly-cap",
        json={"monthly_cap": used["requests"] + used["held"] + requests},
    )
    assert response.status_code == 200, response.text


def a_month_passes(settings: Settings) -> None:
    """Everything counted so far happened 32 days earlier: always in an earlier month."""
    with psycopg.connect(settings.database_url) as conn:
        for table, column in (
            ("search_runs", "ran_at"),
            ("search_run_leases", "handed_out_at"),
            ("search_key_checks", "checked_at"),
        ):
            conn.execute(
                f"UPDATE {table} SET {column} = {column} - interval '32 days'"  # noqa: S608
            )


def recorded(settings: Settings) -> list[tuple[Any, ...]]:
    """Each Search Run recorded: its run id, provider, host, requests, status and pages."""
    with psycopg.connect(settings.database_url) as conn:
        return conn.execute(
            "SELECT run_id, search_provider, host, requests, status, pages FROM search_runs"
            " ORDER BY id"
        ).fetchall()


def greenhouse(n: int) -> dict[str, Any]:
    return hit(f"https://job-boards.greenhouse.io/company{n}/jobs/{4000000 + n}", f"Job {n}")


def a_serper_report(request: httpx2.Request) -> bool:
    return bool(json.loads(request.content)["provider"] == "serper")


def next_month(today: date) -> date:
    return date(today.year + today.month // 12, today.month % 12 + 1, 1)


async def test_two_discovery_runs_at_once_share_no_cap_and_a_run_is_charged_once_for_its_requests(
    etl: Etl,
    user: httpx2.AsyncClient,
    serper: FakeSerper,
    brave: FakeBrave,
    webapp_settings: Settings,
) -> None:
    await support(user, "greenhouse")
    await searches_for(user, "remote")
    await save_keys(user, serper="serper-key", brave="brave-key")
    # Two six-page runs are due on Serper, one on each Greenhouse host: room for one
    await leave(user, "serper", 6)
    before = (await usage(user))["serper"]["requests"]
    # Whichever is handed out reads a full first page, then gets three 500s on the second
    for host in (GREENHOUSE, OLD_GREENHOUSE):
        serper.answer_next(
            query("remote", host),
            serper_page(*[greenhouse(n) for n in range(10)]),
            *[httpx2.Response(500)] * ATTEMPTS,
        )
    # The answers to both of its reports are lost, so each is sent again
    for path in ("/api/etl/searches/failures", "/api/etl/searches/results"):
        etl.webapp.fail_next(httpx2.ReadTimeout("lost"), path=path, matching=a_serper_report)

    first, second = await asyncio.gather(discover(etl), discover(etl))

    # One Serper run between them, and Brave on both hosts
    assert len(queries(serper.asked)) == 1
    (asked,) = queries(serper.asked)
    assert len(serper.asked) == 1 + ATTEMPTS
    assert sorted(queries(brave.asked)) == sorted(
        [query("remote", GREENHOUSE), query("remote", OLD_GREENHOUSE)]
    )
    assert first.failed + second.failed == 1
    serper_runs = [run for run in recorded(webapp_settings) if run[1] == "serper"]
    # Its requests, and the one page it read
    assert [(run[3], run[4], run[5]) for run in serper_runs] == [(1 + ATTEMPTS, "failed", 1)]
    after = (await usage(user))["serper"]
    assert after["requests"] - before == 1 + ATTEMPTS
    assert (after["held"], after["left"]) == (0, 2)

    # Two left: the other six-page run waits, and Settings and the Searches screen, which
    # read the same answer, say so and until when
    serper.asked.clear()
    assert await discover(etl) == tasks.Discovered(searches=0, failed=0)
    assert serper.asked == []
    stopped = (await usage(user))["serper"]
    assert (stopped["stopped"], stopped["run_pages"]) == (True, 6)
    assert stopped["resumes_on"] == next_month(datetime.now(UTC).date()).isoformat()
    assert (await usage(user))["brave"]["stopped"] is False

    # The next month the run that waited is run, after the failed one is tried again
    a_month_passes(webapp_settings)
    serper.finds(asked, greenhouse(1))  # one page, one request
    await discover(etl)
    assert sorted(queries(serper.asked)) == sorted(
        [query("remote", GREENHOUSE), query("remote", OLD_GREENHOUSE)]
    )
    assert asked in queries(serper.asked)


@pytest.mark.parametrize("pages", [1, 2])
async def test_a_run_makes_no_more_requests_than_it_holds_retries_included(
    etl: Etl,
    user: httpx2.AsyncClient,
    serper: FakeSerper,
    webapp_settings: Settings,
    pages: int,
) -> None:
    await support(user, "lever")
    await searches_for(user, "remote")
    await save_keys(user, serper="serper-key")
    await set_pages(user, "serper", pages)
    q = query("remote", "jobs.lever.co")
    serper.answer_next(q, *[httpx2.Response(503)] * ATTEMPTS)

    assert await discover(etl) == tasks.Discovered(searches=1, failed=1)

    # It stopped at its pages' worth of requests, however many attempts a page may take
    assert len(serper.asked) == pages
    ((_, _, _, requests, status, _),) = recorded(webapp_settings)
    assert (requests, status) == (pages, "failed")
    assert (await usage(user))["serper"]["held"] == 0


async def test_an_empty_first_page_with_no_request_left_to_ask_again_is_what_the_run_found(
    etl: Etl, user: httpx2.AsyncClient, serper: FakeSerper, webapp_settings: Settings
) -> None:
    await support(user, "lever")
    await searches_for(user, "remote")
    await save_keys(user, serper="serper-key")
    await set_pages(user, "serper", 1)
    q = query("remote", "jobs.lever.co")
    serper.answer_next(q, httpx2.Response(200, json={"organic": []}))

    assert await discover(etl) == tasks.Discovered(searches=1, failed=0)

    assert len(serper.asked) == 1
    ((_, _, _, requests, status, pages),) = recorded(webapp_settings)
    assert (requests, status, pages) == (1, "ok", 1)
