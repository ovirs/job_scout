"""How often Discovery searches: a frequency on each Target Title, ATS and Search Provider, the
least frequent of the three winning for each combination and off always winning. The webapp
hands the ETL the Search Runs that are due (Endpoint 4), from the runs it recorded."""

from typing import Any

import httpx
import pytest
from test_discovery import filed, leads, result, run_sql
from test_etl_api import report_adapters
from test_screening_rules import REMOTE_US, STAFF, location, saved, set_frequency, title
from test_searches import GREENHOUSE, ask_due, due, report_failure, save_key, screen

from job_scout.config import Settings

OLD_GREENHOUSE = "boards.greenhouse.io"
ASHBY = "jobs.ashbyhq.com"
ICIMS = "icims.com"
WORKABLE = "apply.workable.com"


async def a_title(client: httpx.AsyncClient, *words: str) -> tuple[int, list[int]]:
    """Staff Software Engineer, searched for with each word: its id, and its Searches'."""
    rules = await saved(client, [title(STAFF)], [location(REMOTE_US, search_words=list(words))])
    (staff,) = rules["target_titles"]
    (group,) = await screen(client)
    return staff["id"], [search["id"] for search in group["searches"]]


async def set_ats(client: httpx.AsyncClient, ats: str, frequency: str) -> httpx.Response:
    return await client.put(f"/api/settings/atss/{ats}/frequency", json={"frequency": frequency})


async def set_provider(client: httpx.AsyncClient, provider: str, frequency: str) -> httpx.Response:
    return await client.put(
        f"/api/settings/search-providers/{provider}/frequency", json={"frequency": frequency}
    )


async def atss(client: httpx.AsyncClient) -> dict[str, dict[str, Any]]:
    response = await client.get("/api/settings/atss")
    assert response.status_code == 200
    return {ats["name"]: ats for ats in response.json()}


async def due_runs(client: httpx.AsyncClient) -> list[tuple[int, str, str]]:
    """The Search Runs due, as `(search_id, host, provider)`, in order."""
    return [(run["search_id"], run["host"], run["provider"]) for run in await due(client)]


def days_pass(settings: Settings, days: int) -> None:
    """Every Search Run recorded so far ran that many days earlier."""
    run_sql(
        settings,
        "UPDATE search_runs SET ran_at = ran_at - make_interval(days => %(days)s)"
        " WHERE owner_id = %(owner)s",
        days=days,
    )


# What is set, and where


async def test_a_supported_ats_is_searched_every_3_days_and_any_other_not_at_all(
    client: httpx.AsyncClient,
) -> None:
    assert {ats["frequency"] for ats in (await atss(client)).values()} == {"off"}

    await report_adapters(client, "greenhouse", "ashby", "lever", "workday")

    every = await atss(client)
    assert list(every) == [
        "greenhouse",
        "ashby",
        "lever",
        "workday",
        "icims",
        "workable",
        "rippling",
        "smartrecruiters",
    ]
    assert every["greenhouse"] == {
        "name": "greenhouse",
        "label": "Greenhouse",
        "supported": True,
        "frequency": "every_3_days",
    }
    assert {name: ats["frequency"] for name, ats in every.items() if ats["supported"]} == {
        name: "every_3_days" for name in ("greenhouse", "ashby", "lever", "workday")
    }
    assert {name: ats["frequency"] for name, ats in every.items() if not ats["supported"]} == {
        name: "off" for name in ("icims", "workable", "rippling", "smartrecruiters")
    }


async def test_an_ats_frequency_the_user_sets_is_kept_whether_it_is_supported_or_not(
    client: httpx.AsyncClient,
) -> None:
    saved_one = await set_ats(client, "icims", "weekly")
    await set_ats(client, "lever", "daily")

    assert saved_one.status_code == 200, saved_one.text
    assert saved_one.json() == {
        "name": "icims",
        "label": "iCIMS",
        "supported": False,
        "frequency": "weekly",
    }
    await report_adapters(client, "lever", "icims")
    every = await atss(client)
    assert (every["icims"]["frequency"], every["lever"]["frequency"]) == ("weekly", "daily")
    await report_adapters(client)
    every = await atss(client)
    assert (every["icims"]["frequency"], every["lever"]["frequency"]) == ("weekly", "daily")


async def test_a_frequency_for_no_known_ats_or_of_no_kind_is_refused(
    client: httpx.AsyncClient,
) -> None:
    assert (await set_ats(client, "taleo", "daily")).status_code == 404
    assert (await set_ats(client, "lever", "hourly")).status_code == 422
    assert (await set_provider(client, "bing", "daily")).status_code == 422
    assert (await set_provider(client, "brave", "monthly")).status_code == 422
    assert (await atss(client))["lever"]["frequency"] == "off"


async def test_a_search_provider_turned_off_keeps_its_key_and_is_not_searched_through(
    client: httpx.AsyncClient,
) -> None:
    await report_adapters(client, "lever")
    (_, (search_id,)) = await a_title(client, "remote")
    await save_key(client, "serper")
    await save_key(client, "brave")

    response = await set_provider(client, "brave", "off")

    assert response.status_code == 200, response.text
    assert (response.json()["frequency"], response.json()["key"] is not None) == ("off", True)
    handed = (await ask_due(client)).json()
    assert [each["provider"] for each in handed["search_providers"]] == ["serper"]
    assert await due_runs(client) == [(search_id, "jobs.lever.co", "serper")]
    listed = (await client.get("/api/settings/search-providers")).json()
    assert [(each["frequency"], each["key"] is not None) for each in listed] == [
        ("daily", True),
        ("off", True),
    ]


# What is due


async def test_the_etl_is_handed_each_due_run_with_what_it_runs_in_order(
    client: httpx.AsyncClient,
) -> None:
    await report_adapters(client, "greenhouse", "lever")
    (_, (first, second)) = await a_title(client, "remote", "United States")
    await save_key(client, "brave")
    await save_key(client, "serper")

    response = await ask_due(client)

    assert response.status_code == 200
    handed = response.json()
    assert [each["provider"] for each in handed["search_providers"]] == ["serper", "brave"]
    run_ids = [run.pop("run_id") for run in handed["search_runs"]]
    assert len(set(run_ids)) == len(run_ids)  # each to report its run by
    assert handed["search_runs"][0] == {
        "search_id": first,
        "target_title": STAFF,
        "location_word": "remote",
        "host": GREENHOUSE,
        "provider": "serper",
        "kind": "full",
        "freshness": "none",
        "max_pages": 6,
        "max_requests": 6,
    }
    hosts = [GREENHOUSE, OLD_GREENHOUSE, "jobs.lever.co"]
    assert await due_runs(client) == [
        (search, host, provider)
        for search in (first, second)
        for provider in ("serper", "brave")
        for host in hosts
    ]


async def test_nothing_is_due_without_a_search_provider_in_use(
    client: httpx.AsyncClient,
) -> None:
    await report_adapters(client, "lever")
    await a_title(client, "remote")
    assert await due_runs(client) == []  # no key

    await save_key(client)
    await set_provider(client, "serper", "off")

    handed = (await ask_due(client)).json()
    assert handed == {"search_providers": [], "search_runs": []}


# The spec's example: for each combination the least frequent wins, and off always wins
@pytest.mark.parametrize(
    ("title_frequency", "ats", "ats_frequency", "provider", "provider_frequency", "every"),
    [
        ("daily", "ashby", "daily", "serper", "daily", 1),
        ("daily", "icims", "weekly", "serper", "daily", 7),
        ("daily", "ashby", "daily", "brave", "weekly", 7),
        ("weekly", "ashby", "daily", "serper", "daily", 7),
        ("daily", "workable", "off", "serper", "daily", None),
        ("weekly", "workable", "off", "brave", "weekly", None),
        ("off", "ashby", "daily", "serper", "daily", None),
    ],
    ids=[
        "all-daily",
        "icims-weekly",
        "brave-weekly",
        "title-weekly",
        "workable-off",
        "workable-off-any",
        "title-off",
    ],
)
async def test_the_least_frequent_of_title_ats_and_search_provider_wins_and_off_always_wins(
    client: httpx.AsyncClient,
    settings: Settings,
    title_frequency: str,
    ats: str,
    ats_frequency: str,
    provider: str,
    provider_frequency: str,
    every: int | None,
) -> None:
    host = {"ashby": ASHBY, "icims": ICIMS, "workable": WORKABLE}[ats]
    await report_adapters(client, "ashby")
    for name in ("greenhouse", "ashby", "lever", "icims", "workable"):
        await set_ats(client, name, "off")
    await set_ats(client, ats, ats_frequency)
    await save_key(client, provider)
    await set_provider(client, provider, provider_frequency)
    (title_id, (search_id,)) = await a_title(client, "remote")
    await set_frequency(client, title_id, "daily")
    combination = (search_id, host, provider)
    if every is None:
        await set_frequency(client, title_id, title_frequency)
        assert await due_runs(client) == []  # never runs
        return
    assert await due_runs(client) == [combination]  # never ran
    await filed(client, search_id, host=host, provider=provider)
    await set_frequency(client, title_id, title_frequency)

    days_pass(settings, every - 1)
    assert await due_runs(client) == []
    days_pass(settings, 1)
    assert await due_runs(client) == [combination]


async def test_a_combination_that_never_ran_is_due_whatever_its_frequency(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    await report_adapters(client, "lever")
    await set_ats(client, "lever", "weekly")
    await save_key(client)
    (title_id, (first,)) = await a_title(client, "remote")
    await set_frequency(client, title_id, "weekly")
    await filed(client, first, host="jobs.lever.co")
    days_pass(settings, 1)

    # A location added since: its Search is run on the next daily run
    rules = await saved(
        client,
        [{"id": title_id, "title": STAFF}],
        [location(REMOTE_US, search_words=["remote", "United States"])],
    )
    assert rules["target_titles"][0]["frequency"] == "weekly"
    (group,) = await screen(client)
    added = group["searches"][1]["id"]
    assert await due_runs(client) == [(added, "jobs.lever.co", "serper")]


async def test_a_run_done_today_is_not_due_again_until_its_frequency_has_passed(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    await report_adapters(client, "lever")
    await set_ats(client, "lever", "daily")
    await save_key(client)
    (_, (search_id,)) = await a_title(client, "remote")
    await filed(client, search_id, host="jobs.lever.co")

    assert await due_runs(client) == []
    days_pass(settings, 1)
    assert await due_runs(client) == [(search_id, "jobs.lever.co", "serper")]


async def test_a_failed_run_is_not_handed_out_again_the_same_utc_day(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    await report_adapters(client, "lever")
    await set_ats(client, "lever", "daily")
    await save_key(client)
    (_, (search_id,)) = await a_title(client, "remote")
    combination = (search_id, "jobs.lever.co", "serper")

    await report_failure(client, search_id, "Serper answered 500", host="jobs.lever.co")
    assert await due_runs(client) == []  # it never succeeded, but failed today
    days_pass(settings, 1)
    assert await due_runs(client) == [combination]  # tried again the next day

    # One that failed today after an old success waits for the next day too
    await filed(client, search_id, host="jobs.lever.co")
    days_pass(settings, 2)
    await report_failure(client, search_id, "Serper answered 500", host="jobs.lever.co")
    assert await due_runs(client) == []
    days_pass(settings, 1)
    assert await due_runs(client) == [combination]


async def test_a_failed_run_that_found_something_counts_as_failed(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    await report_adapters(client, "lever")
    await set_ats(client, "lever", "weekly")
    await save_key(client)
    (_, (search_id,)) = await a_title(client, "remote")
    run: dict[str, Any] = {"run_id": "run-1", "host": "jobs.lever.co"}
    await report_failure(client, search_id, "Serper answered 500", **run)
    await filed(client, search_id, result("https://jobs.lever.co/initech"), **run)
    days_pass(settings, 1)

    # Not a success, so not a week to wait
    assert await due_runs(client) == [(search_id, "jobs.lever.co", "serper")]


async def test_greenhouses_two_hosts_share_one_setting(client: httpx.AsyncClient) -> None:
    await report_adapters(client, "greenhouse")
    await save_key(client)
    (_, (search_id,)) = await a_title(client, "remote")
    assert await due_runs(client) == [
        (search_id, GREENHOUSE, "serper"),
        (search_id, OLD_GREENHOUSE, "serper"),
    ]

    await set_ats(client, "greenhouse", "off")

    assert await due_runs(client) == []


async def test_an_unsupported_ats_turned_on_is_searched_and_its_finds_become_leads(
    client: httpx.AsyncClient,
) -> None:
    await report_adapters(client, "lever")
    await save_key(client)
    (_, (search_id,)) = await a_title(client, "remote")
    assert ICIMS not in {host for _, host, _ in await due_runs(client)}

    await set_ats(client, "icims", "weekly")

    assert (search_id, ICIMS, "serper") in await due_runs(client)
    searched = (await client.get("/api/searches/atss")).json()
    assert [(ats["name"], ats["supported"], ats["frequency"]) for ats in searched] == [
        ("lever", True, "every_3_days"),
        ("icims", False, "weekly"),
    ]
    summary = await filed(
        client,
        search_id,
        result("https://careers-initech.icims.com/jobs/1234/staff-engineer/job", "Staff Engineer"),
        host=ICIMS,
    )
    assert summary["leads"] == 1
    (lead,) = await leads(client)
    assert (lead["ats"], lead["title"]) == ("icims", "Staff Engineer")
    assert (search_id, ICIMS, "serper") not in await due_runs(client)


async def test_a_title_turned_off_has_nothing_due_and_back_on_is_due_by_its_last_run(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    await report_adapters(client, "lever")
    await set_ats(client, "lever", "daily")
    await save_key(client)
    (title_id, (search_id,)) = await a_title(client, "remote")
    await filed(client, search_id, host="jobs.lever.co")
    days_pass(settings, 2)

    await set_frequency(client, title_id, "off")
    assert await due_runs(client) == []

    await set_frequency(client, title_id, "every_3_days")
    assert await due_runs(client) == []
    days_pass(settings, 1)
    assert await due_runs(client) == [(search_id, "jobs.lever.co", "serper")]
