"""Searches: made from the Screening Rules (each Target Title searched for, paired with each
search word), handed to the ETL with the search hosts of the supported ATSs, and shown with
the ATSs searched and how their last run went."""

import uuid
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
from test_etl_api import ETL, report_adapters
from test_screening_rules import NYC, REMOTE_US, STAFF, as_saved, location, saved, title

from job_scout.llm.fake import FakeLlm
from job_scout.screening_rules.search_words import LocationSearchWords

RunTasks = Callable[[], Awaitable[None]]

DATA = "Data Engineer"


async def screen(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    response = await client.get("/api/searches")
    assert response.status_code == 200
    groups: list[dict[str, Any]] = response.json()
    return groups


async def pairings(client: httpx.AsyncClient) -> list[tuple[str, str]]:
    """The Searches the ETL is handed, as `(target_title, location_word)`, in order."""
    response = await client.get("/api/etl/searches", headers=ETL)
    assert response.status_code == 200
    return [(s["target_title"], s["location_word"]) for s in response.json()["searches"]]


async def ids(client: httpx.AsyncClient) -> dict[tuple[str, str], int]:
    response = await client.get("/api/etl/searches", headers=ETL)
    return {(s["target_title"], s["location_word"]): s["id"] for s in response.json()["searches"]}


GREENHOUSE = "job-boards.greenhouse.io"


def search_run(search_id: int, **changed: Any) -> dict[str, Any]:
    """A Search Run, as the ETL reports it: a new one each time, unless given its `run_id`."""
    return {
        "run_id": str(uuid.uuid4()),
        "search_id": search_id,
        "host": GREENHOUSE,
        "provider": "serper",
        "kind": "full",
        "requests": 1,
        **changed,
    }


async def report_failure(
    client: httpx.AsyncClient, search_id: int, error: str, **run: Any
) -> httpx.Response:
    return await client.post(
        "/api/etl/searches/failures",
        json={**search_run(search_id, **run), "error": error},
        headers=ETL,
    )


# Made from the Screening Rules


async def test_there_are_no_searches_until_screening_rules_make_some(
    client: httpx.AsyncClient,
) -> None:
    assert await screen(client) == []
    assert await pairings(client) == []


async def test_saving_screening_rules_makes_one_search_per_searched_title_and_search_word(
    client: httpx.AsyncClient,
) -> None:
    await saved(
        client,
        [title(STAFF), title(DATA), title("Platform Engineer", search=False)],
        [
            location(REMOTE_US, search_words=["remote", "United States"]),
            location(NYC, search_words=["New York"]),
        ],
    )

    assert await pairings(client) == [
        (STAFF, "remote"),
        (STAFF, "United States"),
        (STAFF, "New York"),
        (DATA, "remote"),
        (DATA, "United States"),
        (DATA, "New York"),
    ]
    groups = await screen(client)
    assert [group["target_title"] for group in groups] == [STAFF, DATA]
    assert [search["location_word"] for search in groups[0]["searches"]] == [
        "remote",
        "United States",
        "New York",
    ]
    assert groups[0]["searches"][0] == {
        "id": groups[0]["searches"][0]["id"],
        "location_word": "remote",
        "last_run_at": None,  # never run
        "last_run_status": None,
        "last_run_error": None,
        "companies_added": 0,
        "companies_added_last_7_days": 0,
        "leads_found": 0,
    }


async def test_a_search_word_two_locations_share_makes_one_search(
    client: httpx.AsyncClient,
) -> None:
    await saved(
        client,
        [title(STAFF)],
        [
            location(REMOTE_US, search_words=["remote", "United States"]),
            location(NYC, search_words=["Remote", "New York"]),
        ],
    )

    assert await pairings(client) == [
        (STAFF, "remote"),
        (STAFF, "United States"),
        (STAFF, "New York"),
    ]


async def test_search_words_the_llm_writes_make_their_searches(
    client: httpx.AsyncClient, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    await saved(client, [title(STAFF)], [location(REMOTE_US)])
    assert await pairings(client) == []  # no search words yet

    fake_llm.location_search_words.respond_with(
        LocationSearchWords(search_words=["remote", "United States"])
    )
    await run_queued_tasks()

    assert await pairings(client) == [(STAFF, "remote"), (STAFF, "United States")]


async def test_searches_whose_title_or_word_is_gone_are_dropped_and_new_ones_made(
    client: httpx.AsyncClient,
) -> None:
    first = await saved(
        client,
        [title("Staff Engineer"), title(DATA)],
        [location(REMOTE_US, search_words=["remote", "United States"])],
    )
    before = await ids(client)
    (staff, data), (remote_us,) = as_saved(first)

    await saved(
        client,
        [{**staff, "title": STAFF}],  # reworded; Data Engineer removed
        [{**remote_us, "search_words": ["remote", "USA"]}],
    )

    after = await ids(client)
    assert list(after) == [(STAFF, "remote"), (STAFF, "USA")]
    assert not set(after.values()) & set(before.values())


async def test_turning_search_off_drops_a_titles_searches_and_on_again_brings_them_back(
    client: httpx.AsyncClient,
) -> None:
    first = await saved(
        client, [title(STAFF), title(DATA)], [location(REMOTE_US, search_words=["remote"])]
    )
    before = await ids(client)
    (staff, data), locations = as_saved(first)

    off = await saved(client, [staff, {**data, "search": False}], locations)
    assert await pairings(client) == [(STAFF, "remote")]

    (staff, data), locations = as_saved(off)
    await saved(client, [staff, {**data, "search": True}], locations)
    assert await ids(client) == before  # the same Searches, so what they found still points at them


async def test_a_search_spelt_differently_in_case_stays_the_same_search(
    client: httpx.AsyncClient,
) -> None:
    first = await saved(client, [title(STAFF)], [location(REMOTE_US, search_words=["Remote"])])
    (search_id,) = (await ids(client)).values()
    titles, (remote_us,) = as_saved(first)

    await saved(client, titles, [{**remote_us, "search_words": ["remote"]}])

    assert await ids(client) == {(STAFF, "remote"): search_id}


# The ETL's endpoints


async def search_hosts(client: httpx.AsyncClient) -> list[str]:
    response = await client.get("/api/etl/searches", headers=ETL)
    assert response.status_code == 200
    hosts: list[str] = response.json()["search_hosts"]
    return hosts


async def searched_atss(client: httpx.AsyncClient) -> list[dict[str, str]]:
    """The ATSs Discovery searches, as the Searches screen shows them."""
    response = await client.get("/api/searches/atss")
    assert response.status_code == 200
    atss: list[dict[str, str]] = response.json()
    return atss


async def test_no_ats_is_searched_until_the_etl_reports_an_adapter(
    client: httpx.AsyncClient,
) -> None:
    assert await search_hosts(client) == []
    assert await searched_atss(client) == []

    await report_adapters(client)  # an ETL that ships none

    assert await search_hosts(client) == []
    assert await searched_atss(client) == []


async def test_only_the_supported_atss_are_searched(client: httpx.AsyncClient) -> None:
    await report_adapters(client, "lever", "greenhouse")

    assert await search_hosts(client) == [
        "job-boards.greenhouse.io",
        "boards.greenhouse.io",
        "jobs.lever.co",
    ]
    assert await searched_atss(client) == [
        {"name": "greenhouse", "label": "Greenhouse"},
        {"name": "lever", "label": "Lever"},
    ]


async def test_an_ats_is_searched_from_the_report_of_its_adapter_and_not_after_one_without_it(
    client: httpx.AsyncClient,
) -> None:
    greenhouse = ["job-boards.greenhouse.io", "boards.greenhouse.io"]
    await report_adapters(client, "greenhouse")
    assert await search_hosts(client) == greenhouse

    await report_adapters(client, "greenhouse", "workday")
    assert await search_hosts(client) == [*greenhouse, "myworkdayjobs.com"]

    await report_adapters(client, "workday")
    assert await search_hosts(client) == ["myworkdayjobs.com"]
    assert await searched_atss(client) == [{"name": "workday", "label": "Workday"}]


async def test_a_failed_run_is_shown_on_the_searches_screen_with_its_error(
    client: httpx.AsyncClient,
) -> None:
    await saved(client, [title(STAFF)], [location(REMOTE_US, search_words=["remote", "USA"])])
    failed_id = (await ids(client))[(STAFF, "remote")]

    response = await report_failure(client, failed_id, "Serper answered 429")

    assert response.status_code == 204
    failed, never_run = (await screen(client))[0]["searches"]
    assert failed["last_run_status"] == "failed"
    assert failed["last_run_error"] == "Serper answered 429 (on job-boards.greenhouse.io)"
    assert failed["last_run_at"] is not None
    assert never_run["last_run_status"] is None


async def test_a_failure_report_is_idempotent_on_retry(client: httpx.AsyncClient) -> None:
    await saved(client, [title(STAFF)], [location(REMOTE_US, search_words=["remote"])])
    (search_id,) = (await ids(client)).values()

    first = await report_failure(client, search_id, "Timed out", run_id="one")
    retried = await report_failure(client, search_id, "Timed out", run_id="one")

    assert first.status_code == retried.status_code == 204
    (search,) = (await screen(client))[0]["searches"]
    assert (search["last_run_status"], search["last_run_error"]) == (
        "failed",
        "Timed out (on job-boards.greenhouse.io)",
    )


async def test_a_failure_of_a_search_the_rules_dropped_is_still_accepted(
    client: httpx.AsyncClient,
) -> None:
    first = await saved(client, [title(STAFF)], [location(REMOTE_US, search_words=["remote"])])
    (search_id,) = (await ids(client)).values()
    (staff,), locations = as_saved(first)
    await saved(client, [{**staff, "search": False}], locations)

    response = await report_failure(client, search_id, "Timed out")

    assert response.status_code == 204
    assert await screen(client) == []


async def test_a_failure_of_no_such_search_is_refused(client: httpx.AsyncClient) -> None:
    unknown = await report_failure(client, 12345, "Timed out")
    blank = await report_failure(client, 1, "  ")

    assert unknown.status_code == 404
    assert blank.status_code == 422
