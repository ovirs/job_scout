"""The First Run Budget in the browser: set in Settings, with what is spent of it there and on the
Costs page, and named by the banner once it is spent. The API tests cover the behaviour."""

from collections.abc import Awaitable, Callable

import httpx
import pytest
from playwright.async_api import Page, expect
from test_first_run_budget import first_run_board, first_runs_spend
from test_run_order import NEWEST, OLD, api, queue_automatic  # noqa: F401  # a fixture

from job_scout.config import Settings
from job_scout.runtime import Runtime

pytestmark = pytest.mark.browser


async def test_the_budget_is_set_and_once_spent_settings_the_banner_and_the_costs_page_say_so(
    page: Page,
    api_url: str,
    api: httpx.AsyncClient,  # noqa: F811  # the fixture imported
    settings: Settings,
    runtime: Runtime,
    run_queued_tasks: Callable[[], Awaitable[None]],
) -> None:
    first_runs_spend(settings, 9.5, provider="google")
    ids = await first_run_board(api, settings, old=OLD, newest=NEWEST)
    await page.goto("/#/settings/discover")
    budget = page.get_by_role("form", name="First Run Budget")
    amount = budget.get_by_label("Dollars for all First Runs")
    await expect(budget).to_contain_text("Spent: $9.50 of $75.00, for 1 call.")
    await expect(amount).to_have_value("75")
    spent = page.get_by_role("alert").filter(has_text="First Runs used up the First Run Budget")
    await expect(spent).to_be_hidden()

    await amount.fill("9.5")
    await budget.get_by_role("button", name="Save budget").click()

    await expect(spent).to_contain_text("Their work waits until you raise it or turn it off.")

    await queue_automatic(runtime, *ids.values())
    await run_queued_tasks()
    await page.reload()
    banner = page.get_by_role("status", name="Automatic work on First Runs waits")
    await expect(banner).to_contain_text(
        "First Runs used up the First Run Budget. 2 postings wait."
    )
    raise_budget = banner.get_by_role("link", name="raise or turn off the First Run Budget")
    await expect(raise_budget).to_have_attribute("href", "#/settings/discover")
    await expect(banner.get_by_role("button")).to_have_count(0)

    await page.goto("/#/costs")
    await expect(page.get_by_text("Spent of the First Run Budget: $9.50 of $9.50.")).to_be_visible()

    # Turned off, nothing waits any more
    await page.goto("/#/settings/discover")
    await budget.get_by_role("checkbox").uncheck()
    await budget.get_by_role("button", name="Save budget").click()
    await expect(budget).to_contain_text("Saved")
    await run_queued_tasks()
    await page.reload()
    await expect(budget).to_contain_text("with the budget off")
    await expect(banner).to_be_hidden()
    await page.goto("/#/costs")
    # With the two Evaluations it held, at $0.0174 each
    await expect(page.get_by_text("Budget: $9.5348, with the budget off.")).to_be_visible()
