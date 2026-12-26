"""The Watchlist page in the browser: the table of companies with its pages, search and filters,
the company open beside it with its postings, and what can be done with each; pasting a URL,
renaming and removing, and adding a company Discovery rejected anyway. What the numbers count is
tested through the API."""

import asyncio
import re
from collections.abc import Awaitable, Callable

import httpx
import pytest
from board_helpers import board_postings, fail, ingested, pulled, report, snapshot, submit
from conftest import set_up_defaults, set_up_provider
from playwright.async_api import Dialog, Locator, Page, Route, expect
from test_discovery import a_search, filed, result
from test_etl_api import report_adapters
from test_evaluations import write_career_profile
from test_pipeline_extraction import posting, screen_out, triage
from test_screening import add_google_key, rules
from test_watchlist import watched
from test_watchlist_view import CHEF, evaluated_as, screened, sql, stored

from job_scout.config import Settings
from job_scout.llm.fake import FakeLlm

pytestmark = pytest.mark.browser

PHONE = {"width": 390, "height": 800}


@pytest.fixture
async def api(api_url: str, client: httpx.AsyncClient) -> httpx.AsyncClient:
    """The API behind the page, with a Career Profile written and Acme watched on Lever."""
    await write_career_profile(client)
    await report_adapters(client, "greenhouse", "ashby", "lever")
    await watched(client, "https://jobs.lever.co/acme")
    return client


async def also_watched(client: httpx.AsyncClient, *boards: str) -> None:
    for board in boards:
        await watched(client, f"https://jobs.lever.co/{board}")


def row(page: Page, company: str) -> Locator:
    return page.get_by_role("table", name="Companies").get_by_role(
        "row", name=re.compile(rf"^{company}\b")
    )


def names(page: Page) -> Locator:
    return page.get_by_role("table", name="Companies").get_by_role("rowheader")


def opened(page: Page, company: str) -> Locator:
    """The company open beside the table."""
    return page.get_by_role("complementary", name=company, exact=True)


def postings(page: Page) -> Locator:
    return page.locator(".company-postings > li")


def tabs(page: Page, name: str) -> Locator:
    return page.get_by_role("group", name="Postings").get_by_role("button", name=name)


def filters(page: Page, name: str) -> Locator:
    return page.get_by_role("group", name="Show").get_by_role("button", name=name)


async def scrolled(page: Page) -> int:
    """How far down the company's own pane is scrolled."""
    found: int = await page.locator(".watchlist-company").evaluate("pane => pane.scrollTop")
    return found


# The table


async def test_the_companies_come_a_page_at_a_time_and_one_stays_open(
    page: Page, api: httpx.AsyncClient
) -> None:
    await also_watched(api, *(f"board-{n:02}" for n in range(29)))
    await page.goto("/#/watchlist")

    # The most screened in first, and by name where that says nothing
    await expect(names(page)).to_have_count(25)
    await expect(names(page).first).to_contain_text("Acme")
    await expect(opened(page, "Acme")).to_be_visible()
    pages = page.get_by_role("navigation", name="Pages")
    await expect(pages).to_contain_text("1 to 25 of 30 companies")
    await expect(pages.get_by_role("button", name="Previous")).to_be_disabled()

    await pages.get_by_role("button", name="Page 2").click()

    await expect(pages).to_contain_text("26 to 30 of 30 companies")
    await expect(names(page)).to_have_count(5)
    await expect(pages.get_by_role("button", name="Next")).to_be_disabled()
    await expect(opened(page, "Board 24")).to_be_visible()  # Acme is not on this page

    await pages.get_by_label("Per page").select_option("50")

    await expect(pages).to_contain_text("1 to 30 of 30 companies")
    await expect(names(page)).to_have_count(30)
    await expect(opened(page, "Board 24")).to_be_visible()  # it is on this one

    await page.get_by_role("columnheader", name="Company").get_by_role("button").click()
    await expect(names(page).first).to_contain_text("Acme")
    await page.get_by_role("columnheader", name="Company").get_by_role("button").click()
    await expect(names(page).first).to_contain_text("Board 28")
    await expect(opened(page, "Board 24")).to_be_visible()


async def test_the_search_covers_every_page_and_the_filter_counts_follow_it(
    page: Page, api: httpx.AsyncClient
) -> None:
    await also_watched(api, *(f"board-{n:02}" for n in range(26)), "zenith")
    await report(api, "failed", "Lever answered 500", ats_board="zenith")
    await page.goto("/#/watchlist")
    await expect(filters(page, "All")).to_have_text("All 28")

    await page.get_by_label("Search companies").fill("NITH")

    await expect(names(page)).to_have_count(1)
    await expect(opened(page, "Zenith")).to_be_visible()
    await expect(filters(page, "All")).to_have_text("All 1")
    await expect(filters(page, "Needs attention")).to_have_text("Needs attention 1")

    await filters(page, "With matches").click()
    await expect(page.get_by_text("No company here matches “NITH”.")).to_be_visible()
    await page.get_by_label("Search companies").fill("nowhere")
    await expect(page.get_by_text("No company matches “nowhere”.")).to_be_visible()

    # The link in the navigation starts it over
    await page.get_by_role("link", name="Watchlist").click()
    await expect(filters(page, "All")).to_have_text("All 28")
    await expect(page.get_by_label("Search companies")).to_have_value("")


async def test_picking_a_company_opens_it_and_moves_nothing_else(
    page: Page, api: httpx.AsyncClient, settings: Settings
) -> None:
    await also_watched(api, "globex", "hooli")
    await stored(api, *(f"Data Engineer {n}" for n in range(60)))
    await stored(api, "Analyst", ats_board="globex")
    sql(settings, "UPDATE job_postings SET screened_in = true, screened_content_hash=content_hash")
    await page.goto("/#/watchlist")
    await expect(opened(page, "Acme")).to_be_visible()
    await expect(row(page, "Acme")).to_have_text(re.compile(r"Acme\s*60600"))
    hooli = row(page, "Hooli")
    before = await hooli.bounding_box()

    await row(page, "Globex").click()

    await expect(opened(page, "Globex")).to_contain_text("Analyst")
    await expect(opened(page, "Acme")).to_have_count(0)
    assert await hooli.bounding_box() == before
    assert await page.evaluate("window.scrollY") == 0

    await page.get_by_role("button", name="Next company").click()
    await expect(opened(page, "Hooli")).to_be_visible()
    await expect(page.get_by_role("button", name="Next company")).to_be_disabled()
    await page.reload()
    await expect(opened(page, "Hooli")).to_be_visible()


async def test_which_company_opens_waits_for_the_page_as_it_is_now(
    page: Page, api: httpx.AsyncClient, settings: Settings
) -> None:
    """A page kept from an earlier visit shows at once, but may lack the open company."""
    await also_watched(api, "globex", "hooli")
    await stored(api, "Data Engineer")
    await stored(api, "Analyst", ats_board="globex")
    sql(
        settings,
        "UPDATE job_postings SET screened_in = (title = 'Data Engineer'),"
        " screened_content_hash = content_hash",
    )
    await page.goto("/#/watchlist")
    await filters(page, "With matches").click()
    await expect(names(page)).to_have_count(1)
    await filters(page, "All").click()
    await row(page, "Globex").click()
    await expect(opened(page, "Globex")).to_be_visible()
    screened(settings, "Analyst")

    async def slowly(route: Route) -> None:
        await asyncio.sleep(0.5)
        await route.continue_()

    await page.route("**/api/watchlist?*filter=with_matches*", slowly)
    await filters(page, "With matches").click()

    await expect(names(page)).to_have_count(2)
    await expect(opened(page, "Globex")).to_be_visible()


async def test_a_company_picked_while_another_is_being_removed_stays_open(
    page: Page, api: httpx.AsyncClient
) -> None:
    await also_watched(api, "globex", "hooli")
    page.on("dialog", lambda dialog: dialog.accept())
    let_go = asyncio.Event()

    async def held(route: Route) -> None:
        if route.request.method == "DELETE":
            await let_go.wait()
        await route.continue_()

    await page.route("**/api/watchlist/*", held)
    await page.goto("/#/watchlist")
    await opened(page, "Acme").get_by_role("button", name="Remove").click()
    await row(page, "Hooli").click()
    await expect(opened(page, "Hooli")).to_be_visible()

    let_go.set()

    await expect(row(page, "Acme")).to_have_count(0)
    await expect(opened(page, "Hooli")).to_be_visible()


# The company


async def test_every_posting_of_the_company_is_on_one_tab_and_says_where_it_stands(
    page: Page, api: httpx.AsyncClient, settings: Settings
) -> None:
    await add_google_key(api)
    await rules(api)
    standing = {
        "Applied": "Apply",
        "Queued": "Evaluation queued",
        "Running": "Evaluating…",
        "Paused": "Evaluation waiting",
        "Due": "Waiting for Evaluation",
        "Triaged": "Triaged before Evaluation",
        "Started": "Application before Evaluation",
        "Broken": "Evaluation failed",
    }
    await stored(api, *standing, "New", "Gone", CHEF)
    for each in (*standing, "Gone"):
        screened(settings, each)
    screened(settings, CHEF, passed=False)
    sql(
        settings,
        "UPDATE job_postings SET screening_scores ="
        ' \'{"title": 0.1, "location": 0.9, "focuses": null,'
        ' "target_title": "Data Engineer", "target_title_probabilities": {}}\' WHERE title = %s',
        CHEF,
    )
    sql(settings, "UPDATE job_postings SET closed_at = '2026-05-04' WHERE title = 'Gone'")
    evaluated_as(settings, "Applied", "done", "apply")
    evaluated_as(settings, "Queued", "queued")
    evaluated_as(settings, "Running", "running")
    evaluated_as(settings, "Paused", "waiting")
    evaluated_as(settings, "Broken", "failed")
    await triage(api, (await posting(api, "Triaged"))["id"], "maybe")
    started = (await posting(api, "Started"))["id"]
    response = await api.post(f"/api/job-postings/{started}/applications")
    assert response.is_success, response.text
    # Applying asks for an Evaluation too: this one has it no longer
    sql(settings, "DELETE FROM evaluations WHERE job_posting_id = %s", started)

    await page.goto("/#/watchlist")

    company = opened(page, "Acme")
    steps = company.get_by_role("list", name="Its postings in numbers").get_by_role("listitem")
    await expect(steps).to_have_text(
        [
            "10 active1 closed, not counted",
            "8 screened in1 screened out1 waiting for Screening",
            "1 evaluated4 waiting for Evaluation2 you acted on first1 failed",
            "1 apply or maybe",
        ]
    )
    await expect(tabs(page, "Screened in")).to_have_attribute("aria-pressed", "true")
    await expect(tabs(page, "Screened in")).to_have_text("Screened in 8")
    await expect(postings(page)).to_have_count(8)
    await expect(postings(page).first).to_contain_text("Applied")  # the best evaluated
    for name, label in standing.items():
        await expect(postings(page).filter(has_text=re.compile(f"^{name}"))).to_contain_text(label)

    await tabs(page, "Screened out").click()
    await expect(postings(page)).to_have_count(1)
    await expect(postings(page)).to_contain_text("Title 0.10, needs 0.50")
    await tabs(page, "Waiting for Screening").click()
    await expect(postings(page)).to_have_count(1)
    await expect(postings(page)).to_contain_text("New")
    await tabs(page, "Closed").click()
    await expect(postings(page)).to_have_count(1)
    await expect(postings(page)).to_contain_text("Closed on 2026-05-04")

    await company.get_by_text("What the numbers mean").click()
    await expect(company).to_contain_text("Met the Screening Rules, or you chose to evaluate")


async def test_postings_load_as_the_list_scrolls_and_the_search_covers_them_all(
    page: Page, api: httpx.AsyncClient, settings: Settings
) -> None:
    await stored(api, *(f"Data Engineer {n:03}" for n in range(118)), "Unique Role", "Unique Chef")
    sql(settings, "UPDATE job_postings SET screened_in = true, screened_content_hash=content_hash")
    screened(settings, "Unique Chef", passed=False)
    await page.goto("/#/watchlist")
    await expect(postings(page)).to_have_count(50)

    await postings(page).last.scroll_into_view_if_needed()
    await expect(postings(page)).to_have_count(100)
    await postings(page).last.scroll_into_view_if_needed()
    await expect(postings(page)).to_have_count(119)

    # Newest first among the not evaluated, so this one is far from the last ones read
    await page.get_by_label("Search this company’s postings").fill("UNIQUE")
    await expect(postings(page)).to_have_count(1)
    await expect(postings(page)).to_contain_text("Unique Role")
    await expect(tabs(page, "Screened in")).to_have_text("Screened in 1")
    await expect(tabs(page, "Screened out")).to_have_text("Screened out 1")

    await tabs(page, "Screened out").click()
    await expect(postings(page)).to_contain_text("Unique Chef")
    await page.get_by_label("Search this company’s postings").fill("nothing such")
    await expect(page.get_by_text("No title here contains “nothing such”.")).to_be_visible()


async def test_evaluate_anyway_moves_the_posting_and_shows_its_outcome_without_a_reload(
    page: Page,
    api: httpx.AsyncClient,
    fake_llm: FakeLlm,
    run_queued_tasks: Callable[[], Awaitable[None]],
) -> None:
    await add_google_key(api)
    await rules(api)
    await also_watched(api, "globex")
    fake_llm.decisions.decide_with(screen_out(CHEF))
    await stored(api, CHEF)
    await run_queued_tasks()
    await page.goto("/#/watchlist")
    # The company leaves this filter with its only posting, and stays open all the same
    await filters(page, "None screened in").click()
    await expect(row(page, "Acme")).to_be_visible()
    await tabs(page, "Screened out").click()

    await postings(page).get_by_role("button", name="Evaluate anyway").click()

    company = opened(page, "Acme")
    await expect(company).to_contain_text(f"“{CHEF}” is under Screened in now.")
    await expect(tabs(page, "Screened out")).to_have_text("Screened out 0")
    await expect(tabs(page, "Screened in")).to_have_text("Screened in 1")
    await expect(row(page, "Acme")).to_have_count(0)
    await expect(filters(page, "With matches")).to_have_text("With matches 1")
    await tabs(page, "Screened in").click()
    await expect(postings(page)).to_contain_text("Evaluation queued")

    await run_queued_tasks()

    await expect(postings(page).locator(".badge")).to_have_text(re.compile("Apply|Maybe|Skip"))
    await expect(company.get_by_role("list", name="Its postings in numbers")).to_contain_text(
        "1 evaluated"
    )


async def shown_ids(page: Page) -> list[int]:
    ids: list[int] = await postings(page).evaluate_all(
        "rows => rows.map((row) => Number(row.dataset.posting))"
    )
    return ids


async def listed_ids(client: httpx.AsyncClient, tab: str) -> list[int]:
    """The company's postings on the tab, as the API has them now."""
    [company] = (await client.get("/api/watchlist")).json()["items"]
    path = f"/api/watchlist/{company['id']}/job-postings"
    response = await client.get(path, params={"tab": tab, "page_size": 100})
    return [each["id"] for each in response.json()["items"]]


async def screened_out(client: httpx.AsyncClient, settings: Settings, count: int) -> None:
    await stored(client, *(f"Data Engineer {n:03}" for n in range(count)))
    sql(settings, "UPDATE job_postings SET screened_in = false, screened_content_hash=content_hash")


async def test_scrolling_on_during_a_refresh_shows_every_posting_once(
    page: Page, api: httpx.AsyncClient, settings: Settings
) -> None:
    """Evaluate anyway moves the later postings up, while the list is still read again."""
    await screened_out(api, settings, 75)
    await page.goto("/#/watchlist")
    await tabs(page, "Screened out").click()
    await expect(postings(page)).to_have_count(50)
    refreshing, let_go = asyncio.Event(), asyncio.Event()

    async def held(route: Route) -> None:
        refreshing.set()
        await let_go.wait()
        await route.continue_()

    await page.route("**/job-postings?*", held)
    await postings(page).nth(3).get_by_role("button", name="Evaluate anyway").click()
    await asyncio.wait_for(refreshing.wait(), timeout=5)
    await postings(page).last.scroll_into_view_if_needed()
    await expect(postings(page).last).to_be_in_viewport()
    await page.wait_for_timeout(300)  # for the page to see that its end is in view
    let_go.set()

    await expect(postings(page)).to_have_count(74)
    assert await shown_ids(page) == await listed_ids(api, "screened_out")


async def test_a_posting_that_moves_up_before_more_load_is_shown_where_it_is_now(
    page: Page, api: httpx.AsyncClient, settings: Settings
) -> None:
    """The last posting is evaluated once the first 50 were read: as many as before, in another
    order."""
    await stored(api, *(f"Data Engineer {n:03}" for n in range(75)))
    sql(settings, "UPDATE job_postings SET screened_in = true, screened_content_hash=content_hash")
    await page.goto("/#/watchlist")
    await expect(postings(page)).to_have_count(50)
    last = (await listed_ids(api, "screened_in"))[-1]
    [title] = [name for name, each in (await board_postings(api)).items() if each["id"] == last]
    evaluated_as(settings, title, "done", "apply")

    await postings(page).last.scroll_into_view_if_needed()

    await expect(postings(page)).to_have_count(75)
    assert await shown_ids(page) == await listed_ids(api, "screened_in")
    assert (await shown_ids(page))[0] == last


async def test_a_posting_that_leaves_for_a_new_tab_is_found_there(
    page: Page, api: httpx.AsyncClient, settings: Settings
) -> None:
    """One closes once the first 50 were read, the first the company has."""
    await screened_out(api, settings, 75)
    await page.goto("/#/watchlist")
    await tabs(page, "Screened out").click()
    await expect(postings(page)).to_have_count(50)
    await expect(tabs(page, "Closed")).to_have_count(0)
    [first, *_] = await shown_ids(page)
    sql(settings, "UPDATE job_postings SET closed_at = now() WHERE id = %s", first)

    await postings(page).last.scroll_into_view_if_needed()

    await expect(postings(page)).to_have_count(74)
    assert await shown_ids(page) == await listed_ids(api, "screened_out")
    await expect(tabs(page, "Screened out")).to_have_text("Screened out 74")
    # The company's own numbers catch up
    steps = opened(page, "Acme").get_by_role("list", name="Its postings in numbers")
    await expect(steps).to_contain_text("74 active")
    await tabs(page, "Closed").click()
    await expect(postings(page)).to_have_count(1)
    assert await shown_ids(page) == [first]

    # The tab goes with its last posting, and the page to where there are some
    sql(settings, "UPDATE job_postings SET closed_at = NULL")
    await page.reload()
    await expect(tabs(page, "Screened in")).to_have_attribute("aria-pressed", "true")
    await expect(tabs(page, "Closed")).to_have_count(0)


async def test_more_postings_load_while_they_keep_moving(
    page: Page, api: httpx.AsyncClient, settings: Settings
) -> None:
    await screened_out(api, settings, 220)
    await page.goto("/#/watchlist")
    await tabs(page, "Screened out").click()
    await expect(postings(page)).to_have_count(50)

    async def keep_moving() -> None:
        while True:
            sql(
                settings,
                "UPDATE job_postings SET screened_in = true WHERE id ="
                " (SELECT max(id) FROM job_postings WHERE NOT screened_in)",
            )
            await asyncio.sleep(0.1)

    moving = asyncio.create_task(keep_moving())
    try:
        for shown in (100, 150):
            await postings(page).last.scroll_into_view_if_needed()
            await expect(postings(page)).to_have_count(shown)
    finally:
        moving.cancel()


async def test_postings_that_did_not_load_can_be_tried_again(
    page: Page, api: httpx.AsyncClient, settings: Settings
) -> None:
    await screened_out(api, settings, 75)
    await page.goto("/#/watchlist")
    await tabs(page, "Screened out").click()
    await expect(postings(page)).to_have_count(50)

    async def refused(route: Route) -> None:
        await route.fulfill(status=500, body="")

    await page.route("**/job-postings?*", refused)
    await postings(page).last.scroll_into_view_if_needed()
    failed = page.get_by_role("alert")
    await expect(failed).to_have_text("Could not load more postings.", timeout=15_000)
    await expect(postings(page)).to_have_count(50)

    await page.unroute("**/job-postings?*")
    await page.get_by_role("button", name="Try again").click()
    await expect(postings(page)).to_have_count(75)
    await expect(failed).to_have_count(0)


async def test_going_back_from_a_posting_returns_to_where_the_list_was(
    page: Page, api: httpx.AsyncClient, settings: Settings
) -> None:
    await also_watched(api, "globex", "hooli")
    titles = [f"Data Engineer {n:03}" for n in range(120)]
    await stored(api, *titles, "Chef", ats_board="globex")
    sql(settings, "UPDATE job_postings SET screened_in = false, screened_content_hash=content_hash")
    await page.goto("/#/watchlist")
    await page.get_by_label("Search companies").fill("o")
    await expect(names(page)).to_have_count(2)
    await row(page, "Globex").click()
    await tabs(page, "Screened out").click()
    await page.get_by_label("Search this company’s postings").fill("engineer")
    await expect(tabs(page, "Screened out")).to_have_text("Screened out 120")
    await postings(page).last.scroll_into_view_if_needed()
    await expect(postings(page)).to_have_count(100)
    link = postings(page).nth(80).get_by_role("link")
    await link.scroll_into_view_if_needed()
    chosen = await link.inner_text()
    before = await scrolled(page)
    assert before > 1000

    await link.click()
    await expect(page.get_by_role("heading", name=chosen)).to_be_visible()
    # Even with nothing of the list kept
    await page.reload()
    await expect(page.get_by_role("heading", name=chosen)).to_be_visible()
    await page.go_back()

    await expect(opened(page, "Globex")).to_be_visible()
    await expect(page.get_by_label("Search companies")).to_have_value("o")
    await expect(names(page)).to_have_count(2)
    await expect(tabs(page, "Screened out")).to_have_attribute("aria-pressed", "true")
    await expect(page.get_by_label("Search this company’s postings")).to_have_value("engineer")
    await expect(page.get_by_role("link", name=chosen)).to_be_in_viewport()
    assert await scrolled(page) == before


async def test_going_back_finds_the_posting_where_it_was_under_the_open_explainer(
    page: Page, api: httpx.AsyncClient, settings: Settings
) -> None:
    await stored(api, *(f"Data Engineer {n:03}" for n in range(120)))
    sql(settings, "UPDATE job_postings SET screened_in = true, screened_content_hash=content_hash")
    await page.goto("/#/watchlist")
    await page.get_by_text("What the numbers mean").click()
    # What stands above the postings is of another height on the way back
    await page.locator(".company-steps").evaluate("steps => { steps.style.marginTop = '90px' }")
    await expect(postings(page)).to_have_count(50)
    await postings(page).last.scroll_into_view_if_needed()
    await expect(postings(page)).to_have_count(100)
    link = postings(page).nth(80).get_by_role("link")
    await link.scroll_into_view_if_needed()
    chosen = await link.inner_text()
    before = await link.evaluate("link => link.getBoundingClientRect().top")

    await link.click()
    await expect(page.get_by_role("heading", name=chosen)).to_be_visible()
    await page.go_back()

    back = page.get_by_role("link", name=chosen)
    await expect(back).to_be_in_viewport()
    after = await back.evaluate("link => link.getBoundingClientRect().top")
    assert after == pytest.approx(before, abs=2)
    await expect(page.locator("details[open]")).to_have_count(1)


async def test_going_back_finds_the_posting_after_its_tab_was_clicked_again(
    page: Page, api: httpx.AsyncClient, settings: Settings
) -> None:
    await screened_out(api, settings, 160)
    await page.goto("/#/watchlist")
    await tabs(page, "Screened out").click()
    for shown in (50, 100, 150):
        await expect(postings(page)).to_have_count(shown)
        await postings(page).last.scroll_into_view_if_needed()
    await expect(postings(page)).to_have_count(160)
    await tabs(page, "Screened out").click()  # goes to its top
    await expect(postings(page).first).to_be_in_viewport()
    link = postings(page).nth(124).get_by_role("link")
    await link.scroll_into_view_if_needed()
    chosen = await link.inner_text()
    before = await scrolled(page)

    await link.click()
    await expect(page.get_by_role("heading", name=chosen)).to_be_visible()
    await page.reload()
    await expect(page.get_by_role("heading", name=chosen)).to_be_visible()
    await page.go_back()

    await expect(page.get_by_role("link", name=chosen)).to_be_in_viewport()
    assert await scrolled(page) == pytest.approx(before, abs=2)


async def test_on_a_phone_a_picked_company_takes_the_place_of_the_list(
    page: Page, api: httpx.AsyncClient
) -> None:
    await page.set_viewport_size({"width": PHONE["width"], "height": PHONE["height"]})
    await also_watched(api, *(f"board-{n:02}" for n in range(24)))
    await stored(api, "Data Engineer", ats_board="board-20")
    await page.goto("/#/watchlist")
    table = page.get_by_role("table", name="Companies")
    await expect(table).to_be_visible()
    await expect(page.get_by_role("complementary")).to_have_count(0)
    wide = "document.documentElement.scrollWidth > document.documentElement.clientWidth"
    assert not await page.evaluate(wide)

    await row(page, "Board 20").scroll_into_view_if_needed()
    listed_at = await page.evaluate("window.scrollY")
    assert listed_at > 0
    await row(page, "Board 20").click()

    await expect(opened(page, "Board 20")).to_be_visible()
    await expect(table).to_be_hidden()
    await expect(opened(page, "Board 20").get_by_role("heading")).to_be_in_viewport()
    assert not await page.evaluate(wide)

    await page.get_by_role("button", name="All companies").click()
    await expect(table).to_be_visible()
    await expect(page.get_by_role("complementary")).to_have_count(0)
    assert await page.evaluate("window.scrollY") == listed_at


# Watching, renaming, removing


async def test_a_company_is_watched_renamed_and_removed_from_the_watchlist_page(
    page: Page, api_url: str
) -> None:
    async with httpx.AsyncClient(base_url=api_url) as client:
        await set_up_provider(client)
        await set_up_defaults(client)
        await report_adapters(client, "greenhouse", "ashby", "lever")

    async def accept(dialog: Dialog) -> None:
        await dialog.accept()

    page.on("dialog", accept)
    await page.goto("/")
    scouting = page.get_by_role("navigation", name="Main").locator(".nav-group").first
    await expect(scouting).to_contain_text("Scouting")
    await scouting.get_by_role("link", name="Watchlist").click()
    await expect(page.get_by_role("heading", name="Watchlist")).to_be_visible()
    await expect(page.get_by_text("No companies watched yet.")).to_be_visible()

    await page.get_by_role("button", name="Watch a company").click()
    url = page.get_by_label("Board or posting URL")
    await url.fill("https://jobs.eu.lever.co/acme")
    await page.get_by_role("button", name="Watch", exact=True).click()
    await expect(page.get_by_role("alert")).to_have_text(
        "EU Greenhouse / EU Lever boards are not supported yet."
    )

    await url.fill("https://jobs.ashbyhq.com/acme-ai/5f8b9c2e-aaaa-bbbb-cccc-ddddeeeeffff")
    await page.get_by_role("button", name="Watch", exact=True).click()
    await expect(page.get_by_text("Acme Ai added.")).to_be_visible()
    await expect(row(page, "Acme Ai")).to_contain_text("Not pulled yet")
    company = opened(page, "Acme Ai")
    await expect(company).to_contain_text("Ashby")

    await company.get_by_role("button", name="Rename").click()
    await company.get_by_label("Company name").fill("Acme AI")
    await company.get_by_role("button", name="Save").click()
    await expect(row(page, "Acme AI")).to_be_visible()

    await opened(page, "Acme AI").get_by_role("button", name="Remove").click()
    await expect(page.get_by_text("No companies watched yet.")).to_be_visible()


async def test_an_added_company_can_be_shown_and_the_next_one_opens_once_one_is_removed(
    page: Page, api: httpx.AsyncClient
) -> None:
    await also_watched(api, *(f"board-{n:02}" for n in range(28)))
    page.on("dialog", lambda dialog: dialog.accept())
    await page.goto("/#/watchlist")
    await expect(opened(page, "Acme")).to_be_visible()

    await row(page, "Board 03").click()
    await opened(page, "Board 03").get_by_role("button", name="Remove").click()
    await expect(opened(page, "Board 04")).to_be_visible()
    await expect(row(page, "Board 03")).to_have_count(0)

    await page.get_by_role("button", name="Watch a company").click()
    await page.get_by_label("Board or posting URL").fill("https://jobs.lever.co/zenith")
    await page.get_by_role("button", name="Watch", exact=True).click()
    await expect(page.get_by_text("Zenith added.")).to_be_visible()
    await expect(row(page, "Zenith")).to_have_count(0)  # it is on another page
    await expect(opened(page, "Board 04")).to_be_visible()
    await page.get_by_role("button", name="Show it").click()
    await expect(row(page, "Zenith")).to_be_visible()
    await expect(opened(page, "Zenith")).to_be_visible()


async def test_the_watchlist_page_shows_how_each_boards_last_pull_went(
    page: Page, api: httpx.AsyncClient
) -> None:
    await also_watched(api, "globex", "hooli")
    await ingested(api, pulled("p1"), ats_board="acme")
    await report(api, "failed", "Lever answered 500", ats_board="globex")
    await report(api, "rate_limited", "Too Many Requests", ats_board="hooli")

    await page.goto("/#/watchlist")

    acme = opened(page, "Acme")
    await expect(acme).to_contain_text("last pull just now")
    await expect(acme).not_to_contain_text("Unverified")
    await expect(row(page, "Globex")).to_contain_text("Last pull failed")
    await row(page, "Globex").click()
    globex = opened(page, "Globex")
    await expect(globex).to_contain_text("Unverified")
    await expect(globex).to_contain_text("Last pull failed")
    await expect(globex).to_contain_text("Lever answered 500")
    await row(page, "Hooli").click()
    hooli = opened(page, "Hooli")
    await expect(hooli).to_contain_text("Last pull rate limited")
    await expect(hooli).to_contain_text("Too Many Requests")


async def test_a_broken_company_is_pulled_again_once_its_url_is_pasted_again(
    page: Page, api: httpx.AsyncClient
) -> None:
    await stored(api, "Data Engineer")
    await fail(api, 7)
    await page.goto("/#/watchlist")
    await filters(page, "Needs attention").click()
    acme = opened(page, "Acme")
    await expect(row(page, "Acme")).to_contain_text("Broken")
    await expect(acme).to_contain_text("Its pull failed 7 times in a row")
    await expect(acme).to_contain_text("Paste its URL again to give it another try.")

    await page.get_by_role("button", name="Watch a company").click()
    await page.get_by_label("Board or posting URL").fill("https://jobs.lever.co/acme")
    await page.get_by_role("button", name="Watch", exact=True).click()

    await expect(page.get_by_text("Acme added.")).to_be_visible()
    await expect(acme).not_to_contain_text("Broken")


async def test_a_company_discovery_rejected_says_why_and_can_be_added_anyway(
    page: Page, api_url: str
) -> None:
    async with httpx.AsyncClient(base_url=api_url) as client:
        await set_up_provider(client)
        await set_up_defaults(client)
        await report_adapters(client, "lever")
        await watched(client, "https://jobs.lever.co/acme")
        boards = ("globex-demo", "hooli", "initech-demo")
        found = [result(f"https://jobs.lever.co/{board}") for board in boards]
        await filed(client, await a_search(client), *found)
        for board in boards:  # with no Google key, only the rules can reject
            response = await submit(client, snapshot(pulled("p1"), ats_board=board))
            assert response.status_code == 200, response.text

    await page.goto("/#/watchlist")

    await expect(names(page)).to_have_count(4)
    await expect(row(page, "Hooli")).to_contain_text("Board not checked yet")
    await row(page, "Hooli").click()
    await expect(opened(page, "Hooli")).to_contain_text("Checking the board needs a Google key")
    await filters(page, "Rejected by discovery").click()
    await expect(names(page)).to_have_count(2)
    await expect(row(page, "Globex Demo")).to_contain_text("Rejected by discovery")
    globex = opened(page, "Globex Demo")
    await expect(globex).to_contain_text('Test board: the board\'s name contains "demo".')

    await globex.get_by_role("button", name="Add anyway").click()

    await expect(row(page, "Globex Demo")).to_have_count(0)
    await expect(opened(page, "Initech Demo")).to_be_visible()  # the next one to look at
    await expect(filters(page, "Rejected by discovery")).to_have_text("Rejected by discovery 1")
    await filters(page, "All").click()
    await expect(row(page, "Globex Demo")).to_be_visible()
    await expect(row(page, "Globex Demo")).not_to_contain_text("Rejected by discovery")
