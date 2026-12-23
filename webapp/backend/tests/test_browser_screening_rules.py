"""The Screening Rules page in the browser: under About you, a Target Title with a Focus and
an Acceptable Location saved, and its search words written in the background, then edited."""

from collections.abc import Awaitable, Callable

import httpx
import pytest
from conftest import set_up_defaults, set_up_provider
from playwright.async_api import Page, expect

from job_scout.llm.fake import FakeLlm
from job_scout.llm.interface import Failure
from job_scout.screening_rules.search_words import LocationSearchWords

pytestmark = pytest.mark.browser


async def test_screening_rules_are_saved_and_a_locations_search_words_written_then_edited(
    page: Page,
    api_url: str,
    fake_llm: FakeLlm,
    run_queued_tasks: Callable[[], Awaitable[None]],
) -> None:
    async with httpx.AsyncClient(base_url=api_url) as client:
        await set_up_provider(client)
        await set_up_defaults(client)
    fake_llm.location_search_words.respond_with(
        LocationSearchWords(search_words=["remote", "United States"])
    )

    await page.goto("/")
    about_you = page.get_by_role("navigation", name="Main").locator(".nav-group").nth(1)
    await expect(about_you).to_contain_text("About you")
    await about_you.get_by_role("link", name="Screening Rules").click()
    await expect(page.get_by_role("heading", name="Screening Rules")).to_be_visible()
    await expect(page.get_by_text("No Screening Rules yet.")).to_be_visible()

    await page.get_by_role("button", name="Add Target Title").click()
    await page.get_by_label("Target Title", exact=True).fill("Staff Software Engineer")
    await expect(page.get_by_text("Searched for daily once saved")).to_be_visible()
    await page.get_by_role("button", name="Add Focus").click()
    await page.get_by_label("The work centres on").fill("backend work on APIs and data services")
    await page.get_by_label("It is not").fill("infrastructure or machine learning")
    await page.get_by_role("button", name="Add Acceptable Location").click()
    await page.get_by_label("Acceptable Location", exact=True).fill("remote in US")
    await expect(page.get_by_text("Search words are written when you save.")).to_be_visible()
    await page.get_by_role("button", name="Save").click()

    await expect(page.get_by_text("Version 1,")).to_be_visible()
    await expect(page.get_by_text("Writing search words…")).to_be_visible()
    await run_queued_tasks()
    location = page.get_by_role("listitem", name="remote in US")
    await expect(location).to_contain_text("Search words: remote · United States")
    await expect(page.get_by_text("Version 2,")).to_be_visible()

    await location.get_by_role("button", name="Edit search words").click()
    await location.get_by_label("Search word 2").fill("USA")
    await page.get_by_role("button", name="Save").click()

    await expect(page.get_by_text("Version 3,")).to_be_visible()
    await expect(location).to_contain_text("Search words: remote · USA")
    await expect(page.get_by_label("It is not")).to_have_value("infrastructure or machine learning")

    # How often it is searched for is saved at once, and is no new version
    often = page.get_by_label("Search for this")
    await expect(often).to_have_value("daily")
    await often.select_option("weekly")
    await expect(page.get_by_text("Saved", exact=True)).to_be_visible()
    await page.reload()
    await expect(page.get_by_label("Search for this")).to_have_value("weekly")
    await expect(page.get_by_text("Version 3,")).to_be_visible()


async def test_after_a_failed_generation_the_user_types_only_the_second_search_word(
    page: Page,
    api_url: str,
    fake_llm: FakeLlm,
    run_queued_tasks: Callable[[], Awaitable[None]],
) -> None:
    async with httpx.AsyncClient(base_url=api_url) as client:
        await set_up_provider(client)
        await set_up_defaults(client)
        saved = await client.post(
            "/api/screening-rules/versions",
            json={"acceptable_locations": [{"location": "remote in US"}]},
        )
        assert saved.status_code == 201
    fake_llm.location_search_words.respond_with(Failure("rejected", "The model is gone"))
    await run_queued_tasks()

    await page.goto("/#/screening-rules")
    location = page.get_by_role("listitem", name="remote in US")
    await expect(location.get_by_role("alert")).to_have_text(
        "Could not write the search words: The model is gone"
    )
    await location.get_by_role("button", name="Type them yourself").click()
    await location.get_by_label("Search word 2").fill("USA")
    await page.get_by_role("button", name="Save").click()

    await expect(location).to_contain_text("Search words: USA")
