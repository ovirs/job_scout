"""Screening in the browser: the banner while pulled postings wait for a Google key, the
backlog in Settings, and what the Google key's form says is sent. The API tests cover the
behaviour."""

import httpx
import pytest
from board_helpers import ingested, pulled
from playwright.async_api import Page, expect
from test_etl_api import report_adapters
from test_screening import add_google_key, rules
from test_watchlist import WAVE_1, watched

pytestmark = pytest.mark.browser


async def test_without_a_google_key_the_banner_and_settings_say_postings_wait_unscreened(
    page: Page, api_url: str, client: httpx.AsyncClient
) -> None:
    await report_adapters(client, *WAVE_1)
    await watched(client, "https://jobs.lever.co/acme")
    await rules(client)
    await ingested(client, pulled("p1"), pulled("p2"))

    await page.goto("/#/settings")

    banner = page.get_by_role("status", name="Screening cannot run")
    await expect(banner).to_contain_text("Postings are not screened without a Google key")
    await expect(banner).to_contain_text("2 postings wait.")
    screening = page.get_by_role("definition").filter(has_text="never screened yet")
    await expect(screening).to_contain_text("2 (2 never screened yet)")
    await expect(page.get_by_text("gemini-decision-2")).to_be_visible()
    google = page.get_by_role("listitem", name="Google")
    await expect(google).to_contain_text(
        "never your Career Profile, Preferences, Deal Breakers or Writing Guide"
    )

    await add_google_key(client)
    await page.reload()

    await expect(page.get_by_role("heading", name="Screening")).to_be_visible()
    await expect(banner).to_be_hidden()
