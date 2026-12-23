"""The banner shown while automatic work waits for a Provider that refuses calls: what it
says, trying again from it, and the page showing work resume. The API tests cover the
behaviour."""

from collections.abc import Awaitable, Callable

import httpx
import pytest
from playwright.async_api import Page, expect
from test_waits import NO_CREDIT, api, refused  # noqa: F401  # fixtures

from job_scout.llm.fake import NO_DEAL_BREAKERS_JUDGED, FakeLlm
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
    await expect(page.get_by_text("Automatic work on this posting waits")).to_be_visible()

    fake_llm.evaluation.respond_with(NO_DEAL_BREAKERS_JUDGED)
    await banner.get_by_role("button", name="Try again").click()
    await expect(banner.get_by_role("button", name="Try again")).to_be_enabled()
    await run_queued_tasks()

    # Work resumed: advance past the 10-second polling interval so the page updates on its own
    await page.clock.fast_forward(10_000)
    await expect(banner).to_be_hidden(timeout=RECOVERY_SHOWN_MS)
    await expect(page.get_by_text("Automatic work on this posting waits")).to_be_hidden(
        timeout=RECOVERY_SHOWN_MS
    )
    await expect(page.get_by_role("button", name="Run the Evaluation again")).to_be_visible()
