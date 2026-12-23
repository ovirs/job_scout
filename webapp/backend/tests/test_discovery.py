"""Discovery's results: the ETL submits each Search run's raw result URLs (Endpoint 5) and the
webapp files every one: a board on a supported ATS joins the Watchlist, under a daily limit;
a posting on a known unsupported ATS becomes a Lead; anything else is dropped."""

from typing import Any

import httpx
import psycopg
import pytest
from test_etl_api import ETL, etl_watchlist, report_adapters
from test_screening_rules import REMOTE_US, STAFF, location, saved, set_frequency, title
from test_searches import ids, report_failure, screen, search_run
from test_watchlist import WAVE_1, watched, watchlist

from job_scout.config import Settings
from job_scout.owners import LOCAL_USER_ID


@pytest.fixture
async def api(client: httpx.AsyncClient) -> httpx.AsyncClient:
    """The API after the ETL reported its Wave 1 adapters (Greenhouse, Ashby, Lever)."""
    await report_adapters(client, *WAVE_1)
    return client


async def searches_for(client: httpx.AsyncClient, *words: str) -> list[int]:
    """Searches for Staff Software Engineer with each search word, by id, in order."""
    await saved(client, [title(STAFF)], [location(REMOTE_US, search_words=list(words))])
    by_pairing = await ids(client)
    return [by_pairing[(STAFF, word)] for word in words]


async def a_search(client: httpx.AsyncClient) -> int:
    (search_id,) = await searches_for(client, "remote")
    return search_id


def result(url: str, title: str | None = None) -> dict[str, Any]:
    return {"url": url, "title": title}


async def submit(
    client: httpx.AsyncClient,
    search_id: int,
    *results: dict[str, Any],
    **run: Any,
) -> httpx.Response:
    return await client.post(
        "/api/etl/searches/results",
        json={**search_run(search_id, **run), "results": list(results)},
        headers=ETL,
    )


async def filed(
    client: httpx.AsyncClient, search_id: int, *results: dict[str, Any], **run: Any
) -> dict[str, int]:
    response = await submit(client, search_id, *results, **run)
    assert response.status_code == 200, response.text
    summary: dict[str, int] = response.json()
    return summary


async def leads(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    response = await client.get("/api/leads")
    assert response.status_code == 200
    found: list[dict[str, Any]] = response.json()
    return found


async def boards(client: httpx.AsyncClient) -> list[str]:
    """The boards on the Watchlist, by name."""
    return sorted(entry["ats_board"] for entry in await watchlist(client))


async def set_limit(client: httpx.AsyncClient, limit: int | None) -> httpx.Response:
    return await client.put("/api/settings/discovery", json={"limit_companies_per_run": limit})


def greenhouse(n: int) -> dict[str, Any]:
    """A posting on the nth of many Greenhouse boards."""
    return result(f"https://job-boards.greenhouse.io/company-{n:03}/jobs/{4000000 + n}")


def run_sql(settings: Settings, sql: str, **params: Any) -> None:
    """What no API does yet, or the passing of time."""
    with psycopg.connect(settings.database_url) as conn:
        conn.execute(sql, {"owner": LOCAL_USER_ID, **params})


def a_day_passes(settings: Settings) -> None:
    run_sql(
        settings,
        "UPDATE watchlist_entries SET discovered_at = discovered_at - interval '1 day'"
        " WHERE owner_id = %(owner)s",
    )


# Supported boards join the Watchlist


async def test_a_supported_board_or_posting_url_joins_the_watchlist_unverified(
    api: httpx.AsyncClient,
) -> None:
    search_id = await a_search(api)

    summary = await filed(
        api,
        search_id,
        result("https://job-boards.greenhouse.io/acme-robotics", "Jobs at Acme Robotics"),
        result("https://jobs.lever.co/initech/0b4f6d3e-1111-2222-3333-444455556666"),
        result("https://jobs.ashbyhq.com/Hooli/5f8b9c2e-aaaa-bbbb-cccc-ddddeeeeffff/application"),
    )

    assert summary == {"companies_added": 3, "companies_over_limit": 0, "leads": 0, "dropped": 0}
    entries = {entry["ats_board"]: entry for entry in await watchlist(api)}
    assert set(entries) == {"acme-robotics", "initech", "hooli"}
    acme = entries["acme-robotics"]
    assert (acme["ats"], acme["company_name"]) == ("greenhouse", "Acme Robotics")
    assert (acme["origin"], acme["verified"], acme["status"]) == ("discovery", False, "active")
    assert acme["discovered_by"] == {
        "id": search_id,
        "target_title": STAFF,
        "location_word": "remote",
    }
    assert acme["discovered_at"] is not None
    pulled = (await etl_watchlist(api)).json()
    assert sorted(entry["ats_board"] for entry in pulled) == ["acme-robotics", "hooli", "initech"]
    assert await leads(api) == []


async def test_many_postings_of_one_board_add_it_once(api: httpx.AsyncClient) -> None:
    search_id = await a_search(api)

    summary = await filed(
        api,
        search_id,
        result("https://job-boards.greenhouse.io/acme/jobs/1"),
        result("https://boards.greenhouse.io/Acme/jobs/2?gh_src=x"),
        result("https://job-boards.greenhouse.io/acme"),
    )

    assert summary["companies_added"] == 1
    assert await boards(api) == ["acme"]


async def test_an_ashby_board_with_spaces_in_its_name_is_added_once_by_its_name(
    api: httpx.AsyncClient,
) -> None:
    search_id = await a_search(api)

    summary = await filed(
        api,
        search_id,
        result("https://jobs.ashbyhq.com/solo%20funds/8ead1e0b-998c-4b81-9713-5442f9e3c8cc"),
        result(
            "https://jobs.ashbyhq.com/solo%20funds/0d0efac3-eac8-4a2d-ac25-f0858fccd7ef/application"
        ),
        result("https://jobs.ashbyhq.com/solo funds"),
    )

    assert summary == {"companies_added": 1, "companies_over_limit": 0, "leads": 0, "dropped": 0}
    (entry,) = await watchlist(api)
    assert (entry["ats"], entry["ats_board"], entry["company_name"]) == (
        "ashby",
        "solo funds",
        "Solo Funds",
    )


async def test_an_ashby_board_written_in_two_cases_is_added_once(api: httpx.AsyncClient) -> None:
    search_id = await a_search(api)

    summary = await filed(
        api,
        search_id,
        result("https://jobs.ashbyhq.com/EliseAI/8ead1e0b-998c-4b81-9713-5442f9e3c8cc"),
        result("https://jobs.ashbyhq.com/eliseai/0d0efac3-eac8-4a2d-ac25-f0858fccd7ef"),
        result("https://jobs.ashbyhq.com/eliseai"),
    )

    assert summary == {"companies_added": 1, "companies_over_limit": 0, "leads": 0, "dropped": 0}
    (entry,) = await watchlist(api)
    assert (entry["ats_board"], entry["company_name"]) == ("eliseai", "EliseAI")


async def test_submitting_the_same_results_again_changes_nothing(
    api: httpx.AsyncClient,
) -> None:
    search_id = await a_search(api)
    results = (
        result("https://jobs.lever.co/initech"),
        result("https://apply.workable.com/acme/j/A1B2C3D4E5/", "Data Engineer - Acme"),
    )
    await filed(api, search_id, *results)
    entries_before, leads_before = await watchlist(api), await leads(api)

    again = await filed(api, search_id, *results)

    assert again["companies_added"] == 0
    assert await watchlist(api) == entries_before
    assert await leads(api) == leads_before


async def test_a_run_is_recorded_as_ok_on_the_searches_screen(api: httpx.AsyncClient) -> None:
    search_id = await a_search(api)
    await report_failure(api, search_id, "Serper answered 429")

    await filed(api, search_id, result("https://jobs.lever.co/initech"))

    (search,) = (await screen(api))[0]["searches"]
    assert search["last_run_status"] == "ok"
    assert search["last_run_error"] is None
    assert search["last_run_at"] is not None


async def test_a_run_with_no_results_is_recorded_as_ok(api: httpx.AsyncClient) -> None:
    search_id = await a_search(api)

    summary = await filed(api, search_id)

    assert summary == {"companies_added": 0, "companies_over_limit": 0, "leads": 0, "dropped": 0}
    (search,) = (await screen(api))[0]["searches"]
    assert search["last_run_status"] == "ok"


async def test_a_board_already_watched_is_left_as_it_is(api: httpx.AsyncClient) -> None:
    pasted = await watched(api, "https://jobs.lever.co/initech")
    search_id = await a_search(api)

    summary = await filed(api, search_id, result("https://jobs.lever.co/initech/apply"))

    assert summary["companies_added"] == 0
    assert await watchlist(api) == [pasted]  # still the user's, not discovered


async def test_a_board_the_user_removed_is_never_added_again(api: httpx.AsyncClient) -> None:
    pasted = await watched(api, "https://jobs.lever.co/initech")
    await api.delete(f"/api/watchlist/{pasted['id']}")
    search_id = await a_search(api)

    summary = await filed(api, search_id, result("https://jobs.lever.co/initech"))

    assert summary["companies_added"] == 0
    assert await watchlist(api) == []
    assert (await etl_watchlist(api)).json() == []


@pytest.mark.parametrize("again", ["Perplexity", "perplexity"])
async def test_an_ashby_board_the_user_removed_is_never_added_again_in_either_case(
    api: httpx.AsyncClient, again: str
) -> None:
    pasted = await watched(api, "https://jobs.ashbyhq.com/Perplexity")
    await api.delete(f"/api/watchlist/{pasted['id']}")
    search_id = await a_search(api)

    summary = await filed(api, search_id, result(f"https://jobs.ashbyhq.com/{again}"))

    assert summary["companies_added"] == 0
    assert await watchlist(api) == []


async def test_a_board_rejected_by_discovery_is_never_added_again(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    search_id = await a_search(api)
    await filed(api, search_id, result("https://jobs.lever.co/staffing-co"))
    run_sql(
        settings,
        "UPDATE watchlist_entries SET status = 'rejected_by_discovery' WHERE owner_id = %(owner)s",
    )

    summary = await filed(api, search_id, result("https://jobs.lever.co/staffing-co"))

    assert summary["companies_added"] == 0
    assert [entry["status"] for entry in await watchlist(api)] == ["rejected_by_discovery"]
    assert (await etl_watchlist(api)).json() == []


@pytest.mark.parametrize("again", ["Perplexity", "perplexity"])
async def test_an_ashby_board_rejected_by_discovery_is_never_added_again_in_either_case(
    api: httpx.AsyncClient, settings: Settings, again: str
) -> None:
    search_id = await a_search(api)
    await filed(api, search_id, result("https://jobs.ashbyhq.com/Perplexity"))
    run_sql(
        settings,
        "UPDATE watchlist_entries SET status = 'rejected_by_discovery' WHERE owner_id = %(owner)s",
    )

    summary = await filed(api, search_id, result(f"https://jobs.ashbyhq.com/{again}"))

    assert summary["companies_added"] == 0
    assert [entry["status"] for entry in await watchlist(api)] == ["rejected_by_discovery"]


# The limit on companies a day's run adds


async def test_the_limit_is_on_at_50_by_default_and_stored_empty_when_off(
    client: httpx.AsyncClient,
) -> None:
    async def limit() -> int | None:
        response = await client.get("/api/settings/discovery")
        assert response.status_code == 200
        value: int | None = response.json()["limit_companies_per_run"]
        return value

    assert await limit() == 50

    assert (await set_limit(client, 10)).status_code == 200
    assert await limit() == 10

    assert (await set_limit(client, None)).status_code == 200
    assert await limit() is None

    assert (await set_limit(client, 0)).status_code == 422
    assert await limit() is None


async def test_by_default_a_days_run_adds_the_first_50_companies_found(
    api: httpx.AsyncClient,
) -> None:
    search_id = await a_search(api)

    summary = await filed(api, search_id, *(greenhouse(n) for n in range(55)))

    assert (summary["companies_added"], summary["companies_over_limit"]) == (50, 5)
    assert await boards(api) == [f"company-{n:03}" for n in range(50)]


async def test_the_limit_spans_every_run_of_the_day_in_ranking_order(
    api: httpx.AsyncClient,
) -> None:
    await set_limit(api, 3)
    first, second = await searches_for(api, "remote", "United States")

    await filed(api, first, greenhouse(4), greenhouse(2))
    summary = await filed(api, second, greenhouse(9), greenhouse(1), greenhouse(3))

    assert (summary["companies_added"], summary["companies_over_limit"]) == (1, 2)
    assert await boards(api) == ["company-002", "company-004", "company-009"]


async def test_boards_over_the_limit_are_added_by_a_later_days_run(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    await set_limit(api, 2)
    search_id = await a_search(api)
    results = [greenhouse(n) for n in range(5)]
    await filed(api, search_id, *results)
    assert await boards(api) == ["company-000", "company-001"]

    a_day_passes(settings)
    summary = await filed(api, search_id, *results)

    assert (summary["companies_added"], summary["companies_over_limit"]) == (2, 1)
    assert await boards(api) == [f"company-{n:03}" for n in range(4)]


async def test_with_the_limit_off_every_new_board_is_added(api: httpx.AsyncClient) -> None:
    await set_limit(api, None)
    search_id = await a_search(api)

    summary = await filed(api, search_id, *(greenhouse(n) for n in range(60)))

    assert (summary["companies_added"], summary["companies_over_limit"]) == (60, 0)
    assert len(await boards(api)) == 60


async def test_boards_already_held_take_no_room_under_the_limit(api: httpx.AsyncClient) -> None:
    await set_limit(api, 1)
    await watched(api, "https://job-boards.greenhouse.io/company-000")
    search_id = await a_search(api)

    summary = await filed(api, search_id, greenhouse(0), greenhouse(1), greenhouse(2))

    assert (summary["companies_added"], summary["companies_over_limit"]) == (1, 1)
    assert await boards(api) == ["company-000", "company-001"]


async def test_companies_added_then_removed_still_count_against_the_days_limit(
    api: httpx.AsyncClient,
) -> None:
    await set_limit(api, 1)
    search_id = await a_search(api)
    await filed(api, search_id, greenhouse(0))
    (entry,) = await watchlist(api)
    await api.delete(f"/api/watchlist/{entry['id']}")

    summary = await filed(api, search_id, greenhouse(1))

    assert (summary["companies_added"], summary["companies_over_limit"]) == (0, 1)


# Postings on unsupported ATSs become Leads


@pytest.mark.parametrize(
    ("url", "ats", "company_name", "posting_id"),
    [
        (
            "https://apply.workable.com/acme-robotics/j/A1B2C3D4E5/",
            "workable",
            "Acme Robotics",
            "A1B2C3D4E5",
        ),
        (
            "https://careers-initech.icims.com/jobs/12345/data-engineer/job",
            "icims",
            "Initech",
            "12345",
        ),
        (
            "https://ats.rippling.com/en-US/hooli/jobs/2b3c4d5e-0000-1111-2222-333344445555",
            "rippling",
            "Hooli",
            "2b3c4d5e-0000-1111-2222-333344445555",
        ),
        (
            "https://jobs.smartrecruiters.com/AcmeCorp/744000012345678-data-engineer",
            "smartrecruiters",
            "AcmeCorp",
            "744000012345678",
        ),
        (
            "https://acme.wd5.myworkdayjobs.com/en-US/External/job/Austin-TX/Data-Engineer_R123",
            "workday",
            "Acme",
            "/job/Austin-TX/Data-Engineer_R123",
        ),
    ],
)
async def test_a_posting_on_an_unsupported_ats_becomes_an_open_lead(
    api: httpx.AsyncClient, url: str, ats: str, company_name: str, posting_id: str
) -> None:
    search_id = await a_search(api)

    summary = await filed(api, search_id, result(url, "Data Engineer at Acme"))

    assert summary == {"companies_added": 0, "companies_over_limit": 0, "leads": 1, "dropped": 0}
    (lead,) = await leads(api)
    assert lead == {
        "id": lead["id"],
        "ats": ats,
        "ats_label": lead["ats_label"],
        "company_name": company_name,
        "posting_id": posting_id,
        "url": url,
        "title": "Data Engineer at Acme",
        "search_id": search_id,
        "status": "open",
        "first_seen_at": lead["first_seen_at"],
    }
    assert lead["first_seen_at"] is not None
    assert await watchlist(api) == []


async def test_a_posting_found_again_is_the_same_lead_kept_from_its_first_search(
    api: httpx.AsyncClient,
) -> None:
    first, second = await searches_for(api, "remote", "United States")
    await filed(api, first, result("https://apply.workable.com/acme/j/A1B2C3D4E5/", "First"))

    await filed(
        api,
        second,
        result("https://apply.workable.com/Acme/j/A1B2C3D4E5/apply?utm_source=x", "Second"),
    )

    (lead,) = await leads(api)
    assert lead["search_id"] == first
    assert lead["url"] == "https://apply.workable.com/acme/j/A1B2C3D4E5/"
    assert lead["title"] == "First"


@pytest.mark.parametrize(
    ("first_url", "again"),
    [
        (
            "https://ats.rippling.com/acme/jobs/2b3c4d5e-aaaa-bbbb-cccc-333344445555",
            "https://ats.rippling.com/en-US/acme/jobs/2B3C4D5E-AAAA-BBBB-CCCC-333344445555",
        ),
        (
            "https://acme.wd5.myworkdayjobs.com/en-US/External/job/Austin-TX/Data-Engineer_R123",
            "https://acme.wd5.myworkdayjobs.com/External/job/Austin-TX/Data-Engineer_R123/apply",
        ),
        (
            "https://acme.wd5.myworkdayjobs.com/External/job/Austin-TX/Data-Engineer_R123?q=1",
            "https://acme.wd5.myworkdayjobs.com/External/job/Austin-TX/Data-Engineer_R123"
            "/apply/applyManually",
        ),
    ],
    ids=["uuid-case", "workday-apply", "workday-apply-manually"],
)
async def test_one_posting_written_two_ways_is_one_lead(
    client: httpx.AsyncClient, first_url: str, again: str
) -> None:
    await report_adapters(client, *WAVE_1)  # neither Rippling nor Workday
    first, second = await searches_for(client, "remote", "United States")
    await filed(client, first, result(first_url))

    await filed(client, second, result(again, "Data Engineer"))

    (lead,) = await leads(client)
    assert (lead["search_id"], lead["url"], lead["title"]) == (first, first_url, "Data Engineer")
    assert (await screen(client))[0]["searches"][1]["leads_found"] == 0


async def test_a_posting_on_an_ashby_board_with_spaces_in_its_name_is_read(
    client: httpx.AsyncClient,
) -> None:
    await report_adapters(client, "greenhouse")  # not Ashby, so its postings are Leads
    search_id = await a_search(client)
    url = "https://jobs.ashbyhq.com/grindr%20llc/0D0EFAC3-EAC8-4A2D-AC25-F0858FCCD7EF/application"

    await filed(client, search_id, result(url))

    (lead,) = await leads(client)
    assert (lead["ats"], lead["company_name"], lead["posting_id"], lead["url"]) == (
        "ashby",
        "Grindr Llc",
        "0d0efac3-eac8-4a2d-ac25-f0858fccd7ef",
        url,
    )


async def test_a_posting_on_an_ashby_board_written_in_two_cases_is_one_lead(
    client: httpx.AsyncClient,
) -> None:
    await report_adapters(client, "greenhouse")  # not Ashby, so its postings are Leads
    search_id = await a_search(client)
    posting = "0d0efac3-eac8-4a2d-ac25-f0858fccd7ef"

    await filed(
        client,
        search_id,
        result(f"https://jobs.ashbyhq.com/EliseAI/{posting}"),
        result(f"https://jobs.ashbyhq.com/eliseai/{posting}"),
    )

    (lead,) = await leads(client)
    assert (lead["company_name"], lead["url"]) == (
        "EliseAI",
        f"https://jobs.ashbyhq.com/EliseAI/{posting}",
    )


async def test_postings_of_one_company_are_one_lead_each(api: httpx.AsyncClient) -> None:
    search_id = await a_search(api)

    await filed(
        api,
        search_id,
        result("https://apply.workable.com/acme/j/AAAA1111/"),
        result("https://apply.workable.com/acme/j/BBBB2222/"),
    )

    assert sorted(lead["posting_id"] for lead in await leads(api)) == ["AAAA1111", "BBBB2222"]


async def test_a_serper_title_fills_in_a_brave_only_lead(api: httpx.AsyncClient) -> None:
    search_id = await a_search(api)
    url = "https://apply.workable.com/acme/j/A1B2C3D4E5/"
    await filed(api, search_id, result(url), provider="brave")
    # Brave's results are URLs only: a title sent with one is not kept
    await filed(api, search_id, result(url, "Brave's snippet title"), provider="brave")
    assert [lead["title"] for lead in await leads(api)] == [None]

    await filed(api, search_id, result(url, "Data Engineer - Acme"), provider="serper")
    await filed(api, search_id, result(url), provider="brave")
    await filed(api, search_id, result(url, "Retitled"), provider="serper")

    assert [lead["title"] for lead in await leads(api)] == ["Data Engineer - Acme"]


async def test_a_url_without_its_scheme_is_kept_as_a_link(api: httpx.AsyncClient) -> None:
    search_id = await a_search(api)

    await filed(api, search_id, result("apply.workable.com/acme/j/A1B2C3D4E5/"))

    assert [lead["url"] for lead in await leads(api)] == [
        "https://apply.workable.com/acme/j/A1B2C3D4E5/"
    ]


async def test_a_blank_title_is_no_title(api: httpx.AsyncClient) -> None:
    search_id = await a_search(api)

    await filed(api, search_id, result("https://apply.workable.com/acme/j/A1B2C3D4E5/", "  "))

    assert [lead["title"] for lead in await leads(api)] == [None]


@pytest.mark.parametrize(
    "url",
    [
        # Bare boards on unsupported ATSs
        "https://apply.workable.com/acme",
        "https://careers-acme.icims.com/jobs",
        "https://ats.rippling.com/acme/jobs",
        "https://jobs.smartrecruiters.com/AcmeCorp",
        "https://acme.wd5.myworkdayjobs.com/en-US/External",
        # On no known ATS, or a host the app does not support yet
        "https://www.linkedin.com/jobs/view/123",
        "https://example.com/careers/data-engineer",
        "https://job-boards.eu.greenhouse.io/acme/jobs/4012345",
        "https://jobs.eu.lever.co/acme/0b4f6d3e-1111-2222-3333-444455556666",
        "not a url",
    ],
)
async def test_other_urls_are_dropped(api: httpx.AsyncClient, url: str) -> None:
    search_id = await a_search(api)

    summary = await filed(api, search_id, result(url, "Some title"))

    assert summary == {"companies_added": 0, "companies_over_limit": 0, "leads": 0, "dropped": 1}
    assert await watchlist(api) == []
    assert await leads(api) == []


async def test_before_any_adapter_report_every_known_ats_posting_is_a_lead(
    client: httpx.AsyncClient,
) -> None:
    search_id = await a_search(client)

    summary = await filed(
        client,
        search_id,
        result("https://job-boards.greenhouse.io/acme/jobs/4012345"),
        result("https://job-boards.greenhouse.io/initech"),
    )

    assert (summary["leads"], summary["dropped"]) == (1, 1)
    assert [(lead["ats"], lead["posting_id"]) for lead in await leads(client)] == [
        ("greenhouse", "4012345")
    ]
    assert await watchlist(client) == []


# The Search submitted for


async def test_results_for_no_such_search_are_refused(api: httpx.AsyncClient) -> None:
    response = await submit(api, 12345, result("https://jobs.lever.co/initech"))

    assert response.status_code == 404
    assert await watchlist(api) == []


async def test_results_of_a_search_the_rules_dropped_are_still_filed(
    api: httpx.AsyncClient,
) -> None:
    first = await saved(api, [title(STAFF)], [location(REMOTE_US, search_words=["remote"])])
    (search_id,) = (await ids(api)).values()
    (staff,) = first["target_titles"]
    await set_frequency(api, staff["id"], "off")

    summary = await filed(api, search_id, result("https://jobs.lever.co/initech"))

    assert summary["companies_added"] == 1
    (entry,) = await watchlist(api)
    assert entry["discovered_by"]["id"] == search_id


async def test_a_result_without_a_url_is_refused(api: httpx.AsyncClient) -> None:
    search_id = await a_search(api)

    response = await submit(api, search_id, result(" "))

    assert response.status_code == 422


# What each Search found, on the Searches screen


async def test_the_searches_screen_shows_the_companies_each_search_added_and_its_leads(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    first, second = await searches_for(api, "remote", "United States")
    await filed(api, first, greenhouse(1), greenhouse(2))
    run_sql(
        settings,
        "UPDATE watchlist_entries SET discovered_at = now() - interval '8 days'"
        " WHERE ats_board = 'company-001'",
    )
    await filed(
        api,
        first,
        greenhouse(3),
        result("https://apply.workable.com/acme/j/AAAA1111/"),
        result("https://apply.workable.com/acme/j/BBBB2222/"),
    )
    # Found again by the second Search: still the first Search's
    await filed(api, second, greenhouse(3), result("https://apply.workable.com/acme/j/AAAA1111/"))
    removed = next(e for e in await watchlist(api) if e["ats_board"] == "company-002")
    await api.delete(f"/api/watchlist/{removed['id']}")

    by_word = {search["location_word"]: search for search in (await screen(api))[0]["searches"]}
    yields = {
        word: (
            search["companies_added"],
            search["companies_added_last_7_days"],
            search["leads_found"],
        )
        for word, search in by_word.items()
    }
    assert yields == {"remote": (3, 2, 2), "United States": (0, 0, 0)}
    assert by_word["United States"]["last_run_status"] == "ok"
