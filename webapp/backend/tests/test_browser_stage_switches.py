"""The switches of Screening, extraction and Evaluation in the browser: turning them in Settings,
and how a stage that is off shows there and on the Activity page. `test_stage_switches` covers
what a switch does to the work."""

import re

import httpx
import pytest
from playwright.async_api import Locator, Page, Route, expect
from settings_helpers import section_entry
from test_activity import a_worker, switch_off, the_looks_run
from test_browser_activity import RunTasks
from test_browser_settings_structure import everything_works, marked
from test_run_order import NEWEST, OLD, api, board  # noqa: F401
from test_watchlist_view import screened

from job_scout.config import Settings
from job_scout.runtime import Runtime

pytestmark = pytest.mark.browser

SWITCHES = "/api/settings/stage-switches"


def the_switch(page: Page) -> Locator:
    """The one switch of the open section."""
    return page.get_by_role("switch")


@pytest.mark.parametrize(
    ("section", "stage", "marks"),
    [
        ("screen", "screening", ["Screen", "Read", "Evaluate"]),
        ("read", "extraction", ["Read", "Evaluate"]),
        ("evaluate", "evaluation", ["Evaluate"]),
    ],
)
async def test_each_stage_is_switched_off_and_on_in_its_section(
    page: Page, api_url: str, section: str, stage: str, marks: list[str]
) -> None:
    all_on = {"screening": True, "extraction": True, "evaluation": True}
    async with httpx.AsyncClient(base_url=api_url) as client:
        await everything_works(client)
        await page.goto(f"/#/settings/{section}")
        await expect(the_switch(page)).to_be_checked()
        assert await marked(page) == {}

        # Saved as it is switched, and every stage it holds work back from says so
        await the_switch(page).click()
        title = f"{stage.capitalize()} is switched off"
        notice = page.get_by_text(f"{title}.", exact=True)
        await expect(notice).to_be_visible()
        await expect(the_switch(page)).to_be_enabled()
        await expect(the_switch(page)).not_to_be_checked()
        assert (await client.get(SWITCHES)).json() == {**all_on, stage: False}
        assert await marked(page) == dict.fromkeys(marks, title)

        await page.reload()
        await expect(the_switch(page)).not_to_be_checked()

        await the_switch(page).click()
        await expect(notice).to_be_hidden()
        await expect(the_switch(page)).to_be_checked()
        assert (await client.get(SWITCHES)).json() == all_on
        assert await marked(page) == {}


async def test_no_other_section_has_a_switch(page: Page, api_url: str) -> None:
    async with httpx.AsyncClient(base_url=api_url) as client:
        await everything_works(client)

    for section, name in (("write", "Write"), ("discover", "Discover")):
        await page.goto(f"/#/settings/{section}")
        await expect(page.get_by_role("heading", name=name, level=3)).to_be_visible()
        await page.wait_for_load_state("networkidle")
        await expect(the_switch(page)).to_have_count(0)


async def test_a_switch_that_could_not_be_saved_stays_as_it_was(page: Page, api_url: str) -> None:
    async with httpx.AsyncClient(base_url=api_url) as client:
        await everything_works(client)

    async def fail(route: Route) -> None:
        await route.fulfill(status=500, body="")

    await page.route(f"**{SWITCHES}/*", fail)
    await page.goto("/#/settings/evaluate")
    await the_switch(page).click()

    await expect(page.get_by_text("Could not switch it. Try again.")).to_be_visible()
    await expect(the_switch(page)).to_be_checked()


async def test_a_later_stage_links_to_the_switch_that_holds_its_work(
    page: Page, api_url: str
) -> None:
    async with httpx.AsyncClient(base_url=api_url) as client:
        await everything_works(client)
        await switch_off(client, "extraction")

    await page.goto("/#/settings/evaluate")
    await expect(the_switch(page)).to_be_checked()  # its own is on
    await page.get_by_role("link", name="Fix in Read").click()

    await expect(page).to_have_url("/#/settings/read")
    await expect(the_switch(page)).not_to_be_checked()


async def test_activity_says_which_stages_are_held_by_a_switch_and_links_to_it(
    page: Page,
    api: httpx.AsyncClient,  # noqa: F811  # the fixture imported
    settings: Settings,
    runtime: Runtime,
    run_queued_tasks: RunTasks,
) -> None:
    ids = await board(api, older=OLD, newer=NEWEST)
    for name in ids:
        screened(settings, name)
    await switch_off(api, "extraction")
    await the_looks_run(runtime, run_queued_tasks)
    a_worker(settings)

    await page.goto("/#/activity")
    await expect(page.get_by_text("Idle, with some work held")).to_be_visible()
    extraction = page.get_by_role("button", name=re.compile("^Extraction"))
    evaluation = page.get_by_role("button", name="Evaluation")
    await expect(extraction).to_contain_text("Held: switched off in Settings")
    await expect(extraction).to_contain_text("2 to do")
    await expect(evaluation).to_contain_text("Held: Extraction is switched off in Settings")
    await expect(page.get_by_role("button", name="Screening")).not_to_contain_text("Held")
    line = page.get_by_text("Extraction is switched off in Settings. Holds 2 postings.")
    await expect(line).to_have_count(1)

    # Under a later stage's card too, which has none of the work itself
    await evaluation.click()
    await expect(page.get_by_text("Holds 2 postings before Evaluation.")).to_be_visible()
    await page.get_by_role("button", name="Screening").click()
    await expect(page.get_by_text("Holds 2 postings")).to_be_hidden()
    await extraction.click()
    await expect(line).to_be_visible()

    await page.get_by_role("link", name="switch it on in Settings").click()
    await expect(page).to_have_url("/#/settings/read")
    await the_switch(page).click()
    await expect(the_switch(page)).to_be_checked()
    await page.get_by_role("navigation", name="Main").get_by_role("link", name="Activity").click()
    await expect(extraction).to_be_visible()
    for card in (extraction, evaluation):
        await expect(card).not_to_contain_text("Held")
    await expect(line).to_have_count(0)


async def test_activity_says_a_stage_is_off_with_nothing_to_hold(
    page: Page,
    api: httpx.AsyncClient,  # noqa: F811  # the fixture imported
    settings: Settings,
    runtime: Runtime,
    run_queued_tasks: RunTasks,
) -> None:
    await the_looks_run(runtime, run_queued_tasks)
    a_worker(settings)
    await switch_off(api, "evaluation")

    await page.goto("/#/activity")
    await expect(page.get_by_text("Idle, with some work held")).to_be_visible()
    await expect(page.get_by_text("Holds no posting yet.")).to_be_visible()
    held = page.get_by_role("button", name="Evaluation")
    await expect(held).to_contain_text("Held: switched off in Settings")


@pytest.mark.parametrize("address", ["settings/screen", "settings/read", "activity"])
async def test_nothing_about_a_switch_scrolls_sideways_on_a_phone(
    page: Page, api_url: str, address: str
) -> None:
    async with httpx.AsyncClient(base_url=api_url) as client:
        await everything_works(client)
        await switch_off(client, "screening", "extraction", "evaluation")

    await page.set_viewport_size({"width": 360, "height": 740})
    await page.goto(f"/#/{address}")
    await expect(page.get_by_text("Screening is switched off").first).to_be_visible()
    await page.wait_for_load_state("networkidle")
    if address != "activity":
        await expect(section_entry(page, "Screen").locator(".mark")).to_have_count(1)
    assert await page.evaluate("document.documentElement.scrollWidth") <= 360
