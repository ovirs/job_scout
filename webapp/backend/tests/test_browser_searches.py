"""The Searches page in the browser: under Scouting, the Searches that saving Screening Rules
made, grouped by Target Title, a failed run shown with its error, and a run whose results
were filed shown with the companies and Leads it found; and which ATSs are searched."""

from collections.abc import Awaitable, Callable

import httpx
import pytest
from conftest import set_up_defaults, set_up_provider
from playwright.async_api import Page, expect
from test_etl_api import ETL, report_adapters
from test_searches import ids, report_failure, search_run

from job_scout.llm.fake import FakeLlm
from job_scout.screening_rules.search_words import LocationSearchWords

pytestmark = pytest.mark.browser


async def test_saved_screening_rules_make_searches_shown_by_target_title(
    page: Page,
    api_url: str,
    fake_llm: FakeLlm,
    run_queued_tasks: Callable[[], Awaitable[None]],
) -> None:
    async with httpx.AsyncClient(base_url=api_url) as client:
        await set_up_provider(client)
        await set_up_defaults(client)
    fake_llm.location_search_words.respond_with(
        LocationSearchWords(search_words=["remote", "United States"])
    )

    await page.goto("/#/searches")
    await expect(page.get_by_role("heading", name="Searches")).to_be_visible()
    await expect(page.get_by_text("No Searches yet.")).to_be_visible()

    await page.goto("/#/screening-rules")
    await page.get_by_role("button", name="Add Target Title").click()
    await page.get_by_label("Target Title", exact=True).fill("Staff Software Engineer")
    await page.get_by_role("button", name="Add Acceptable Location").click()
    await page.get_by_label("Acceptable Location", exact=True).fill("remote in US")
    await page.get_by_role("button", name="Save").click()
    await expect(page.get_by_text("Version 1,")).to_be_visible()
    await run_queued_tasks()
    await expect(page.get_by_text("Version 2,")).to_be_visible()

    scouting = page.get_by_role("navigation", name="Main").locator(".nav-group").first
    await expect(scouting).to_contain_text("Scouting")
    await scouting.get_by_role("link", name="Searches").click()
    staff = page.get_by_role("region", name="Staff Software Engineer")
    await expect(staff.get_by_role("heading", name="Staff Software Engineer")).to_be_visible()
    remote = staff.get_by_role("listitem", name="remote")
    await expect(remote).to_contain_text("Never run")
    await expect(staff.get_by_role("listitem", name="United States")).to_contain_text("Never run")

    async with httpx.AsyncClient(base_url=api_url) as client:
        search_id = (await ids(client))[("Staff Software Engineer", "remote")]
        reported = await report_failure(client, search_id, "Serper answered 429")
        assert reported.status_code == 204
    await page.reload()

    await expect(remote).to_contain_text("Failed")
    await expect(remote).to_contain_text("Serper answered 429 (on job-boards.greenhouse.io)")
    await expect(remote).to_contain_text("Last run")

    async with httpx.AsyncClient(base_url=api_url) as client:
        await report_adapters(client, "greenhouse")
        filed = await client.post(
            "/api/etl/searches/results",
            json={
                **search_run(search_id),
                "results": [
                    {"url": "https://job-boards.greenhouse.io/acme/jobs/1", "title": None},
                    {"url": "https://apply.workable.com/initech/j/A1B2C3/", "title": "Data"},
                ],
            },
            headers=ETL,
        )
        assert filed.status_code == 200
    await page.reload()

    await expect(remote).to_contain_text("OK")
    await expect(remote).to_contain_text("1 company added (1 in the last 7 days) · 1 Lead found")
    await expect(staff.get_by_role("listitem", name="United States")).to_contain_text(
        "0 companies added (0 in the last 7 days) · 0 Leads found"
    )


async def test_the_page_shows_which_atss_are_searched(page: Page, api_url: str) -> None:
    async with httpx.AsyncClient(base_url=api_url) as client:
        await set_up_provider(client)
        await set_up_defaults(client)

    await page.goto("/#/searches")
    none = page.get_by_text("Discovery makes no searches: no ATS is searched.")
    await expect(none).to_be_visible()
    searched = page.get_by_text("ATSs searched:")
    await expect(searched).to_have_count(0)

    async with httpx.AsyncClient(base_url=api_url) as client:
        await report_adapters(client, "lever", "greenhouse")
    await page.reload()

    await expect(searched).to_contain_text(
        "ATSs searched: Greenhouse (every 3 days), Lever (every 3 days)."
    )
    await expect(none).to_have_count(0)
