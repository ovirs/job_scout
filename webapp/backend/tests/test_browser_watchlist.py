"""The Watchlist page in the browser: under Scouting, pasting a URL, renaming and removing."""

import httpx
import pytest
from board_helpers import ingested, pulled, report
from conftest import set_up_defaults, set_up_provider
from playwright.async_api import Dialog, Page, expect
from test_etl_api import report_adapters
from test_watchlist import watched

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


async def test_the_watchlist_page_shows_how_each_boards_last_pull_went(
    page: Page, api_url: str
) -> None:
    async with httpx.AsyncClient(base_url=api_url) as client:
        await set_up_provider(client)
        await set_up_defaults(client)
        await report_adapters(client, "lever")
        for board in ("acme", "globex", "hooli"):
            await watched(client, f"https://jobs.lever.co/{board}")
        await ingested(client, pulled("p1"), ats_board="acme")
        await report(client, "failed", "Lever answered 500", ats_board="globex")
        await report(client, "rate_limited", "Too Many Requests", ats_board="hooli")

    await page.goto("/#/watchlist")

    acme = page.get_by_role("listitem", name="Acme")
    await expect(acme).to_contain_text("Last pull OK")
    await expect(acme).to_contain_text("last pull just now")
    await expect(acme).not_to_contain_text("Unverified")
    globex = page.get_by_role("listitem", name="Globex")
    await expect(globex).to_contain_text("Unverified")
    await expect(globex).to_contain_text("Last pull failed")
    await expect(globex).to_contain_text("Lever answered 500")
    hooli = page.get_by_role("listitem", name="Hooli")
    await expect(hooli).to_contain_text("Last pull rate limited")
    await expect(hooli).to_contain_text("Too Many Requests")
