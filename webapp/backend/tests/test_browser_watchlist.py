"""The Watchlist page in the browser: under Scouting, pasting a URL, renaming and removing."""

import httpx
import pytest
from conftest import set_up_defaults, set_up_provider
from playwright.async_api import Dialog, Page, expect
from test_etl_api import report_adapters

pytestmark = pytest.mark.browser


async def test_a_company_is_watched_renamed_and_removed_from_the_watchlist_page(
    page: Page, api_url: str
) -> None:
    async with httpx.AsyncClient(base_url=api_url) as client:
        await set_up_provider(client)
        await set_up_defaults(client)
        await report_adapters(client, "greenhouse", "ashby", "lever")

    async def accept(dialog: Dialog) -> None:
        await dialog.accept()

    page.on("dialog", accept)
    await page.goto("/")
    scouting = page.get_by_role("navigation", name="Main").locator(".nav-group").first
    await expect(scouting).to_contain_text("Scouting")
    await scouting.get_by_role("link", name="Watchlist").click()
    await expect(page.get_by_role("heading", name="Watchlist")).to_be_visible()

    url = page.get_by_label("Board or posting URL")
    await url.fill("https://jobs.eu.lever.co/acme")
    await page.get_by_role("button", name="Watch").click()
    await expect(page.get_by_role("alert")).to_have_text(
        "EU Greenhouse / EU Lever boards are not supported yet."
    )

    await url.fill("https://jobs.ashbyhq.com/acme-ai/5f8b9c2e-aaaa-bbbb-cccc-ddddeeeeffff")
    await page.get_by_role("button", name="Watch").click()
    entry = page.get_by_role("listitem", name="Acme Ai")
    await expect(entry).to_contain_text("Ashby")
    await expect(entry).to_contain_text("Not pulled yet")

    await entry.get_by_role("button", name="Rename").click()
    await entry.get_by_label("Company name").fill("Acme AI")
    await entry.get_by_role("button", name="Save").click()
    renamed = page.get_by_role("listitem", name="Acme AI")
    await expect(renamed).to_be_visible()

    await renamed.get_by_role("button", name="Remove").click()
    await expect(page.get_by_text("No companies watched yet.")).to_be_visible()
