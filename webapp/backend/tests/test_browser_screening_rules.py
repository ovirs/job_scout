"""The Screening Rules page in the browser: under About you, a Target Title with a Focus and
an Acceptable Location saved, and its search words written in the background, then edited."""

import asyncio
from collections.abc import Awaitable, Callable

import httpx
import pytest
from conftest import set_up_defaults, set_up_provider
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page, Route, expect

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


async def test_a_late_answer_to_a_frequency_change_keeps_rules_saved_since(
    page: Page, api_url: str
) -> None:
    async with httpx.AsyncClient(base_url=api_url) as client:
        await set_up_provider(client)
        await set_up_defaults(client)
        response = await client.post(
            "/api/screening-rules/versions",
            json={
                "target_titles": [{"title": "Staff Software Engineer"}],
                "acceptable_locations": [{"location": "remote in US", "search_words": ["remote"]}],
            },
        )
        assert response.status_code == 201, response.text
    release = asyncio.Event()

    async def answer_late(route: Route) -> None:
        answered = await route.fetch()  # the change is saved now; its answer arrives later
        await release.wait()
        await route.fulfill(response=answered)

    await page.route("**/api/screening-rules/target-titles/*/frequency", answer_late)
    await page.goto("/#/screening-rules")
    await expect(page.get_by_text("Version 1,")).to_be_visible()
    await page.get_by_label("Search for this").select_option("weekly")
    await page.get_by_role("button", name="Add Target Title").click()
    added = page.get_by_role("listitem", name="New Target Title")
    await added.get_by_label("Target Title", exact=True).fill("Data Engineer")
    await page.get_by_role("button", name="Save").click()
    await expect(page.get_by_text("Version 2,")).to_be_visible()

    release.set()

    staff = page.get_by_role("listitem", name="Staff Software Engineer")
    await expect(staff.get_by_text("Saved", exact=True)).to_be_visible()
    await expect(page.get_by_text("Version 2,")).to_be_visible()
    await expect(page.get_by_role("listitem", name="Data Engineer")).to_be_visible()
    await expect(staff.get_by_label("Search for this")).to_have_value("weekly")
    # Saving again keeps the title added meanwhile
    await staff.get_by_label("Target Title", exact=True).fill("Staff Engineer")
    await page.get_by_role("button", name="Save").click()
    await expect(page.get_by_text("Version 3,")).to_be_visible()
    async with httpx.AsyncClient(base_url=api_url) as client:
        rules = (await client.get("/api/screening-rules")).json()
    assert [(each["title"], each["frequency"]) for each in rules["target_titles"]] == [
        ("Staff Engineer", "weekly"),
        ("Data Engineer", "daily"),
    ]


async def test_a_late_answer_to_reading_the_rules_again_keeps_rules_saved_since(
    page: Page, api_url: str
) -> None:
    async with httpx.AsyncClient(base_url=api_url) as client:
        await set_up_provider(client)
        await set_up_defaults(client)
        response = await client.post(
            "/api/screening-rules/versions",
            json={
                "target_titles": [{"title": "Staff Software Engineer"}],
                "acceptable_locations": [{"location": "remote in US", "search_words": ["remote"]}],
            },
        )
        assert response.status_code == 201, response.text
    release = asyncio.Event()
    settled = asyncio.Event()

    async def answer_late(route: Route) -> None:
        answered = await route.fetch()  # reads version 1; its answer arrives after version 2
        await release.wait()
        try:
            await route.fulfill(response=answered)
        except PlaywrightError:
            pass  # the page called the read off
        settled.set()

    await page.goto("/#/screening-rules")
    await expect(page.get_by_text("Version 1,")).to_be_visible()
    await page.route("**/api/screening-rules", answer_late)
    staff = page.get_by_role("listitem", name="Staff Software Engineer")
    await staff.get_by_label("Search for this").select_option("weekly")
    await expect(staff.get_by_text("Saved", exact=True)).to_be_visible()
    # Coming back to the page reads the rules again
    await page.evaluate("window.dispatchEvent(new Event('visibilitychange'))")
    await page.get_by_role("button", name="Add Target Title").click()
    added = page.get_by_role("listitem", name="New Target Title")
    await added.get_by_label("Target Title", exact=True).fill("Data Engineer")
    await page.get_by_role("button", name="Save").click()
    await expect(page.get_by_text("Version 2,")).to_be_visible()

    release.set()
    await settled.wait()

    await expect(page.get_by_text("Version 2,")).to_be_visible()
    await expect(page.get_by_role("listitem", name="Data Engineer")).to_be_visible()
    # Saving again keeps the title added meanwhile
    await staff.get_by_label("Target Title", exact=True).fill("Staff Engineer")
    await page.get_by_role("button", name="Save").click()
    await expect(page.get_by_text("Version 3,")).to_be_visible()
    async with httpx.AsyncClient(base_url=api_url) as client:
        rules = (await client.get("/api/screening-rules")).json()
    assert [(each["title"], each["frequency"]) for each in rules["target_titles"]] == [
        ("Staff Engineer", "weekly"),
        ("Data Engineer", "daily"),
    ]


async def test_a_late_answer_to_reading_the_rules_again_keeps_a_frequency_changed_since(
    page: Page, api_url: str
) -> None:
    async with httpx.AsyncClient(base_url=api_url) as client:
        await set_up_provider(client)
        await set_up_defaults(client)
        response = await client.post(
            "/api/screening-rules/versions",
            json={
                "target_titles": [{"title": "Staff Software Engineer"}],
                "acceptable_locations": [{"location": "remote in US", "search_words": ["remote"]}],
            },
        )
        assert response.status_code == 201, response.text
    release = asyncio.Event()
    settled = asyncio.Event()

    async def answer_late(route: Route) -> None:
        answered = await route.fetch()  # reads daily; its answer arrives after weekly is saved
        await release.wait()
        try:
            await route.fulfill(response=answered)
        except PlaywrightError:
            pass  # the page called the read off
        settled.set()

    await page.goto("/#/screening-rules")
    await expect(page.get_by_text("Version 1,")).to_be_visible()
    await page.route("**/api/screening-rules", answer_late)
    # Coming back to the page reads the rules again
    await page.evaluate("window.dispatchEvent(new Event('visibilitychange'))")
    staff = page.get_by_role("listitem", name="Staff Software Engineer")
    await staff.get_by_label("Search for this").select_option("weekly")
    await expect(staff.get_by_text("Saved", exact=True)).to_be_visible()

    release.set()
    await settled.wait()

    await expect(staff.get_by_text("Saved", exact=True)).to_be_visible()
    await expect(staff.get_by_label("Search for this")).to_have_value("weekly")
