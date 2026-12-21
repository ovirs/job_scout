"""The banner shown while automatic work waits for a Provider that refuses calls: what it
says, and trying again from it. The API tests cover the behaviour."""

from collections.abc import Awaitable, Callable

import httpx
import pytest
from playwright.async_api import Page, expect
from test_waits import NO_CREDIT, api, refused, runtime  # noqa: F401  # fixtures

from job_scout.llm.fake import NO_DEAL_BREAKERS_JUDGED, FakeLlm
from job_scout.runtime import Runtime

pytestmark = pytest.mark.browser


async def test_the_banner_names_the_provider_the_reason_and_the_postings_and_tries_again(
    page: Page,
    api_url: str,
    api: httpx.AsyncClient,  # noqa: F811  # the fixture imported
    runtime: Runtime,  # noqa: F811
    fake_llm: FakeLlm,
    run_queued_tasks: Callable[[], Awaitable[None]],
) -> None:
    await refused(api, runtime, fake_llm, run_queued_tasks)

    await page.goto("/#/settings")

    banner = page.get_by_role("status", name="Automatic work on Anthropic waits")
    await expect(banner).to_contain_text("Anthropic refuses calls because of your account.")
    await expect(banner).to_contain_text("3 postings wait.")
    await expect(banner).to_contain_text(NO_CREDIT.reason)
    await expect(banner).to_contain_text("One call is tried again at")

    fake_llm.evaluation.respond_with(NO_DEAL_BREAKERS_JUDGED)
    await banner.get_by_role("button", name="Try again").click()
    await expect(banner.get_by_role("button", name="Try again")).to_be_enabled()
    await run_queued_tasks()
    await page.reload()

    await expect(page.get_by_role("heading", name="Settings")).to_be_visible()
    await expect(banner).to_be_hidden()
