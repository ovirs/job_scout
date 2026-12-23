"""Fresh Runs and Full Sweeps: a combination's first run is a Full Sweep; on Serper the later
ones are Fresh Runs, with the owner's freshness filter, plus Full Sweeps at their own
frequency; on Brave every run is a Full Sweep. Settings holds the filter, the Full Sweep
frequency and the pages per Search Provider, and refuses a filter shorter than a frequency in
use, from either side."""

import asyncio
from typing import Any

import httpx
import psycopg
import pytest
from test_discovery import filed, run_sql, submit
from test_etl_api import report_adapters
from test_screening_rules import REMOTE_US, STAFF, location, saved, set_frequency
from test_search_frequencies import a_title, days_pass, set_ats, set_provider
from test_search_runs import lever
from test_searches import ask_due, due, report_failure, save_key, screen

from job_scout.config import Settings
from job_scout.owners import LOCAL_USER_ID

LEVER = "jobs.lever.co"


async def serper(client: httpx.AsyncClient) -> dict[str, Any]:
    """Serper, as Settings lists it."""
    response = await client.get("/api/settings/search-providers")
    assert response.status_code == 200
    listed: dict[str, Any] = response.json()[0]
    assert listed["search_provider"] == "serper"
    return listed


async def set_freshness(client: httpx.AsyncClient, freshness: str) -> httpx.Response:
    return await client.put(
        "/api/settings/search-providers/serper/freshness", json={"freshness": freshness}
    )


async def set_full_sweep(client: httpx.AsyncClient, full_sweep: str) -> httpx.Response:
    return await client.put(
        "/api/settings/search-providers/serper/full-sweep", json={"full_sweep": full_sweep}
    )


async def set_pages(client: httpx.AsyncClient, provider: str, pages: int) -> httpx.Response:
    return await client.put(
        f"/api/settings/search-providers/{provider}/pages", json={"pages": pages}
    )


async def kinds_due(client: httpx.AsyncClient) -> list[tuple[str, str, str]]:
    """The Search Runs due, as `(provider, kind, freshness)`, in order."""
    return [(run["provider"], run["kind"], run["freshness"]) for run in await due(client)]


def recorded(settings: Settings) -> list[tuple[Any, ...]]:
    """Each Search Run recorded, in order: its search provider, kind, freshness filter and
    status."""
    with psycopg.connect(settings.database_url) as conn:
        return conn.execute(
            "SELECT search_provider, kind, freshness, status FROM search_runs ORDER BY id"
        ).fetchall()


async def lever_daily(client: httpx.AsyncClient) -> tuple[int, int]:
    """One Search, on Lever alone, every combination daily, through Serper: the Target
    Title's id and the Search's."""
    await report_adapters(client, "lever")
    await set_ats(client, "lever", "daily")
    await save_key(client)
    title_id, (search_id,) = await a_title(client, "remote")
    return title_id, search_id


async def lever_frequency(client: httpx.AsyncClient) -> str:
    listed = (await client.get("/api/settings/atss")).json()
    frequency: str = {each["name"]: each["frequency"] for each in listed}["lever"]
    return frequency


async def ran(client: httpx.AsyncClient, search_id: int, kind: str, freshness: str) -> None:
    await filed(client, search_id, host=LEVER, kind=kind, freshness=freshness)


# What is due, and of what kind


async def test_a_first_run_is_a_full_sweep_and_later_ones_on_serper_fresh_runs(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    _, search_id = await lever_daily(client)
    assert await kinds_due(client) == [("serper", "full", "none")]
    await ran(client, search_id, "full", "none")

    days_pass(settings, 1)

    (run,) = await due(client)
    assert (run["kind"], run["freshness"], run["max_pages"]) == ("fresh", "past_week", 6)
    await ran(client, search_id, "fresh", "past_week")
    assert recorded(settings) == [
        ("serper", "full", "none", "ok"),
        ("serper", "fresh", "past_week", "ok"),
    ]
    assert await due(client) == []


async def test_a_full_sweep_is_due_at_its_own_frequency_however_many_fresh_runs_ran_since(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    _, search_id = await lever_daily(client)
    await ran(client, search_id, "full", "none")
    for _ in range(27):  # four weeks of daily Fresh Runs
        days_pass(settings, 1)
        assert await kinds_due(client) == [("serper", "fresh", "past_week")]
        await ran(client, search_id, "fresh", "past_week")

    days_pass(settings, 1)

    # Four weeks after the last Full Sweep both are due: only the Full Sweep runs
    assert await kinds_due(client) == [("serper", "full", "none")]
    await ran(client, search_id, "full", "none")
    days_pass(settings, 1)
    assert await kinds_due(client) == [("serper", "fresh", "past_week")]


async def test_a_full_sweep_runs_on_its_day_even_when_no_fresh_run_is_due(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    await report_adapters(client, "lever")
    await set_ats(client, "lever", "every_3_days")
    await save_key(client)
    _, (search_id,) = await a_title(client, "remote")
    assert (await set_full_sweep(client, "every_week")).status_code == 200
    await ran(client, search_id, "full", "none")
    days_pass(settings, 3)
    await ran(client, search_id, "fresh", "past_week")
    days_pass(settings, 3)
    await ran(client, search_id, "fresh", "past_week")

    days_pass(settings, 1)

    # A week after the last Full Sweep, though the last Fresh Run was only a day ago
    assert await kinds_due(client) == [("serper", "full", "none")]


async def test_with_full_sweeps_off_only_the_first_run_is_one(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    _, search_id = await lever_daily(client)
    assert (await set_full_sweep(client, "off")).json()["fresh_runs"]["full_sweep"] == "off"
    await ran(client, search_id, "full", "none")
    for _ in range(60):
        days_pass(settings, 1)
        assert await kinds_due(client) == [("serper", "fresh", "past_week")]
        await ran(client, search_id, "fresh", "past_week")


async def test_with_full_sweeps_off_a_run_after_days_without_one_is_still_a_fresh_run(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    _, search_id = await lever_daily(client)
    assert (await set_freshness(client, "past_day")).status_code == 200
    assert (await set_full_sweep(client, "off")).status_code == 200
    await ran(client, search_id, "full", "none")

    days_pass(settings, 2)  # a day Discovery did not run

    assert await kinds_due(client) == [("serper", "fresh", "past_day")]


async def test_a_fresh_run_that_would_not_reach_back_to_the_last_success_is_a_full_sweep(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    _, search_id = await lever_daily(client)
    await ran(client, search_id, "full", "none")
    days_pass(settings, 1)
    await ran(client, search_id, "fresh", "past_week")

    days_pass(settings, 7)
    assert await kinds_due(client) == [("serper", "fresh", "past_week")]

    # Eight days without a run, as when Discovery did not run: a past week's filter would
    # miss one
    days_pass(settings, 1)
    assert await kinds_due(client) == [("serper", "full", "none")]


async def test_with_no_filter_a_fresh_run_asks_for_pages_of_any_age(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    _, search_id = await lever_daily(client)
    assert (await set_freshness(client, "none")).status_code == 200
    await ran(client, search_id, "full", "none")

    days_pass(settings, 20)

    assert await kinds_due(client) == [("serper", "fresh", "none")]


async def test_brave_runs_only_full_sweeps_reading_two_pages_by_default(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    await report_adapters(client, "lever")
    await save_key(client, "brave")
    await set_provider(client, "brave", "daily")
    await set_ats(client, "lever", "daily")
    _, (search_id,) = await a_title(client, "remote")

    for _ in range(3):
        (run,) = await due(client)
        assert (run["provider"], run["kind"], run["freshness"], run["max_pages"]) == (
            "brave",
            "full",
            "none",
            2,
        )
        await filed(client, search_id, host=LEVER, provider="brave")
        days_pass(settings, 1)


async def test_a_failed_full_sweep_suppresses_both_kinds_that_day_and_is_tried_again_next(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    """The issue's regression test: both kinds due on Serper, the Full Sweep fails after one
    page, and the ETL reports the failure and the partial results under one run id, each
    report then sent again."""
    _, search_id = await lever_daily(client)
    await ran(client, search_id, "full", "none")
    for _ in range(27):
        days_pass(settings, 1)
        await ran(client, search_id, "fresh", "past_week")
    days_pass(settings, 1)
    (handed,) = await due(client)
    assert (handed["kind"], handed["freshness"]) == ("full", "none")
    run: dict[str, Any] = {
        "run_id": "the-full-sweep",
        "host": LEVER,
        "kind": "full",
        "freshness": "none",
        "requests": 4,
    }
    partial = [lever(n) for n in range(10)]

    for _ in range(2):  # each report, then sent again
        assert (await report_failure(client, search_id, "Serper answered 500", **run)).is_success
        await filed(client, search_id, *partial, **run)

    with psycopg.connect(settings.database_url) as conn:
        sweeps = conn.execute(
            "SELECT kind, freshness, status, requests, results FROM search_runs"
            " WHERE run_id = 'the-full-sweep'"
        ).fetchall()
    assert sweeps == [("full", "none", "failed", 4, 10)]
    (group,) = await screen(client)
    assert group["searches"][0]["last_run_status"] == "failed"
    assert await due(client) == []  # neither kind again that UTC day
    days_pass(settings, 1)
    assert await kinds_due(client) == [("serper", "full", "none")]  # only the Full Sweep


async def test_each_run_is_recorded_with_its_kind_and_filter_and_one_that_makes_no_sense_is_not(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    _, search_id = await lever_daily(client)
    await ran(client, search_id, "fresh", "past_day")
    await report_failure(
        client, search_id, "Serper answered 500", host=LEVER, kind="fresh", freshness="past_month"
    )

    nonsense = [
        {"kind": "full", "freshness": "past_week"},  # a Full Sweep has no filter
        {"kind": "fresh", "freshness": "past_week", "provider": "brave"},
        {"kind": "fresh", "freshness": "past_year"},
        {"kind": "sweep"},
    ]
    for each in nonsense:
        response = await report_failure(client, search_id, "x", host=LEVER, **each)
        assert response.status_code == 422, each
        response = await submit(client, search_id, host=LEVER, **each)
        assert response.status_code == 422, each
    assert recorded(settings) == [
        ("serper", "fresh", "past_day", "ok"),
        ("serper", "fresh", "past_month", "failed"),
    ]


# Settings


async def test_settings_holds_the_filter_the_full_sweep_frequency_and_pages_per_provider(
    client: httpx.AsyncClient,
) -> None:
    await lever_daily(client)

    assert (await set_pages(client, "serper", 3)).json()["pages"] == 3
    brave = await set_pages(client, "brave", 4)
    assert (brave.json()["pages"], brave.json()["fresh_runs"]) == (4, None)
    assert (await set_freshness(client, "past_month")).status_code == 200
    saved = await set_full_sweep(client, "every_8_weeks")

    assert saved.status_code == 200, saved.text
    assert (saved.json()["pages"], saved.json()["fresh_runs"]) == (
        3,
        {"freshness": "past_month", "full_sweep": "every_8_weeks"},
    )
    assert await serper(client) == saved.json()
    (run,) = await due(client)
    assert run["max_pages"] == 3


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("serper/pages", {"pages": 0}),
        ("serper/pages", {"pages": 11}),
        ("bing/pages", {"pages": 2}),
        ("serper/freshness", {"freshness": "past_year"}),
        ("serper/full-sweep", {"full_sweep": "every_3_weeks"}),
    ],
)
async def test_a_setting_of_no_kind_is_refused(
    client: httpx.AsyncClient, path: str, body: dict[str, Any]
) -> None:
    before = await serper(client)

    response = await client.put(f"/api/settings/search-providers/{path}", json=body)

    assert response.status_code == 422
    assert await serper(client) == before


async def test_brave_has_no_freshness_filter_or_full_sweep_frequency_to_set(
    client: httpx.AsyncClient,
) -> None:
    for path, body in [
        ("freshness", {"freshness": "past_day"}),
        ("full-sweep", {"full_sweep": "off"}),
    ]:
        response = await client.put(f"/api/settings/search-providers/brave/{path}", json=body)
        assert response.status_code in (404, 405)


# A freshness filter shorter than a frequency in use is refused, from either side


async def test_a_filter_shorter_than_a_frequency_in_use_is_refused_with_the_reason(
    client: httpx.AsyncClient,
) -> None:
    await report_adapters(client, "lever")  # Lever every 3 days
    await save_key(client)
    await a_title(client, "remote")

    refused = await set_freshness(client, "past_day")

    assert refused.status_code == 409
    assert refused.json()["detail"] == (
        "Fresh Runs on Serper look back only the past day, but Discovery would search Lever"
        " every 3 days: the days in between would be missed. Choose a longer freshness filter,"
        " or search more often."
    )
    assert (await serper(client))["fresh_runs"]["freshness"] == "past_week"
    await set_ats(client, "lever", "daily")
    assert (await set_freshness(client, "past_day")).status_code == 200


@pytest.mark.parametrize("side", ["title", "ats", "serper"])
async def test_a_frequency_longer_than_the_filter_is_refused_with_the_reason(
    client: httpx.AsyncClient, side: str
) -> None:
    title_id, _ = await lever_daily(client)
    assert (await set_freshness(client, "past_day")).status_code == 200

    if side == "title":
        refused = await set_frequency(client, title_id, "weekly")
        what = 'for "Staff Software Engineer"'
    elif side == "ats":
        refused = await set_ats(client, "lever", "every_3_days")
        what = "Lever"
    else:
        refused = await set_provider(client, "serper", "weekly")
        what = "through Serper"

    assert refused.status_code == 409, refused.text
    every = "every 3 days" if side == "ats" else "weekly"
    assert refused.json()["detail"].startswith(
        f"Fresh Runs on Serper look back only the past day, but Discovery would search {what}"
        f" {every}: the days in between would be missed."
    )
    (group,) = await screen(client)
    assert group["searches"][0]["frequency"] == "daily"
    assert await lever_frequency(client) == "daily"
    assert (await serper(client))["frequency"] == "daily"


async def test_serper_turned_back_on_brings_its_frequencies_into_use_and_is_checked(
    client: httpx.AsyncClient,
) -> None:
    title_id, _ = await lever_daily(client)
    await set_freshness(client, "past_day")
    assert (await set_provider(client, "serper", "off")).status_code == 200
    # While Serper is off its filter misses nothing, so any frequency can be saved
    assert (await set_frequency(client, title_id, "weekly")).status_code == 200

    assert (await set_provider(client, "serper", "daily")).status_code == 409
    assert (await set_freshness(client, "past_week")).status_code == 200
    assert (await set_provider(client, "serper", "daily")).status_code == 200


async def test_turning_off_or_searching_more_often_is_never_refused(
    client: httpx.AsyncClient,
) -> None:
    title_id, _ = await lever_daily(client)
    await set_freshness(client, "past_day")
    # A conflict no save brought: an ATS newly supported starts every 3 days
    await report_adapters(client, "lever", "ashby")

    assert (await set_ats(client, "lever", "off")).status_code == 200
    assert (await set_frequency(client, title_id, "off")).status_code == 200
    assert (await set_frequency(client, title_id, "daily")).status_code == 200
    assert (await set_provider(client, "brave", "weekly")).status_code == 200
    # But it may not be made worse: nor a new frequency brought in that misses days
    assert (await set_ats(client, "lever", "every_3_days")).status_code == 409
    assert (await set_ats(client, "ashby", "daily")).status_code == 200


async def test_a_title_without_searches_yet_is_checked_from_either_side(
    client: httpx.AsyncClient,
) -> None:
    """Its frequency is in use however soon a location gives it search words: whether they
    are still being written, or a location is added later."""
    await report_adapters(client, "lever")
    await set_ats(client, "lever", "daily")
    await save_key(client)
    title_id, _ = await a_title(client, "remote")
    assert (await set_freshness(client, "past_day")).status_code == 200
    # The only location removed: the title has no Searches
    rules = await saved(client, [{"id": title_id, "title": STAFF}], [])
    assert await screen(client) == []

    refused = await set_frequency(client, title_id, "weekly")

    assert refused.status_code == 409, refused.text
    assert 'for "Staff Software Engineer" weekly' in refused.json()["detail"]
    assert rules["target_titles"][0]["frequency"] == "daily"
    # And from the other side: a weekly title with no Searches holds a past day's filter back
    assert (await set_freshness(client, "past_week")).status_code == 200
    assert (await set_frequency(client, title_id, "weekly")).status_code == 200
    assert (await set_freshness(client, "past_day")).status_code == 409
    # A location added later brings its Searches in at the frequency already checked
    await saved(
        client, [{"id": title_id, "title": STAFF}], [location(REMOTE_US, search_words=["remote"])]
    )
    (group,) = await screen(client)
    assert group["searches"][0]["frequency"] == "weekly"
    assert (await serper(client))["fresh_runs"]["freshness"] == "past_week"


async def test_a_conflict_no_save_brought_may_be_eased_but_not_made_worse(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    await lever_daily(client)
    await set_freshness(client, "past_day")
    # As an ATS newly supported starts every 3 days, without a save to refuse
    run_sql(
        settings,
        "UPDATE ats_frequencies SET frequency = 'weekly' WHERE owner_id = %(owner)s",
    )

    assert (await set_ats(client, "lever", "every_3_days")).status_code == 200  # more often
    assert (await set_ats(client, "lever", "weekly")).status_code == 409  # less often again
    assert (await set_freshness(client, "past_day")).status_code == 200  # no change
    assert (await set_ats(client, "lever", "daily")).status_code == 200


@pytest.mark.parametrize("side", ["ats", "title", "serper"])
async def test_a_filter_and_a_frequency_saved_at_once_cannot_together_miss_days(
    client: httpx.AsyncClient, settings: Settings, side: str
) -> None:
    """Daily searches with a past week's filter: a past day's filter is valid alone, and so is
    searching weekly, but only one of the two may commit."""
    title_id, _ = await lever_daily(client)

    async def weekly() -> httpx.Response:
        if side == "ats":
            return await set_ats(client, "lever", "weekly")
        if side == "title":
            return await set_frequency(client, title_id, "weekly")
        return await set_provider(client, "serper", "weekly")

    async def now_weekly() -> bool:
        if side == "ats":
            return await lever_frequency(client) == "weekly"
        if side == "title":
            (group,) = await screen(client)
            return bool(group["searches"][0]["frequency"] == "weekly")
        return bool((await serper(client))["frequency"] == "weekly")

    with psycopg.connect(settings.database_url) as held:
        # Hold the saves' lock, so that both have read nothing when they reach it
        held.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
            (f"search-freshness:{LOCAL_USER_ID}",),
        )
        saves = [
            asyncio.create_task(set_freshness(client, "past_day")),
            asyncio.create_task(weekly()),
        ]
        for _ in range(500):
            waiting = held.execute(
                # In this test's database alone: tests in others run at the same time
                "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted"
                " AND database = (SELECT oid FROM pg_database WHERE datname = current_database())"
            ).fetchone()
            if waiting == (2,):
                break
            await asyncio.sleep(0.01)
        else:
            pytest.fail("the saves never waited for each other")
        held.commit()
        answers = await asyncio.gather(*saves)

    assert sorted(answer.status_code for answer in answers) == [200, 409]
    (refused,) = [answer for answer in answers if answer.status_code == 409]
    assert "the days in between would be missed" in refused.json()["detail"]
    freshness = (await serper(client))["fresh_runs"]["freshness"]
    assert (freshness, await now_weekly()) in [("past_day", False), ("past_week", True)]


async def test_the_etl_is_handed_the_filter_and_pages_set(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    _, search_id = await lever_daily(client)
    await set_freshness(client, "past_day")
    await set_pages(client, "serper", 2)
    await ran(client, search_id, "full", "none")
    days_pass(settings, 1)

    handed = (await ask_due(client)).json()["search_runs"]

    assert [(run["kind"], run["freshness"], run["max_pages"]) for run in handed] == [
        ("fresh", "past_day", 2)
    ]
