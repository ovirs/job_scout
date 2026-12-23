"""The Costs page in the browser: under App, what this month cost per LLM Provider, step, day
and First Run and the requests of each Search Provider, and the same of a past month."""

from datetime import UTC, datetime, timedelta

import httpx
import pytest
from conftest import set_up_defaults, set_up_provider
from playwright.async_api import Page, expect
from test_costs import called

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
        ["ProviderCallsCost", "Anthropic1$1.25", "OpenAI1unknown", "Total2$1.25 + 1 unknown"]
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

    await expect(providers).to_have_text(["ProviderCallsCost", "Google1$3.50", "Total1$3.50"])
    await expect(page.get_by_text(f"No Evaluations in {last_month:%B %Y}.")).to_be_visible()
    await expect(searches.first).to_have_text("Search ProviderRequestsMonthly Cap now")
    await expect(page.get_by_role("combobox", name="Month")).to_have_value(
        last_month.date().isoformat()
    )
