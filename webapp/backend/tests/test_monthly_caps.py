"""Monthly Caps on the Search Providers: Settings holds a cap in requests per Search Provider
(Serper 2,000 and Brave 900, each can be turned off) and shows this month's requests;
Endpoint 4 hands out only the Search Runs whose pages fit in what is left, each holding them
until it is reported, so that no two asks share the last of a cap; a run is charged once,
however often it is reported; and a Search Provider the cap stops says so, and when it
resumes, while the other goes on."""

import asyncio
from collections.abc import AsyncIterator, Coroutine
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx
import httpx2
import psycopg
import pytest
from conftest import FakeSearchProviders
from test_discovery import result, run_sql
from test_etl_api import ETL, report_adapters
from test_search_frequencies import OLD_GREENHOUSE, a_title, set_ats
from test_searches import GREENHOUSE, ask_due, due, save_key, search_run

from job_scout.config import Settings
from job_scout.discovery import caps
from job_scout.owners import LOCAL_USER_ID

LEVER = "jobs.lever.co"


async def usage(client: httpx.AsyncClient) -> dict[str, dict[str, Any]]:
    """What each Search Provider used of its Monthly Cap this month, by Search Provider."""
    response = await client.get("/api/search-providers/usage")
    assert response.status_code == 200, response.text
    return {each["search_provider"]: each for each in response.json()}


async def set_cap(client: httpx.AsyncClient, provider: str, cap: int | None) -> httpx.Response:
    return await client.put(
        f"/api/settings/search-providers/{provider}/monthly-cap", json={"monthly_cap": cap}
    )


async def leave(client: httpx.AsyncClient, provider: str, requests: int) -> None:
    """Set the Search Provider's cap so that `requests` are left of it this month."""
    used = (await usage(client))[provider]
    cap = used["requests"] + used["held"] + requests
    assert (await set_cap(client, provider, cap)).status_code == 200


async def report(client: httpx.AsyncClient, path: str, body: dict[str, Any]) -> None:
    response = await client.post(f"/api/etl/searches/{path}", json=body, headers=ETL)
    assert response.status_code in (200, 204), response.text


def next_month(today: date) -> date:
    return date(today.year + today.month // 12, today.month % 12 + 1, 1)


def a_month_passes(settings: Settings) -> None:
    """Everything counted so far happened 32 days earlier: always in an earlier month."""
    for table, column in (
        ("search_runs", "ran_at"),
        ("search_run_leases", "handed_out_at"),
        ("search_key_checks", "checked_at"),
    ):
        run_sql(
            settings,
            f"UPDATE {table} SET {column} = {column} - interval '32 days'"  # noqa: S608
            " WHERE owner_id = %(owner)s",
        )


class Clock:
    """The time handing out and the Monthly Caps go by: noon on the 15th of this month, so
    that hours passing never take it into another month."""

    def __init__(self) -> None:
        today = datetime.now(UTC)
        self.now = datetime(today.year, today.month, 15, 12, tzinfo=UTC)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    clock = Clock()
    monkeypatch.setattr(caps, "_now", lambda: clock.now)
    return clock


async def greenhouse_through_both(client: httpx.AsyncClient) -> int:
    """One Search on Greenhouse's two hosts, through Serper and Brave: its id."""
    await report_adapters(client, "greenhouse")
    await save_key(client, "serper")
    await save_key(client, "brave")
    _, (search_id,) = await a_title(client, "remote")
    return search_id


async def lever_on_serper(client: httpx.AsyncClient) -> int:
    """One Search on Lever, daily, through Serper alone: its id."""
    await report_adapters(client, "lever")
    await set_ats(client, "lever", "daily")
    await save_key(client)
    _, (search_id,) = await a_title(client, "remote")
    return search_id


async def at_once(
    settings: Settings, *asks: Coroutine[Any, Any, httpx.Response]
) -> list[httpx.Response]:
    """The asks' answers, each started while Discovery's lock is held, so that all of them
    have read nothing yet when they reach it, and then let go of it."""
    with psycopg.connect(settings.database_url) as held:
        held.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
            (f"discovery:{LOCAL_USER_ID}",),
        )
        started = [asyncio.create_task(ask) for ask in asks]
        for _ in range(500):
            waiting = held.execute(
                # In this test's database alone: tests in others run at the same time
                "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted"
                " AND database = (SELECT oid FROM pg_database WHERE datname = current_database())"
            ).fetchone()
            if waiting == (len(asks),):
                break
            await asyncio.sleep(0.01)
        else:
            pytest.fail("the asks never waited for each other")
        held.commit()
        return list(await asyncio.gather(*started))


def runs_of(handed: list[dict[str, Any]]) -> list[tuple[str, str]]:
    return [(run["provider"], run["host"]) for run in handed]


# Settings


async def test_each_search_provider_has_a_cap_by_default_which_can_be_changed_or_turned_off(
    client: httpx.AsyncClient,
) -> None:
    listed = (await client.get("/api/settings/search-providers")).json()
    assert [(each["search_provider"], each["monthly_cap"]) for each in listed] == [
        ("serper", 2000),
        ("brave", 900),
    ]

    changed = await set_cap(client, "serper", 1500)
    assert changed.status_code == 200, changed.text
    assert changed.json()["monthly_cap"] == 1500
    off = await set_cap(client, "brave", None)
    assert off.json()["monthly_cap"] is None

    listed = (await client.get("/api/settings/search-providers")).json()
    assert [each["monthly_cap"] for each in listed] == [1500, None]
    caps = await usage(client)
    assert (caps["serper"]["monthly_cap"], caps["brave"]["monthly_cap"]) == (1500, None)
    assert caps["brave"]["left"] is None


@pytest.mark.parametrize("cap", [0, -5, "many"])
async def test_a_cap_of_no_requests_is_refused(client: httpx.AsyncClient, cap: Any) -> None:
    response = await client.put(
        "/api/settings/search-providers/serper/monthly-cap", json={"monthly_cap": cap}
    )
    assert response.status_code == 422


async def test_this_months_requests_count_every_run_reported_failures_included_and_key_checks(
    client: httpx.AsyncClient, fake_search_providers: FakeSearchProviders
) -> None:
    await report_adapters(client, "greenhouse")
    await save_key(client, "serper")
    fake_search_providers.answer(httpx2.Response(401, json={"message": "Unauthorized."}))
    refused = await client.put(
        "/api/settings/search-providers/serper/key", json={"api_key": "a-wrong-key"}
    )
    assert refused.status_code == 422
    _, (search_id,) = await a_title(client, "remote")
    await report(client, "results", {**search_run(search_id, requests=3), "results": []})
    await report(client, "failures", {**search_run(search_id, requests=2), "error": "500"})

    serper = (await usage(client))["serper"]

    # Two key checks, the refused one too, and the requests of both runs
    assert (serper["requests"], serper["held"], serper["left"]) == (7, 0, 1993)
    assert serper["month"] == datetime.now(UTC).date().replace(day=1).isoformat()
    assert serper["stopped"] is False


class BreaksOff(httpx2.AsyncByteStream):
    """An answer that breaks off once its headers came."""

    async def __aiter__(self) -> AsyncIterator[bytes]:
        raise httpx2.ReadError("the connection broke off")
        yield b""  # pragma: no cover


async def test_a_key_check_whose_answer_broke_off_counts_but_saves_no_key(
    client: httpx.AsyncClient, fake_search_providers: FakeSearchProviders
) -> None:
    fake_search_providers.answer(httpx2.Response(200, stream=BreaksOff()))
    refused = await client.put(
        "/api/settings/search-providers/serper/key", json={"api_key": "a-key"}
    )

    assert refused.status_code == 422
    assert "broke off" in refused.text
    assert (await usage(client))["serper"]["requests"] == 1
    listed = (await client.get("/api/settings/search-providers")).json()
    assert listed[0]["key"] is None


async def test_a_key_check_the_search_provider_never_answered_does_not_count(
    client: httpx.AsyncClient, fake_search_providers: FakeSearchProviders
) -> None:
    fake_search_providers.answer(httpx2.ConnectError("refused"))
    refused = await client.put(
        "/api/settings/search-providers/serper/key", json={"api_key": "a-key"}
    )
    assert refused.status_code == 422
    assert (await usage(client))["serper"]["requests"] == 0


# Handing out within the cap


async def test_two_asks_at_once_never_share_the_last_of_a_cap_and_the_other_provider_goes_on(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    search_id = await greenhouse_through_both(client)
    await leave(client, "serper", 6)  # two six-page runs due on Serper, room for one

    first, second = await at_once(settings, ask_due(client, "one"), ask_due(client, "two"))

    handed = [*first.json()["search_runs"], *second.json()["search_runs"]]
    serper_runs = [run for run in handed if run["provider"] == "serper"]
    assert len(serper_runs) == 1
    assert serper_runs[0]["max_requests"] == 6
    brave = sorted(run["host"] for run in handed if run["provider"] == "brave")
    assert brave == sorted([GREENHOUSE, OLD_GREENHOUSE])  # each once, across both asks
    before = (await usage(client))["serper"]
    assert (before["held"], before["left"]) == (6, 0)

    # It read a page, then got three 500s on the next: reported failed, then what it found,
    # under one run id, each report sent twice
    (run,) = serper_runs
    reported = search_run(search_id, run_id=run["run_id"], host=run["host"], requests=4, pages=1)
    failure = {**reported, "error": "Serper answered 500"}
    results = {**reported, "results": [result("https://job-boards.greenhouse.io/acme")]}
    for _ in range(2):
        await report(client, "failures", failure)
        await report(client, "results", results)

    after = (await usage(client))["serper"]
    assert after["requests"] - before["requests"] == 4
    assert (after["held"], after["left"]) == (0, 2)

    # Two left, so the other six-page run waits, and Settings and the Searches screen say why
    # and until when: they read the same answer
    assert runs_of(await due(client, "three")) == []
    assert after["stopped"] is True
    assert after["run_pages"] == 6
    today = datetime.now(UTC).date()
    assert after["resumes_on"] == next_month(today).isoformat()
    assert (await usage(client))["brave"]["stopped"] is False

    a_month_passes(settings)

    # The whole cap again: the failed run is tried again first, and once it has run, the run
    # that waited is handed out
    retried = [each for each in await due(client, "next-month") if each["provider"] == "serper"]
    assert [each["host"] for each in retried] == [run["host"]]
    assert retried[0]["run_id"] != run["run_id"]
    await report(
        client,
        "results",
        {
            **search_run(search_id, run_id=retried[0]["run_id"], host=run["host"]),
            "results": [],
        },
    )
    other = GREENHOUSE if run["host"] == OLD_GREENHOUSE else OLD_GREENHOUSE
    assert ("serper", other) in runs_of(await due(client, "next-month-again"))
    resumed = (await usage(client))["serper"]
    assert resumed["requests"] == 1  # this month's: the retried run


async def test_asked_again_under_the_same_batch_hands_out_what_it_holds_under_the_same_run_id(
    client: httpx.AsyncClient,
) -> None:
    await lever_on_serper(client)
    await leave(client, "serper", 6)

    first = await due(client, "batch")
    again = await due(client, "batch")  # as on a retry whose answer was lost

    assert first == again
    assert runs_of(first) == [("serper", LEVER)]
    assert (await usage(client))["serper"]["held"] == 6


async def test_a_batch_is_never_handed_again_what_it_ran_though_it_is_due_again(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    search_id = await lever_on_serper(client)
    (run,) = await due(client, "batch")
    reported = search_run(search_id, run_id=run["run_id"], host=LEVER)
    await report(client, "results", {**reported, "results": []})
    # A new UTC day while it runs: the daily run is due again
    run_sql(settings, "UPDATE search_runs SET ran_at = ran_at - interval '1 day'")

    # Not to the batch that ran it, which would not run it again, holding its pages for
    # nothing; to the next Discovery run
    assert await due(client, "batch") == []
    assert (await usage(client))["serper"]["held"] == 0
    assert runs_of(await due(client, "next")) == [("serper", LEVER)]


async def test_a_run_another_batch_holds_is_left_to_it_until_reported(
    client: httpx.AsyncClient,
) -> None:
    search_id = await lever_on_serper(client)
    (run,) = await due(client, "one")

    assert await due(client, "two") == []

    reported = search_run(search_id, run_id=run["run_id"], host=LEVER)
    await report(client, "results", {**reported, "results": []})
    serper = (await usage(client))["serper"]
    assert serper["held"] == 0


async def test_a_report_under_a_run_id_never_handed_out_lets_go_of_nothing(
    client: httpx.AsyncClient,
) -> None:
    search_id = await lever_on_serper(client)
    await due(client, "one")

    await report(client, "results", {**search_run(search_id, host=LEVER), "results": []})

    assert (await usage(client))["serper"]["held"] == 6


async def test_a_run_never_reported_is_handed_out_again_after_6_hours_still_holding_its_pages(
    client: httpx.AsyncClient, clock: Clock
) -> None:
    search_id = await lever_on_serper(client)
    await leave(client, "serper", 12)
    (lost,) = await due(client, "lost")
    clock.now += timedelta(hours=5)
    assert await due(client, "later") == []

    clock.now += timedelta(hours=2)

    (later,) = await due(client, "later")
    assert later["run_id"] != lost["run_id"]
    # Both hold their pages: the lost one's requests may have been spent
    serper = (await usage(client))["serper"]
    assert (serper["held"], serper["left"]) == (12, 0)

    # The later run's report lets go of what it held alone, and asking again under its batch
    # hands out nothing more
    reported = search_run(search_id, run_id=later["run_id"], host=LEVER, requests=1)
    await report(client, "results", {**reported, "results": []})
    assert await due(client, "later") == []
    serper = (await usage(client))["serper"]
    assert (serper["held"], serper["left"]) == (6, 5)

    # The lost run's report, however late, lets go of what it held, counting what it used
    reported = search_run(search_id, run_id=lost["run_id"], host=LEVER, requests=6)
    await report(client, "results", {**reported, "results": []})
    serper = (await usage(client))["serper"]
    assert (serper["held"], serper["left"]) == (0, 5)


async def test_a_run_counts_in_the_month_it_was_handed_out_however_late_it_is_reported(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    search_id = await lever_on_serper(client)
    (run,) = await due(client, "december")
    a_month_passes(settings)  # the key check and the hand-out, a month ago

    reported = search_run(search_id, run_id=run["run_id"], host=LEVER, requests=5)
    await report(client, "results", {**reported, "results": []})

    serper = (await usage(client))["serper"]
    assert (serper["requests"], serper["held"]) == (0, 0)


async def test_this_months_requests_are_read_whole_while_a_run_is_reported(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    search_id = await lever_on_serper(client)
    await leave(client, "serper", 7)
    (run,) = await due(client)

    # A report of the run, recorded under Discovery's lock as Endpoints 5 and 6 record it,
    # and committed only once the read of this month's requests is waiting for it
    with psycopg.connect(settings.database_url) as reporting:
        reporting.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
            (f"discovery:{LOCAL_USER_ID}",),
        )
        reporting.execute(
            "INSERT INTO search_runs (owner_id, run_id, search_id, host, search_provider,"
            " kind, requests, pages, companies_added, companies_over_limit, status)"
            " VALUES (%s, %s, %s, %s, 'serper', 'full', 4, 1, 0, 0, 'failed')",
            (LOCAL_USER_ID, run["run_id"], search_id, LEVER),
        )
        read = asyncio.create_task(usage(client))
        for _ in range(500):
            waiting = reporting.execute(
                "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted"
                " AND database = (SELECT oid FROM pg_database WHERE datname = current_database())"
            ).fetchone()
            if waiting == (1,):
                break
            await asyncio.sleep(0.01)
        else:
            pytest.fail("the read never waited for the report")
        reporting.commit()
        serper = (await read)["serper"]

    # The report whole: its requests, and no hold
    assert (serper["requests"], serper["held"], serper["left"]) == (5, 0, 3)
    assert serper["stopped"] is True


async def test_a_lower_page_count_fits_what_is_left(client: httpx.AsyncClient) -> None:
    await lever_on_serper(client)
    await leave(client, "serper", 3)
    assert await due(client) == []
    assert (await usage(client))["serper"]["stopped"] is True

    pages = await client.put("/api/settings/search-providers/serper/pages", json={"pages": 3})
    assert pages.status_code == 200
    assert (await usage(client))["serper"]["stopped"] is False
    (run,) = await due(client)
    assert (run["max_pages"], run["max_requests"]) == (3, 3)


async def test_a_cap_turned_off_holds_nothing_back(client: httpx.AsyncClient) -> None:
    await lever_on_serper(client)
    await set_cap(client, "serper", 1)
    assert await due(client) == []

    await set_cap(client, "serper", None)

    assert runs_of(await due(client)) == [("serper", LEVER)]
    serper = (await usage(client))["serper"]
    assert (serper["stopped"], serper["left"], serper["held"]) == (False, None, 6)


async def test_a_cap_fewer_than_a_runs_pages_says_it_never_resumes_on_its_own(
    client: httpx.AsyncClient,
) -> None:
    await lever_on_serper(client)
    await set_cap(client, "serper", 5)

    serper = (await usage(client))["serper"]

    assert (serper["stopped"], serper["resumes_on"]) == (True, None)
    assert await due(client) == []


async def test_a_search_provider_not_in_use_is_never_shown_stopped(
    client: httpx.AsyncClient,
) -> None:
    await set_cap(client, "brave", 1)
    assert (await usage(client))["brave"]["stopped"] is False


# The estimate


async def estimate(client: httpx.AsyncClient, **draft: Any) -> dict[str, tuple[int, int]]:
    """A month's `(runs, requests)` per Search Provider, for the settings with `draft` laid
    over them."""
    response = await client.post("/api/settings/search-providers/estimate", json=draft)
    assert response.status_code == 200, response.text
    return {each["search_provider"]: (each["runs"], each["requests"]) for each in response.json()}


async def test_with_no_runs_yet_a_month_is_estimated_at_each_runs_pages(
    client: httpx.AsyncClient,
) -> None:
    await lever_on_serper(client)

    # Daily for 30 days: a Full Sweep, then Fresh Runs, and a Full Sweep after 4 weeks
    assert await estimate(client) == {"serper": (30, 180), "brave": (0, 0)}


async def test_the_estimate_follows_the_settings_on_screen_before_they_are_saved(
    client: httpx.AsyncClient,
) -> None:
    await lever_on_serper(client)
    await save_key(client, "brave")

    assert await estimate(client, pages={"serper": 3}) == {"serper": (30, 90), "brave": (5, 10)}
    assert (await estimate(client, frequencies={"serper": "weekly"}))["serper"] == (5, 30)
    # Every 3 days, and the Full Sweep 4 weeks after the first on its own day
    assert (await estimate(client, ats_frequencies={"lever": "every_3_days"}))["serper"] == (
        11,
        66,
    )
    assert (await estimate(client, frequencies={"brave": "off"}))["brave"] == (0, 0)
    # A past day's filter with weekly searches would miss days: every run is a Full Sweep
    assert (await estimate(client, frequencies={"serper": "weekly"}, freshness="past_day"))[
        "serper"
    ] == (5, 30)

    # Nothing was saved
    listed = (await client.get("/api/settings/search-providers")).json()
    assert [(each["frequency"], each["pages"]) for each in listed] == [
        ("daily", 6),
        ("weekly", 2),
    ]


async def test_past_runs_of_the_same_host_provider_and_kind_set_what_each_run_is_counted_at(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    search_id = await lever_on_serper(client)
    # A page each, whatever its retries cost
    full = search_run(search_id, host=LEVER, requests=5, pages=4)
    await report(client, "results", {**full, "results": []})
    for pages in (1, 2):  # Fresh Runs: 1.5 on average
        fresh = search_run(search_id, host=LEVER, kind="fresh", freshness="past_week")
        await report(
            client, "results", {**fresh, "requests": pages + 2, "pages": pages, "results": []}
        )
    # A failed one says nothing of how many pages a run reads
    await report(
        client,
        "failures",
        {**search_run(search_id, host=LEVER, kind="fresh", requests=6, pages=6), "error": "500"},
    )
    run_sql(settings, "UPDATE search_runs SET ran_at = ran_at - interval '1 day'")

    # Fresh Runs every day, until a Full Sweep 4 weeks after the last one: 27 days' worth
    # of Fresh Runs at 1.5, then one Full Sweep at 4, then 2 more Fresh Runs
    assert await estimate(client) == {
        "serper": (30, round(27 * 1.5 + 4 + 2 * 1.5)),
        "brave": (0, 0),
    }
    # Never more than the pages a run reads
    assert (await estimate(client, pages={"serper": 1}))["serper"] == (30, 30)


async def test_an_estimate_for_no_known_ats_or_too_many_pages_is_refused(
    client: httpx.AsyncClient,
) -> None:
    unknown = await client.post(
        "/api/settings/search-providers/estimate", json={"ats_frequencies": {"taleo": "daily"}}
    )
    assert unknown.status_code == 422
    too_many = await client.post(
        "/api/settings/search-providers/estimate", json={"pages": {"serper": 11}}
    )
    assert too_many.status_code == 422
