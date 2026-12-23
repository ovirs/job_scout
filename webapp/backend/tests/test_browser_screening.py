"""Screening in the browser: the banner while pulled postings wait for a Google key, the
backlog in Settings, what the Google key's form says is sent, and the Screened out list with
its Evaluate anyway. The API tests cover the behaviour."""

from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import pytest
from board_helpers import ingested, pulled
from playwright.async_api import Page, expect
from test_etl_api import report_adapters
from test_evaluations import write_career_profile
from test_screening import BACKEND, DATA, PLATFORM, STAFF, add_google_key, by_title, noul, rules
from test_screening_rules import title
from test_watchlist import WAVE_1, watched

from job_scout.llm.fake import FakeLlm

pytestmark = pytest.mark.browser

PLATFORM_ENGINEER = "Platform Engineer"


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
    await expect(page.get_by_label("Screening", exact=True)).to_contain_text("gemini-decision-2")
    google = page.get_by_role("listitem", name="Google")
    await expect(google).to_contain_text(
        "never your Career Profile, Preferences, Deal Breakers or Writing Guide"
    )

    await add_google_key(client)
    await page.reload()

    await expect(page.get_by_role("heading", name="Screening")).to_be_visible()
    await expect(banner).to_be_hidden()


async def test_a_screened_out_posting_is_listed_with_its_scores_and_evaluated_anyway(
    page: Page,
    client: httpx.AsyncClient,
    fake_llm: FakeLlm,
    run_queued_tasks: Callable[[], Awaitable[None]],
) -> None:
    await write_career_profile(client)
    await report_adapters(client, *WAVE_1)
    await watched(client, "https://jobs.lever.co/acme")
    await add_google_key(client)
    await rules(client, [title(DATA, focuses=[BACKEND, PLATFORM])])
    answers: dict[str, dict[str, Any]] = {
        "Pastry Chef": {"title": noul(0.1)},
        "Platform Engineer": {"focus_1": noul(0.05), "focus_2": noul(0.1)},
    }
    fake_llm.decisions.decide_with(by_title(answers))
    await ingested(
        client,
        pulled("in"),
        pulled("chef", title="Pastry Chef"),
        pulled("pe", title=PLATFORM_ENGINEER),
    )
    await run_queued_tasks()
    # The evaluated posting screens out under tightened Screening Rules
    answers[DATA] = {"location": noul(0.2)}
    await rules(client, [title(DATA, focuses=[BACKEND, PLATFORM]), title(STAFF)])
    await run_queued_tasks()

    await page.goto("/#/")
    await page.get_by_role("tab", name="Screened out").click()

    rows = page.locator("ul.rows > li")
    evaluated = rows.filter(has_text=DATA)
    await expect(evaluated).to_contain_text("Location 0.20, needs 0.40")
    await expect(evaluated).to_contain_text("Score")  # its earlier Evaluation, still shown
    await expect(evaluated.get_by_role("button", name="Evaluate anyway")).to_be_visible()
    platform = rows.filter(has_text=PLATFORM_ENGINEER)
    await expect(platform).to_contain_text("Title 0.90")
    await expect(platform).to_contain_text("Location 0.90")
    await expect(platform).to_contain_text(f"Focus: {BACKEND['centres_on']} 0.05, needs 0.20")
    await expect(platform).to_contain_text(f"Focus: {PLATFORM['centres_on']} 0.10, needs 0.20")
    chef = rows.filter(has_text="Pastry Chef")
    await expect(chef).to_contain_text("Title 0.10, needs 0.50")

    await page.get_by_label("Failing").select_option("location")
    await expect(chef).to_be_hidden()
    await expect(evaluated).to_be_visible()
    await page.get_by_label("Failing").select_option("title")
    await expect(evaluated).to_be_hidden()
    await chef.get_by_role("button", name="Evaluate anyway").click()
    await expect(page.get_by_text("No open posting screened out.")).to_be_visible()

    await run_queued_tasks()
    await page.get_by_role("tab", name="Inbox").click()
    await expect(page.get_by_role("link", name="Pastry Chef")).to_be_visible()
