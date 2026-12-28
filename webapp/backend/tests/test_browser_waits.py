"""The banner shown while automatic work waits for a Provider that refuses calls: what it
says, trying again from it, and the page showing work resume. The API tests cover the
behaviour."""

from collections.abc import Awaitable, Callable

import httpx
import pytest
from playwright.async_api import Page, expect
from test_model_prices import UNPRICED, queue_automatic_on, save_price
from test_run_order import NEWEST, board
from test_waits import NO_CREDIT, api, refused  # noqa: F401  # fixtures

from job_scout.llm.fake import NO_DEAL_BREAKERS_JUDGED, FakeLlm, FakeModelLister
from job_scout.runtime import Runtime

pytestmark = pytest.mark.browser

# A view of waiting work looks again every 10 seconds
RECOVERY_SHOWN_MS = 15_000


async def test_the_banner_names_the_provider_the_reason_and_postings_and_work_resumes_on_its_own(
    page: Page,
    api_url: str,
    api: httpx.AsyncClient,  # noqa: F811  # the fixture imported
    runtime: Runtime,
    fake_llm: FakeLlm,
    run_queued_tasks: Callable[[], Awaitable[None]],
) -> None:
    ids = await refused(api, runtime, fake_llm, run_queued_tasks)

    await page.clock.install()
    await page.goto(f"/#/job-postings/{ids['newer']}")

    banner = page.get_by_role("status", name="Automatic work on Anthropic waits")
    await expect(banner).to_contain_text("Anthropic refuses calls because of your account.")
    await expect(banner).to_contain_text("3 postings wait.")
    await expect(banner).to_contain_text(NO_CREDIT.reason)
    await expect(banner).to_contain_text("One call is tried again at")
    new_key = banner.get_by_role("link", name="save a new key in Settings")
    await expect(new_key).to_have_attribute("href", "#/settings/accounts")
    await expect(page.get_by_text("Automatic work on this posting waits")).to_be_visible()

    fake_llm.evaluation.respond_with(NO_DEAL_BREAKERS_JUDGED)
    # Its try is queued once the API answers: the button is still enabled just after the click
    async with page.expect_response("**/try-again"):
        await banner.get_by_role("button", name="Try again").click()
    await run_queued_tasks()

    # Work resumed: advance past the 10-second polling interval so the page updates on its own
    await page.clock.fast_forward(10_000)
    await expect(banner).to_be_hidden(timeout=RECOVERY_SHOWN_MS)
    await expect(page.get_by_text("Automatic work on this posting waits")).to_be_hidden(
        timeout=RECOVERY_SHOWN_MS
    )
    await page.get_by_text("Run it again, or on another model").click()
    await expect(page.get_by_role("button", name="Run the Evaluation again")).to_be_visible()


async def test_the_banner_names_the_model_whose_price_is_missing(
    page: Page,
    api: httpx.AsyncClient,  # noqa: F811  # the fixture imported
    runtime: Runtime,
    fake_lister: FakeModelLister,
    run_queued_tasks: Callable[[], Awaitable[None]],
) -> None:
    fake_lister.listings["openai"] = [UNPRICED]
    await api.put("/api/settings/providers/openai/key", json={"api_key": "sk-openai"})
    ids = await board(api, posting=NEWEST)
    await queue_automatic_on(runtime, UNPRICED, ids["posting"])
    await run_queued_tasks()

    await page.clock.install()
    await page.goto("/")

    banner = page.get_by_role("status", name="Automatic work on gpt-5 waits")
    await expect(banner).to_contain_text("gpt-5 has no price")
    await expect(banner).to_contain_text("1 posting waits.")
    fix = banner.get_by_role("link", name="add its price under Models and prices in Settings")
    await expect(fix).to_have_attribute("href", "#/settings/models")
    await expect(banner.get_by_role("button")).to_have_count(0)

    await save_price(api)
    await run_queued_tasks()

    await page.clock.fast_forward(10_000)
    await expect(banner).to_be_hidden(timeout=RECOVERY_SHOWN_MS)
