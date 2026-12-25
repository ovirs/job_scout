"""A Provider's Monthly Cap in the browser: set in Settings, named by the banner once reached
with when work resumes, and a posting it holds evaluated now. The API tests cover the
behaviour."""

from collections.abc import Awaitable, Callable
from datetime import date

import httpx
import pytest
from board_helpers import ingested, pulled
from playwright.async_api import Page, expect
from test_pipeline_extraction import api, posting  # noqa: F401  # a fixture
from test_provider_caps import first_of_next_month, set_cap, spend

from job_scout.config import Settings

pytestmark = pytest.mark.browser


async def test_a_cap_is_set_and_once_reached_the_banner_says_so_and_a_posting_is_evaluated_now(
    page: Page,
    api_url: str,
    api: httpx.AsyncClient,  # noqa: F811  # the fixture imported
    settings: Settings,
    run_queued_tasks: Callable[[], Awaitable[None]],
) -> None:
    spend(settings, 9.5, provider="google")
    await page.goto("/#/settings/accounts")
    cap = page.get_by_role("form", name="Monthly Cap on Google")
    await expect(cap).to_contain_text("This month: $9.50 of its Monthly Cap of $25.00, for 1 call")
    await expect(cap.get_by_label("Dollars a month")).to_have_value("25")

    await cap.get_by_label("Dollars a month").fill("9.5")
    await cap.get_by_role("button", name="Save cap").click()

    first = date.fromisoformat(first_of_next_month())
    resumes = f"resumes on {first.day} {first:%B %Y} (UTC)"
    await expect(page.get_by_role("listitem", name="Google").get_by_role("alert")).to_contain_text(
        resumes
    )

    await ingested(api, pulled("p1"))
    await run_queued_tasks()
    posting_id = (await posting(api, "p1"))["id"]
    await page.goto(f"/#/job-postings/{posting_id}")
    await page.reload()

    banner = page.get_by_role("status", name="Automatic work on Google waits")
    await expect(banner).to_contain_text("Google reached its Monthly Cap. 1 posting waits.")
    await expect(banner).to_contain_text(resumes.replace("resumes", "Work resumes"))
    raise_cap = banner.get_by_role("link", name="raise or turn off the cap in Settings")
    await expect(raise_cap).to_have_attribute("href", "#/settings/accounts")
    await expect(page.get_by_text("Automatic work on this posting waits for its")).to_be_visible()

    await page.goto("/")
    await page.get_by_role("tab", name="Not evaluated").click()
    row = page.get_by_role("listitem").filter(has_text="Data Engineer")
    await expect(row).to_contain_text("Screening waiting")
    await row.get_by_role("button", name="Evaluate now").click()
    await expect(row).to_contain_text("Evaluation queued")
    await run_queued_tasks()
    await expect(page.get_by_text("Every untriaged posting is evaluated.")).to_be_visible()

    # Acted on, a posting whose work is held is due none, so it no longer offers it
    await ingested(api, pulled("p1"), pulled("p2"))
    await run_queued_tasks()
    await page.goto(f"/#/job-postings/{(await posting(api, 'p2'))['id']}")
    await expect(page.get_by_role("button", name="Evaluate now")).to_be_visible()
    await page.get_by_role("button", name="Maybe").click()
    await expect(page.get_by_text("This posting has not been evaluated yet.")).to_be_visible()
    await expect(page.get_by_role("button", name="Evaluate now")).to_be_hidden()

    # Turned off, nothing waits any more
    await set_cap(api, None, "google")
    await run_queued_tasks()
    await page.goto("/#/settings/accounts")
    await page.reload()
    await expect(cap.get_by_role("checkbox")).not_to_be_checked()
    await expect(banner).to_be_hidden()
