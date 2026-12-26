"""The Watchlist: pasting a board's URL to watch it, renaming and removing entries, and what
the ETL reads from it."""

from typing import Any

import httpx
import pytest
from board_helpers import board_postings, ingested, pulled
from test_etl_api import etl_watchlist, report_adapters

WAVE_1 = ("greenhouse", "ashby", "lever")
EVERY_KNOWN_ATS = (
    "greenhouse",
    "ashby",
    "lever",
    "workday",
    "icims",
    "workable",
    "rippling",
    "smartrecruiters",
)


async def paste(client: httpx.AsyncClient, url: str) -> httpx.Response:
    return await client.post("/api/watchlist", json={"url": url})


async def watched(client: httpx.AsyncClient, url: str) -> dict[str, Any]:
    response = await paste(client, url)
    assert response.status_code == 201, response.text
    entry: dict[str, Any] = response.json()
    return entry


async def watchlist(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    """Every entry, by name, as adding one returns it: without what its company brings in,
    which `test_watchlist_view` covers."""
    entries: list[dict[str, Any]] = []
    while True:
        response = await client.get(
            "/api/watchlist",
            params={"sort": "name", "page": len(entries) // 100 + 1, "page_size": 100},
        )
        assert response.status_code == 200, response.text
        page = response.json()
        entries += page["items"]
        if len(entries) >= page["total"]:
            break
    added = ("filter", "stats", "evaluating", "evaluation_waiting")
    return [{k: v for k, v in entry.items() if k not in added} for entry in entries]


@pytest.fixture
async def api(client_without_provider: httpx.AsyncClient) -> httpx.AsyncClient:
    """The API after the ETL reported its Wave 1 adapters."""
    await report_adapters(client_without_provider, *WAVE_1)
    return client_without_provider


async def test_a_pasted_board_url_is_watched_unverified_and_named_from_its_slug(
    api: httpx.AsyncClient,
) -> None:
    entry = await watched(api, "https://job-boards.greenhouse.io/acme-robotics")

    assert entry["ats"] == "greenhouse"
    assert entry["ats_label"] == "Greenhouse"
    assert entry["ats_board"] == "acme-robotics"
    assert entry["company_name"] == "Acme Robotics"
    assert entry["origin"] == "manual"
    assert entry["verified"] is False
    assert entry["status"] == "active"
    assert entry["user_renamed"] is False
    assert entry["added_at"]
    assert await watchlist(api) == [entry]


async def test_a_pasted_posting_url_watches_its_board(api: httpx.AsyncClient) -> None:
    entry = await watched(api, "https://jobs.lever.co/acme/0b4f6d3e-1111-2222-3333-444455556666")

    assert (entry["ats"], entry["ats_board"], entry["company_name"]) == ("lever", "acme", "Acme")


@pytest.mark.parametrize(
    ("url", "ats", "ats_board", "company_name"),
    [
        ("https://job-boards.greenhouse.io/acme", "greenhouse", "acme", "Acme"),
        ("https://job-boards.greenhouse.io/acme/jobs/4012345", "greenhouse", "acme", "Acme"),
        ("https://boards.greenhouse.io/Acme/jobs/4012345?gh_src=x", "greenhouse", "acme", "Acme"),
        (
            "https://boards.greenhouse.io/embed/job_board?for=acme",
            "greenhouse",
            "acme",
            "Acme",
        ),
        (
            "https://boards.greenhouse.io/embed/job_board/js?for=acme",
            "greenhouse",
            "acme",
            "Acme",
        ),
        (
            "https://job-boards.greenhouse.io/embed/job_app?token=4012345&for=acme_labs",
            "greenhouse",
            "acme_labs",
            "Acme Labs",
        ),
        ("job-boards.greenhouse.io/acme", "greenhouse", "acme", "Acme"),  # no scheme
        ("https://jobs.ashbyhq.com/Acme", "ashby", "acme", "Acme"),
        # Ashby ignores case, so both spellings are one board; the name keeps the URL's capitals
        ("https://jobs.ashbyhq.com/Perplexity", "ashby", "perplexity", "Perplexity"),
        ("https://jobs.ashbyhq.com/perplexity", "ashby", "perplexity", "Perplexity"),
        (
            "https://jobs.ashbyhq.com/EliseAI/5f8b9c2e-aaaa-bbbb-cccc-ddddeeeeffff",
            "ashby",
            "eliseai",
            "EliseAI",
        ),
        (
            "https://jobs.ashbyhq.com/acme-ai/5f8b9c2e-aaaa-bbbb-cccc-ddddeeeeffff/application",
            "ashby",
            "acme-ai",
            "Acme Ai",
        ),
        # An Ashby board with spaces in its name, written `%20` or as they are: stored
        # decoded, with its postings and their application forms
        (
            "https://jobs.ashbyhq.com/solo%20funds",
            "ashby",
            "solo funds",
            "Solo Funds",
        ),
        (
            "https://jobs.ashbyhq.com/solo%20funds/8ead1e0b-998c-4b81-9713-5442f9e3c8cc",
            "ashby",
            "solo funds",
            "Solo Funds",
        ),
        (
            "https://jobs.ashbyhq.com/solo%20funds/8ead1e0b-998c-4b81-9713-5442f9e3c8cc"
            "/application",
            "ashby",
            "solo funds",
            "Solo Funds",
        ),
        ("https://jobs.ashbyhq.com/solo funds", "ashby", "solo funds", "Solo Funds"),
        ("https://jobs.ashbyhq.com/SoLo%20Funds", "ashby", "solo funds", "SoLo Funds"),
        (
            "https://jobs.ashbyhq.com/superhuman%20platform%20inc",
            "ashby",
            "superhuman platform inc",
            "Superhuman Platform Inc",
        ),
        ("https://jobs.lever.co/acme/", "lever", "acme", "Acme"),
        (
            "https://acme.wd5.myworkdayjobs.com/en-US/External_Careers",
            "workday",
            "acme.wd5.myworkdayjobs.com/External_Careers",
            "Acme",
        ),
        (
            "https://Acme.wd1.myworkdayjobs.com/Careers/job/Austin-TX/Data-Engineer_R123",
            "workday",
            "acme.wd1.myworkdayjobs.com/Careers",
            "Acme",
        ),
        (
            "https://careers-acme.icims.com/jobs/12345/data-engineer/job",
            "icims",
            "careers-acme",
            "Acme",
        ),
        ("https://apply.workable.com/acme/j/A1B2C3D4E5/", "workable", "acme", "Acme"),
        ("https://ats.rippling.com/acme/jobs", "rippling", "acme", "Acme"),
        ("https://ats.rippling.com/en-us/acme/jobs", "rippling", "acme", "Acme"),
        ("https://ats.rippling.com/hp/jobs", "rippling", "hp", "Hp"),
        ("https://ats.rippling.com/en-US/hp/jobs", "rippling", "hp", "Hp"),
        (
            "https://ats.rippling.com/acme/jobs/2b3c4d5e-0000-1111-2222-333344445555",
            "rippling",
            "acme",
            "Acme",
        ),
        (
            "https://jobs.smartrecruiters.com/AcmeCorp/744000012345678-data-engineer",
            "smartrecruiters",
            "AcmeCorp",
            "AcmeCorp",
        ),
    ],
)
async def test_every_known_ats_parses_its_board_and_posting_urls(
    client_without_provider: httpx.AsyncClient,
    url: str,
    ats: str,
    ats_board: str,
    company_name: str,
) -> None:
    await report_adapters(client_without_provider, *EVERY_KNOWN_ATS)

    entry = await watched(client_without_provider, url)

    assert (entry["ats"], entry["ats_board"], entry["company_name"]) == (
        ats,
        ats_board,
        company_name,
    )


async def test_pasting_before_any_adapter_report_says_the_pipelines_have_not_reported(
    client_without_provider: httpx.AsyncClient,
) -> None:
    response = await paste(client_without_provider, "https://job-boards.greenhouse.io/acme")

    assert response.status_code == 422
    assert "Pipelines have not reported their adapters yet" in response.json()["detail"]
    assert await watchlist(client_without_provider) == []


@pytest.mark.parametrize(
    "url",
    [
        "https://job-boards.eu.greenhouse.io/acme/jobs/4012345",
        "https://jobs.eu.lever.co/acme",
    ],
)
async def test_an_eu_greenhouse_or_lever_board_is_not_supported_yet(
    api: httpx.AsyncClient, url: str
) -> None:
    response = await paste(api, url)

    assert response.status_code == 422
    assert response.json()["detail"] == "EU Greenhouse / EU Lever boards are not supported yet."


async def test_a_known_but_unsupported_ats_is_named_in_the_refusal(api: httpx.AsyncClient) -> None:
    response = await paste(api, "https://acme.wd5.myworkdayjobs.com/External")

    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail.startswith("Workday boards are not supported yet")
    assert "Supported: Ashby, Greenhouse, Lever." in detail


async def test_after_an_empty_adapter_report_no_ats_is_supported(
    client_without_provider: httpx.AsyncClient,
) -> None:
    await report_adapters(client_without_provider)

    response = await paste(client_without_provider, "https://jobs.lever.co/acme")

    assert response.status_code == 422
    assert response.json()["detail"].startswith("Lever boards are not supported yet")


@pytest.mark.parametrize(
    "url",
    [
        "https://www.linkedin.com/jobs/view/123",
        "https://acme.com/careers",
        "https://jobs.lever.co/",
        "not a url at all",
        "ftp://jobs.lever.co/acme",
        "https://acme.wd5.myworkdayjobs.com/en-US/",
        "https://acme.wd5.myworkdayjobs.com/en-US/job/Austin-TX/Data-Engineer_R123",
        "https://ats.rippling.com/en-US",
        "https://apply.workable.com/j",
        "https://jobs.smartrecruiters.com/oneclick-ui",
        # An encoded separator is never part of a board's name
        "https://jobs.ashbyhq.com/acme%2Fjobs",
        "https://jobs.ashbyhq.com/acme%3Fx",
    ],
)
async def test_an_unrecognised_url_gets_its_own_refusal(api: httpx.AsyncClient, url: str) -> None:
    response = await paste(api, url)

    assert response.status_code == 422
    assert response.json()["detail"].startswith("This is not a board or posting URL on a known ATS")


async def test_the_refusals_are_distinct(client_without_provider: httpx.AsyncClient) -> None:
    not_reported = await paste(client_without_provider, "https://jobs.lever.co/acme")
    await report_adapters(client_without_provider, "greenhouse")
    regional = await paste(client_without_provider, "https://jobs.eu.lever.co/acme")
    unsupported = await paste(client_without_provider, "https://jobs.lever.co/acme")
    unrecognised = await paste(client_without_provider, "https://acme.com/careers")

    details = {r.json()["detail"] for r in [not_reported, regional, unsupported, unrecognised]}
    assert len(details) == 4


async def test_pasting_a_board_already_watched_is_refused(api: httpx.AsyncClient) -> None:
    entry = await watched(api, "https://jobs.lever.co/acme")

    response = await paste(api, "https://jobs.lever.co/acme/0b4f6d3e-1111-2222-3333-444455556666")

    assert response.status_code == 409
    assert response.json()["detail"] == "Acme is already on the Watchlist."
    assert await watchlist(api) == [entry]


async def test_pasting_an_ashby_board_already_watched_in_another_case_is_refused(
    api: httpx.AsyncClient,
) -> None:
    entry = await watched(api, "https://jobs.ashbyhq.com/EliseAI")

    response = await paste(api, "https://jobs.ashbyhq.com/eliseai")

    assert response.status_code == 409
    assert response.json()["detail"] == "EliseAI is already on the Watchlist."
    assert await watchlist(api) == [entry]


async def test_a_manual_paste_skips_the_discovery_rejection_gate(api: httpx.AsyncClient) -> None:
    """A slug that reads like a test board would fail Discovery's check; a paste is the user's
    own choice, so it is watched as it is."""
    entry = await watched(api, "https://job-boards.greenhouse.io/acme-sandbox-test")

    assert entry["status"] == "active"
    assert [e["ats_board"] for e in (await etl_watchlist(api)).json()] == ["acme-sandbox-test"]


async def test_the_etl_reads_the_entries_to_pull(api: httpx.AsyncClient) -> None:
    await watched(api, "https://jobs.lever.co/acme")
    await watched(api, "https://job-boards.greenhouse.io/globex")

    response = await etl_watchlist(api)

    assert response.status_code == 200
    assert response.json() == [
        {"ats": "lever", "ats_board": "acme", "verified": False, "company_name": "Acme"},
        {"ats": "greenhouse", "ats_board": "globex", "verified": False, "company_name": "Globex"},
    ]


async def test_the_etl_reads_the_entries_of_one_ats(api: httpx.AsyncClient) -> None:
    await watched(api, "https://jobs.lever.co/acme")
    await watched(api, "https://job-boards.greenhouse.io/globex")

    response = await etl_watchlist(api, ats="greenhouse")

    assert [entry["ats_board"] for entry in response.json()] == ["globex"]


async def rename(client: httpx.AsyncClient, entry_id: int, name: str) -> httpx.Response:
    return await client.patch(f"/api/watchlist/{entry_id}", json={"company_name": name})


async def test_renaming_an_entry_records_the_users_name(api: httpx.AsyncClient) -> None:
    entry = await watched(api, "https://jobs.ashbyhq.com/acme-ai")

    response = await rename(api, entry["id"], "  Acme AI  ")

    assert response.status_code == 200
    assert response.json()["company_name"] == "Acme AI"
    assert response.json()["user_renamed"] is True
    assert [e["company_name"] for e in await watchlist(api)] == ["Acme AI"]
    assert [e["company_name"] for e in (await etl_watchlist(api)).json()] == ["Acme AI"]


async def test_renaming_an_entry_renames_every_job_posting_from_its_board(
    api: httpx.AsyncClient,
) -> None:
    entry = await watched(api, "https://jobs.ashbyhq.com/acme-ai")
    await watched(api, "https://jobs.ashbyhq.com/globex")
    await ingested(api, pulled("open"), pulled("closed"), ats="ashby", ats_board="acme-ai")
    await ingested(api, pulled("open"), ats="ashby", ats_board="acme-ai")
    await ingested(api, pulled("other"), ats="ashby", ats_board="globex")

    await rename(api, entry["id"], "Acme AI")

    assert await companies(api) == {"open": "Acme AI", "closed": "Acme AI", "other": "Globex"}


async def test_an_entry_cannot_be_renamed_to_nothing(api: httpx.AsyncClient) -> None:
    entry = await watched(api, "https://jobs.lever.co/acme")

    assert (await rename(api, entry["id"], "   ")).status_code == 422


async def test_an_unknown_entry_is_not_found(api: httpx.AsyncClient) -> None:
    assert (await rename(api, 999, "Acme")).status_code == 404
    assert (await api.delete("/api/watchlist/999")).status_code == 404


async def test_removing_an_entry_stops_watching_it_and_keeps_its_postings(
    api: httpx.AsyncClient,
) -> None:
    entry = await watched(api, "https://jobs.lever.co/acme")
    await ingested(api, pulled("p1"))

    response = await api.delete(f"/api/watchlist/{entry['id']}")

    assert response.status_code == 204
    assert await watchlist(api) == []
    assert (await etl_watchlist(api)).json() == []
    assert await companies(api) == {"p1": "Acme"}
    assert (await rename(api, entry["id"], "Acme Inc")).status_code == 404


async def test_pasting_a_removed_entry_again_watches_it_again(api: httpx.AsyncClient) -> None:
    entry = await watched(api, "https://jobs.lever.co/acme")
    await rename(api, entry["id"], "Acme Inc")
    await api.delete(f"/api/watchlist/{entry['id']}")

    again = await watched(api, "https://jobs.lever.co/acme/0b4f6d3e-1111-2222-3333-444455556666")

    assert again["id"] == entry["id"]
    assert again["company_name"] == "Acme Inc"
    assert again["status"] == "active"
    assert [e["id"] for e in await watchlist(api)] == [entry["id"]]
    assert [e["ats_board"] for e in (await etl_watchlist(api)).json()] == ["acme"]


async def companies(client: httpx.AsyncClient) -> dict[str, str]:
    """Each pulled posting's company, by the ATS's id of it."""
    return {key: posting["company"] for key, posting in (await board_postings(client)).items()}
