"""The Costs page in the browser: under App, what this month cost per LLM Provider, step, day
and First Run and the requests of each Search Provider, and the same of a past month; and what
Discovery found for its requests, in the last 30 days or all time."""

from datetime import UTC, datetime, timedelta

import httpx
import pytest
from conftest import set_up_defaults, set_up_provider
from playwright.async_api import Page, expect
from test_costs import called
from test_discovery import a_search, filed, result
from test_etl_api import report_adapters
from test_monthly_caps import LEVER
from test_search_frequencies import days_pass

from job_scout.config import Settings
from job_scout.months import month_of, start

pytestmark = pytest.mark.browser


async def test_this_months_costs_are_shown_and_those_of_a_past_month_once_picked(
    page: Page, api_url: str, settings: Settings
) -> None:
    async with httpx.AsyncClient(base_url=api_url) as client:
        await set_up_provider(client)
        await set_up_defaults(client)
        await client.put(
            "/api/settings/search-providers/brave/monthly-cap", json={"monthly_cap": None}
        )
    this_month = start(month_of(datetime.now(UTC)))
    last_month = start(month_of(this_month - timedelta(days=1)))
    called(settings, this_month, 1.25, automatic=True)
    called(settings, this_month, None, provider="openai", step="cover_letter")
    called(settings, last_month, 3.5, provider="google", step="screening", automatic=True)

    await page.goto("/#/settings")
    await page.get_by_role("navigation").get_by_role("link", name="Costs").click()

    providers = page.get_by_role("table", name="Cost per LLM Provider").get_by_role("row")
    await expect(providers).to_have_text(
        [
            "ProviderCallsCostToward its Monthly CapMonthly Cap",
            "Anthropic1$1.25$1.25$25.00",
            "OpenAI1unknownunknown$25.00",
            "Total2$1.25 + 1 unknown",
        ]
    )
    steps = page.get_by_role("table", name="Cost per step").get_by_role("row")
    await expect(steps).to_have_text(
        [
            "StepAutomaticStarted by you",
            "Cover Letter–unknown (1 call)",
            "Evaluation$1.25 (1 call)–",
        ]
    )
    days = page.get_by_role("table", name="Evaluation cost per day").get_by_role("row")
    await expect(days.nth(1)).to_have_text(f"1 {this_month:%B %Y}1$1.25")
    await expect(page.get_by_text("No First Run has cost anything yet.")).to_be_visible()
    searches = page.get_by_role("table", name="Requests per Search Provider").get_by_role("row")
    await expect(searches).to_have_text(
        ["Search ProviderRequestsMonthly Cap", "Serper02,000", "Brave0Off"]
    )

    await page.get_by_role("combobox", name="Month").select_option(f"{last_month:%B %Y}")

    await expect(providers).to_have_text(
        [
            "ProviderCallsCostToward its Monthly CapMonthly Cap now",
            "Google1$3.50$3.50$25.00",
            "Total1$3.50",
        ]
    )
    await expect(page.get_by_text(f"No Evaluations in {last_month:%B %Y}.")).to_be_visible()
    await expect(searches.first).to_have_text("Search ProviderRequestsMonthly Cap now")
    await expect(page.get_by_role("combobox", name="Month")).to_have_value(
        last_month.date().isoformat()
    )


async def test_a_month_that_did_not_load_is_tried_again(
    page: Page, api_url: str, settings: Settings
) -> None:
    async with httpx.AsyncClient(base_url=api_url) as client:
        await set_up_provider(client)
        await set_up_defaults(client)
    this_month = start(month_of(datetime.now(UTC)))
    last_month = start(month_of(this_month - timedelta(days=1)))
    called(settings, last_month, 3.5)
    await page.goto("/#/costs")
    month = page.get_by_role("combobox", name="Month")
    await expect(month).to_have_value(this_month.date().isoformat())

    await page.route("**/api/costs?month=*", lambda route: route.fulfill(status=500))
    await month.select_option(f"{last_month:%B %Y}")
    # Only once the page's own three retries, over 7 seconds, have failed too
    await expect(page.get_by_text("Could not load the costs.")).to_be_visible(timeout=20_000)
    await page.unroute("**/api/costs?month=*")
    await page.get_by_role("button", name="Try again").click()

    await expect(month).to_have_value(last_month.date().isoformat())
    providers = page.get_by_role("table", name="Cost per LLM Provider")
    await expect(providers).to_contain_text("$3.50")


async def test_what_discovery_found_is_shown_for_the_last_30_days_or_all_time(
    page: Page, api_url: str, settings: Settings
) -> None:
    async with httpx.AsyncClient(base_url=api_url) as client:
        await set_up_provider(client)
        await set_up_defaults(client)
        await report_adapters(client, "lever")
        search_id = await a_search(client)
        await filed(client, search_id, result("https://jobs.lever.co/old"), host=LEVER, requests=3)
        days_pass(settings, 31)
        await filed(client, search_id, result("https://jobs.lever.co/new"), host=LEVER)

    await page.goto("/#/costs")

    header = "ATSRequestsCompanies addedWith a posting screened in"
    atss = page.get_by_role("table", name="Discovery results per ATS").get_by_role("row")
    await expect(atss).to_have_text([header, "Lever110"])
    kinds = page.get_by_role("table", name="Discovery results per kind of Search Run")
    await expect(kinds.get_by_role("row").nth(1)).to_have_text("Full Sweeps110")

    await page.get_by_role("combobox", name="Period").select_option("All time")

    await expect(atss).to_have_text([header, "Lever420"])
    providers = page.get_by_role("table", name="Discovery results per Search Provider")
    await expect(providers.get_by_role("row").nth(1)).to_have_text("Serper420")
