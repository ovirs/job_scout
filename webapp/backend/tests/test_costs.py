"""The Costs page: what a calendar month (UTC) cost per LLM Provider, per step split into
automatic and user-started work, and per day for Evaluations; what each ATS's First Run cost;
and the requests each Search Provider used, against its Monthly Cap. This month, or a past
one. Then what Discovery found for its requests, in the last 30 days and all time."""

import asyncio
import json
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import psycopg
import pytest
from board_helpers import board_postings, ingested, pulled, snapshot, submit
from test_discovery import a_search, filed, result
from test_etl_api import report_adapters
from test_llm_usage import (
    api,  # noqa: F401  # a fixture
    discovered,
    pull,
    queue_automatic,
    run_sql,
)
from test_monthly_caps import LEVER, a_month_passes, lever_on_serper, report, set_cap
from test_screening import add_google_key, noul
from test_search_frequencies import days_pass
from test_searches import GREENHOUSE, due, report_failure, search_run
from test_watchlist import WAVE_1, watched, watchlist

from job_scout.config import Settings
from job_scout.llm.decisions import DecisionRequest
from job_scout.llm.fake import FakeLlm
from job_scout.months import month_of, next_month, start
from job_scout.owners import LOCAL_USER_ID
from job_scout.runtime import Runtime

RunTasks = Callable[[], Awaitable[None]]

NOTHING = {"calls": 0, "cost": 0, "unknown_cost_calls": 0}


async def costs(client: httpx.AsyncClient, month: str | None = None) -> dict[str, Any]:
    response = await client.get("/api/costs", params={} if month is None else {"month": month})
    assert response.status_code == 200, response.text
    found: dict[str, Any] = response.json()
    return found


def called(settings: Settings, at: str | datetime, cost: float | None, **fields: Any) -> None:
    """A call recorded as made then, at that cost (None while unknown): a user-started
    Evaluation on Claude, unless told otherwise."""
    call = {
        "owner_id": LOCAL_USER_ID,
        "provider": "anthropic",
        "model": "a-model",
        "requested_model": "a-model",
        "step": "evaluation",
        "called_at": at,
        "outcome": "ok",
        "job_posting_id": None,
        "automatic": False,
        "first_run": False,
        "input_tokens": 1,
        "cache_read_tokens": 0,
        "output_tokens": 1,
        "cost": cost,
        **fields,
    }
    names = ", ".join(call)
    values = ", ".join(f"%({name})s" for name in call)
    run_sql(settings, f"INSERT INTO llm_calls ({names}) VALUES ({values})", **call)  # noqa: S608


def spent(calls: int, cost: float | None, unknown: int = 0) -> dict[str, Any]:
    return {"calls": calls, "cost": cost, "unknown_cost_calls": unknown}


def provider_cost(provider: str, cost: dict[str, Any]) -> dict[str, Any]:
    """A Provider's row, all of whose calls count toward its cap, which is the default."""
    return {"provider": provider, **cost, "toward_cap": cost, "monthly_cap": 25}


# The LLM Providers and the steps


async def test_a_month_is_summed_per_provider_and_per_step_automatic_apart_from_user_started(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    called(settings, "2026-06-03T10:00Z", 0.1, automatic=True)
    called(settings, "2026-06-04T10:00Z", 0.2, automatic=True, outcome="malformed")
    called(settings, "2026-06-04T11:00Z", 0.4)
    called(settings, "2026-06-05T10:00Z", 0.03, provider="google", step="screening", automatic=True)
    called(settings, "2026-06-06T10:00Z", 1.5, provider="openai", step="cover_letter")

    june = await costs(client, "2026-06-01")

    assert june["month"] == "2026-06-01"
    assert june["total"] == spent(5, 2.23)
    assert june["providers"] == [
        provider_cost("anthropic", spent(3, 0.7)),
        provider_cost("google", spent(1, 0.03)),
        provider_cost("openai", spent(1, 1.5)),
    ]
    assert june["steps"] == [
        {"step": "cover_letter", "automatic": NOTHING, "user_started": spent(1, 1.5)},
        {"step": "evaluation", "automatic": spent(2, 0.3), "user_started": spent(1, 0.4)},
        {"step": "screening", "automatic": spent(1, 0.03), "user_started": NOTHING},
    ]


async def test_a_month_holds_the_calls_from_its_first_moment_to_its_last_in_utc(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    called(settings, "2026-11-30T23:59:59.999Z", 1)
    called(settings, "2026-12-01T00:00Z", 2)
    called(settings, "2026-12-31T19:30-04:00", 4)  # 23:30 in UTC
    called(settings, "2026-12-31T20:00-04:00", 8)  # midnight in UTC
    called(settings, "2026-12-15T00:00Z", 16, owner_id=uuid.uuid4())  # another owner's

    assert (await costs(client, "2026-12-01"))["total"] == spent(2, 6)
    assert (await costs(client, "2026-11-01"))["total"] == spent(1, 1)


async def test_an_unknown_cost_is_counted_apart_and_is_not_zero(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    called(settings, "2026-06-03T10:00Z", None)
    called(settings, "2026-06-04T10:00Z", 0.5, provider="openai")
    called(settings, "2026-06-04T10:00Z", None, provider="openai")
    called(settings, "2026-06-05T10:00Z", 0, provider="google")

    june = await costs(client, "2026-06-01")

    assert june["total"] == spent(4, 0.5, unknown=2)
    assert june["providers"] == [
        provider_cost("anthropic", spent(1, None, unknown=1)),
        provider_cost("google", spent(1, 0)),
        provider_cost("openai", spent(2, 0.5, unknown=1)),
    ]
    assert june["evaluation_days"][0] == {"day": "2026-06-03", **spent(1, None, unknown=1)}


# Evaluations by day


async def test_evaluations_are_summed_by_utc_day_leaving_out_days_and_steps_without_one(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    called(settings, "2026-06-03T00:00Z", 0.1, automatic=True)
    called(settings, "2026-06-03T19:59-04:00", 0.2, provider="openai")
    called(settings, "2026-06-03T20:00-04:00", 0.4)  # the 4th in UTC
    called(settings, "2026-06-05T10:00Z", 0.8, step="extraction")
    called(settings, "2026-06-30T23:59Z", 1.6)

    assert (await costs(client, "2026-06-01"))["evaluation_days"] == [
        {"day": "2026-06-03", **spent(2, 0.3)},
        {"day": "2026-06-04", **spent(1, 0.4)},
        {"day": "2026-06-30", **spent(1, 1.6)},
    ]


# First Runs


async def test_automatic_work_of_a_first_run_counts_for_its_ats_and_work_the_user_starts_does_not(
    api: httpx.AsyncClient,  # noqa: F811
    runtime: Runtime,
    run_queued_tasks: RunTasks,
) -> None:
    await discovered(api, "found")
    await pull(api, "found", "first")
    await pull(api, "found", "first", "later")
    ids = {name: posting["id"] for name, posting in (await board_postings(api)).items()}
    await queue_automatic(runtime, ids["first"], ids["later"])
    await run_queued_tasks()
    await api.post(f"/api/job-postings/{ids['first']}/evaluations")
    await run_queued_tasks()

    found = await costs(api)

    # Each of the fake LLM's calls costs $0.0174 on Claude Opus 5.5
    assert found["steps"] == [
        {
            "step": "evaluation",
            "automatic": spent(2, 0.0348),
            "user_started": spent(1, 0.0174),
        }
    ]
    assert found["first_runs"] == [
        {
            "ats": "lever",
            "label": "Lever",
            "month": spent(1, 0.0174),
            "in_all": spent(1, 0.0174),
        }
    ]


async def test_a_first_run_is_shown_per_ats_in_the_month_and_in_all(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    await report_adapters(client, "lever", "greenhouse")
    await watched(client, "https://jobs.lever.co/acme")
    await watched(client, "https://job-boards.greenhouse.io/acme")
    await ingested(client, pulled("lever"), ats="lever")
    await ingested(client, pulled("greenhouse"), ats="greenhouse")
    ids = {ats: posting["id"] for ats, posting in (await board_postings(client)).items()}
    for at, cost, ats in (
        ("2026-05-31T23:59Z", 1, "lever"),
        ("2026-06-01T00:00Z", 2, "lever"),
        ("2026-06-02T00:00Z", None, "lever"),
        ("2026-07-01T00:00Z", 4, "greenhouse"),
    ):
        called(settings, at, cost, automatic=True, first_run=True, job_posting_id=ids[ats])
    called(settings, "2026-06-02T00:00Z", 8, automatic=True, job_posting_id=ids["lever"])

    assert (await costs(client, "2026-06-01"))["first_runs"] == [
        {
            "ats": "greenhouse",
            "label": "Greenhouse",
            "month": NOTHING,
            "in_all": spent(1, 4),
        },
        {
            "ats": "lever",
            "label": "Lever",
            "month": spent(2, 2, unknown=1),
            "in_all": spent(3, 3, unknown=1),
        },
    ]


async def test_a_call_recorded_while_the_costs_are_read_is_in_all_of_them_or_in_none(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    await report_adapters(client, "lever")
    await watched(client, "https://jobs.lever.co/acme")
    await ingested(client, pulled("found"))
    posting_id = (await board_postings(client))["found"]["id"]

    # The read waits for Discovery's lock between its queries, while the worker records a call
    with psycopg.connect(settings.database_url) as held:
        held.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
            (f"discovery:{LOCAL_USER_ID}",),
        )
        read = asyncio.create_task(costs(client))
        for _ in range(500):
            waiting = held.execute(
                "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted"
                " AND database = (SELECT oid FROM pg_database WHERE datname = current_database())"
            ).fetchone()
            if waiting == (1,):
                break
            await asyncio.sleep(0.01)
        else:
            pytest.fail("the read never waited for Discovery's lock")
        now = datetime.now(UTC)
        called(settings, now, 1, automatic=True, first_run=True, job_posting_id=posting_id)
        held.commit()
        found = await read

    assert (found["total"], found["first_runs"]) == (NOTHING, [])
    after = await costs(client)
    assert after["total"] == after["first_runs"][0]["month"] == spent(1, 1)


# The Search Providers


async def test_requests_are_shown_per_search_provider_against_the_cap_when_one_is_set(
    client: httpx.AsyncClient,
) -> None:
    search_id = await lever_on_serper(client)  # its key check is a request
    (run,) = await due(client)
    await set_cap(client, "serper", 1500)
    await set_cap(client, "brave", None)

    assert (await costs(client))["search_providers"] == [
        {
            "search_provider": "serper",
            "name": "Serper",
            "requests": 1,
            "held": 6,
            "monthly_cap": 1500,
        },
        {
            "search_provider": "brave",
            "name": "Brave",
            "requests": 0,
            "held": 0,
            "monthly_cap": None,
        },
    ]

    reported = search_run(search_id, run_id=run["run_id"], host=LEVER, requests=4)
    await report(client, "results", {**reported, "results": []})

    serper = (await costs(client))["search_providers"][0]
    assert (serper["requests"], serper["held"]) == (5, 0)


async def test_a_past_months_requests_are_its_own(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    search_id = await lever_on_serper(client)
    await report(
        client, "results", {**search_run(search_id, host=LEVER, requests=3), "results": []}
    )
    a_month_passes(settings)
    then = month_of(datetime.now(UTC) - timedelta(days=32))
    await report(
        client, "results", {**search_run(search_id, host=LEVER, requests=2), "results": []}
    )

    past = await costs(client, then.isoformat())
    now = await costs(client)

    assert past["search_providers"][0]["requests"] == 4  # the key check's too
    assert now["search_providers"][0]["requests"] == 2
    # A month nothing but a Search Provider was used in can be chosen too
    assert past["months"][-1] == now["months"][-1] == then.isoformat()


# Choosing a month


async def test_with_nothing_used_yet_this_month_is_shown_and_is_the_only_choice(
    client: httpx.AsyncClient,
) -> None:
    this_month = month_of(datetime.now(UTC)).isoformat()

    found = await costs(client)

    assert (found["month"], found["months"]) == (this_month, [this_month])
    assert found["total"] == NOTHING
    assert found["providers"] == found["steps"] == found["evaluation_days"] == []
    assert found["first_runs"] == []


async def test_every_month_since_the_first_use_can_be_chosen_newest_first(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    this_month = month_of(datetime.now(UTC))
    last_month = month_of(start(this_month) - timedelta(days=1))
    the_one_before = month_of(start(last_month) - timedelta(days=1))
    called(settings, start(the_one_before), 1)
    called(settings, "2020-01-01T00:00Z", 1, owner_id=uuid.uuid4())  # another owner's

    months = [each.isoformat() for each in (this_month, last_month, the_one_before)]
    assert (await costs(client))["months"] == months
    assert (await costs(client, months[1]))["months"] == months


async def test_any_day_of_a_month_names_it(client: httpx.AsyncClient, settings: Settings) -> None:
    called(settings, "2026-06-03T10:00Z", 1)

    june = await costs(client, "2026-06-17")

    assert (june["month"], june["total"]) == ("2026-06-01", spent(1, 1))


@pytest.mark.parametrize(
    "month", [next_month(month_of(datetime.now(UTC))).isoformat(), "9999-12-31", "june"]
)
async def test_a_month_not_begun_or_not_a_month_is_refused(
    client: httpx.AsyncClient, month: str
) -> None:
    assert (await client.get("/api/costs", params={"month": month})).status_code == 422


# What Discovery found for its requests

CHEF = "Pastry Chef"
GREENHOUSE_BOARDS = "boards.greenhouse.io"  # Greenhouse's other search host


def found(requests: int, companies: int, screened_in: int) -> dict[str, int]:
    return {
        "requests": requests,
        "companies_added": companies,
        "companies_screened_in": screened_in,
    }


NONE_FOUND = found(0, 0, 0)


async def discovery_results(client: httpx.AsyncClient) -> dict[str, Any]:
    response = await client.get("/api/costs/discovery")
    assert response.status_code == 200, response.text
    results: dict[str, Any] = response.json()
    return results


@pytest.fixture
async def discovering(client: httpx.AsyncClient, fake_llm: FakeLlm) -> int:
    """Discovery on Wave 1 with a Google key, taking every board it checks for an employer's,
    and screening out the postings of Pastry Chefs alone: its Search's id."""

    def decide(request: DecisionRequest) -> Any:
        if "aggregator" in request.questions:
            return {"aggregator": noul(0.1), "it_services": noul(0.1)}
        return {"title": noul(0.1)} if json.loads(request.input)["title"] == CHEF else {}

    fake_llm.decisions.decide_with(decide)
    await report_adapters(client, *WAVE_1)
    await add_google_key(client)
    return await a_search(client)


async def first_pull(
    client: httpx.AsyncClient, run_queued_tasks: RunTasks, ats: str, board: str, title: str
) -> None:
    """The first pull of a board Discovery found, of one posting, while the worker checks the
    board and screens what is taken in."""
    body = snapshot(pulled(f"{board}-1", title=title), ats=ats, ats_board=board)
    submitted = asyncio.create_task(submit(client, body))
    while not submitted.done():
        await run_queued_tasks()
        await asyncio.sleep(0.01)
    assert (await submitted).status_code == 200
    await run_queued_tasks()


async def test_discovery_is_credited_per_ats_search_provider_and_kind_by_first_finds(
    client: httpx.AsyncClient, run_queued_tasks: RunTasks, discovering: int
) -> None:
    lever = [result(f"https://jobs.lever.co/{board}") for board in ("acme", "beta", "acme-demo")]
    await filed(client, discovering, *lever, host=LEVER, requests=3)
    gamma = result("https://job-boards.greenhouse.io/gamma")
    await filed(client, discovering, gamma, host=GREENHOUSE, provider="brave", requests=2)
    # Gamma found again is credited to the run that found it first
    delta = result("https://boards.greenhouse.io/delta")
    await filed(client, discovering, gamma, delta, host=GREENHOUSE_BOARDS, kind="fresh")
    # A failed run's requests count too
    response = await report_failure(client, discovering, "HTTP 500", host=LEVER, kind="fresh")
    assert response.status_code == 204, response.text
    for ats, board, title in (
        ("lever", "acme", "Data Engineer"),
        ("lever", "beta", CHEF),
        ("lever", "acme-demo", "Data Engineer"),  # rejected as a test board
        ("greenhouse", "gamma", "Data Engineer"),
        ("greenhouse", "delta", CHEF),
    ):
        await first_pull(client, run_queued_tasks, ats, board, title)

    results = await discovery_results(client)

    # Every run ran in the last 30 days
    def both(requests: int, companies: int, screened_in: int) -> dict[str, Any]:
        each = found(requests, companies, screened_in)
        return {"last_30_days": each, "all_time": each}

    assert results["atss"] == [
        {"ats": "greenhouse", "label": "Greenhouse", **both(3, 2, 1)},
        {"ats": "lever", "label": "Lever", **both(4, 2, 1)},
    ]
    assert results["search_providers"] == [
        {"search_provider": "serper", "name": "Serper", **both(5, 3, 1)},
        {"search_provider": "brave", "name": "Brave", **both(2, 1, 1)},
    ]
    assert results["kinds"] == [
        {"kind": "fresh", **both(2, 1, 0)},
        {"kind": "full", **both(5, 3, 2)},
    ]


async def test_a_company_discovery_rejected_counts_once_the_user_adds_it_anyway(
    client: httpx.AsyncClient, run_queued_tasks: RunTasks, discovering: int
) -> None:
    await filed(client, discovering, result("https://jobs.lever.co/acme-demo"), host=LEVER)
    await first_pull(client, run_queued_tasks, "lever", "acme-demo", "Data Engineer")
    (rejected,) = await watchlist(client)
    assert rejected["status"] == "rejected_by_discovery"
    (lever,) = (await discovery_results(client))["atss"]
    assert lever["all_time"] == found(1, 0, 0)

    response = await client.post(f"/api/watchlist/{rejected['id']}/add-anyway")
    assert response.status_code == 200, response.text
    await ingested(client, pulled("p1"), ats_board="acme-demo")
    await run_queued_tasks()

    (lever,) = (await discovery_results(client))["atss"]
    assert lever["all_time"] == found(1, 1, 1)


async def test_the_last_30_days_hold_the_runs_that_ran_in_them_and_what_they_found(
    client: httpx.AsyncClient, settings: Settings, run_queued_tasks: RunTasks, discovering: int
) -> None:
    await filed(client, discovering, result("https://jobs.lever.co/old"), host=LEVER, requests=2)
    await first_pull(client, run_queued_tasks, "lever", "old", "Data Engineer")
    days_pass(settings, 30)
    await filed(client, discovering, result("https://jobs.lever.co/old"), host=LEVER, kind="fresh")
    days_pass(settings, 1)  # the first run ran 31 days ago, the second one
    await filed(client, discovering, result("https://jobs.lever.co/new"), host=LEVER)

    results = await discovery_results(client)

    (lever,) = results["atss"]
    assert lever["last_30_days"] == found(2, 1, 0)
    assert lever["all_time"] == found(4, 2, 1)
    assert results["kinds"] == [
        {"kind": "fresh", "last_30_days": found(1, 0, 0), "all_time": found(1, 0, 0)},
        {"kind": "full", "last_30_days": found(1, 1, 0), "all_time": found(3, 2, 1)},
    ]


async def test_with_no_search_run_yet_discovery_has_found_nothing(
    client: httpx.AsyncClient,
) -> None:
    await report_adapters(client, "lever")
    await watched(client, "https://jobs.lever.co/pasted")  # not Discovery's

    assert await discovery_results(client) == {"atss": [], "search_providers": [], "kinds": []}


async def test_another_owners_search_runs_are_not_counted(
    client: httpx.AsyncClient, discovering: int, settings: Settings
) -> None:
    await filed(client, discovering, result("https://jobs.lever.co/acme"), host=LEVER)
    run_sql(settings, "UPDATE search_runs SET owner_id = %(other)s", other=uuid.uuid4())

    assert await discovery_results(client) == {"atss": [], "search_providers": [], "kinds": []}
