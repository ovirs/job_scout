"""The Activity page: what it says at a glance, narrowing it to a stage, the list of ended runs,
and trying a refused account again. The API tests cover what the numbers count."""

from collections.abc import Awaitable, Callable

import httpx
import pytest
from board_helpers import report
from playwright.async_api import Page, expect
from test_activity import a_worker, extracted, put_off, the_looks_run
from test_discovery import a_search
from test_run_order import NEWEST, OLD, api, board, evaluate, queue_automatic  # noqa: F401
from test_searches import report_failure
from test_waits import NO_CREDIT, refused
from test_watchlist_view import evaluated_as, sql

from job_scout.config import Settings
from job_scout.llm.fake import NO_DEAL_BREAKERS_JUDGED, FakeLlm
from job_scout.runtime import Runtime

pytestmark = pytest.mark.browser

RunTasks = Callable[[], Awaitable[None]]


async def test_it_says_how_the_work_stands_and_narrows_to_the_stage_picked(
    page: Page,
    api: httpx.AsyncClient,  # noqa: F811  # the fixture imported
    settings: Settings,
    runtime: Runtime,
    run_queued_tasks: RunTasks,
) -> None:
    ids = await board(api, next=NEWEST, retried=OLD, unread=OLD, ended=OLD)
    extracted(settings, "next", "retried", "ended")
    evaluated_as(settings, "ended", "failed")
    sql(settings, "UPDATE evaluations SET finished_at = now()")
    await the_looks_run(runtime, run_queued_tasks)
    await queue_automatic(runtime, ids["next"], ids["retried"])
    put_off(settings, ids["retried"], minutes=15)
    a_worker(settings)

    await page.goto("/")
    await page.get_by_role("navigation").get_by_role("link", name="Activity").click()
    await expect(page.get_by_text("Working", exact=True)).to_be_visible()
    await expect(page.get_by_text("0 of 1 slots busy")).to_be_visible()
    evaluation = page.get_by_role("button", name="Evaluation")
    await expect(evaluation).to_contain_text("2 to do")
    await expect(evaluation).to_contain_text("1 failed")
    await expect(page.get_by_role("list", name="Up next")).to_contain_text("next Acme")
    later = page.get_by_role("list", name="Between two tries or put off")
    await expect(later).to_contain_text("in 15 min")
    ended = page.get_by_role("list", name="Recently ended")
    await expect(ended).to_contain_text("Failed. Overloaded")
    await expect(ended.get_by_role("link", name="ended")).to_have_attribute(
        "href", f"#/job-postings/{ids['ended']}"
    )

    await page.get_by_role("button", name="Extraction").click()
    await expect(page.get_by_text("Nothing is in line.")).to_be_visible()
    await expect(page.get_by_text("No run matches.")).to_be_visible()
    await expect(page.get_by_text("Ongoing 0 due, 0 queued")).to_be_visible()
    await page.get_by_role("button", name="Show all work").click()
    await expect(ended).to_be_visible()

    # What the ETL reported, in place of the runs; and back by the same card
    pulls = page.get_by_role("button", name="Board pulls")
    await pulls.click()
    await expect(page.get_by_role("link", name="Open Watchlist")).to_be_visible()
    await expect(ended).to_be_hidden()
    await pulls.click()
    await expect(ended).to_be_visible()


async def test_it_works_before_the_worker_and_the_etl_ever_ran(
    page: Page,
    client: httpx.AsyncClient,  # set up, as every page but the setup screen needs, and no more
) -> None:
    await page.goto("/#/activity")

    await expect(page.get_by_text("The worker is not running")).to_be_visible()
    await expect(page.get_by_text("Worker not started")).to_be_visible()
    await expect(page.get_by_text("Screening look never ran")).to_be_visible()
    for text in ("Nothing is running.", "Nothing is in line.", "No run matches."):
        await expect(page.get_by_text(text)).to_be_visible()
    for name, never in (("Discovery", "Has not run yet"), ("Board pulls", "None yet")):
        card = page.get_by_role("button", name=name)
        await expect(card).to_contain_text(never)
        await card.click()
        await expect(page.get_by_text("It last checked in never.")).to_be_visible()


async def test_the_ended_runs_are_filtered_and_grow_by_twenty(
    page: Page,
    api: httpx.AsyncClient,  # noqa: F811  # the fixture imported
    settings: Settings,
) -> None:
    names = [f"p{n:02}" for n in range(45)]
    await board(api, **dict.fromkeys([*names, "mine"], OLD))
    for name in names:
        evaluated_as(settings, name, "done", "maybe")
    evaluated_as(settings, "mine", "failed", automatic=False)
    sql(settings, "UPDATE evaluations SET finished_at = now() - id * interval '1 minute'")

    await page.goto("/#/activity")
    ended = page.get_by_role("list", name="Recently ended").get_by_role("listitem")
    more = page.get_by_role("button", name="Show more")
    await expect(ended).to_have_count(20)
    await more.click()
    await expect(ended).to_have_count(40)
    await more.click()
    await expect(ended).to_have_count(46)
    await expect(more).to_be_hidden()

    # The filters search every ended run, from the first ones again
    await page.get_by_label("Started by").select_option("Started by you")
    await expect(ended).to_have_count(1)
    await expect(ended).to_contain_text("mine")
    await expect(ended).to_contain_text("You")
    await page.get_by_label("Result").select_option("Done")
    await expect(page.get_by_text("No run matches.")).to_be_visible()
    await page.get_by_label("Started by").select_option("Started by anyone")
    await expect(ended).to_have_count(20)


async def test_a_refused_account_is_tried_again_from_here_and_every_other_page_has_the_banner(
    page: Page,
    api: httpx.AsyncClient,  # noqa: F811  # the fixture imported
    settings: Settings,
    runtime: Runtime,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
) -> None:
    await refused(api, runtime, fake_llm, run_queued_tasks)
    await the_looks_run(runtime, run_queued_tasks)
    a_worker(settings)

    await page.goto("/#/costs")
    banner = page.get_by_role("status", name="Automatic work on Anthropic waits")
    await expect(banner).to_be_visible()

    await page.goto("/#/activity")
    await expect(page.get_by_text("Idle, with some work held")).to_be_visible()
    await expect(banner).to_be_hidden()
    held = page.get_by_text("Holds 3 postings.")
    await expect(held).to_contain_text(NO_CREDIT.reason)
    await expect(page.get_by_role("button", name="Evaluation")).to_contain_text(
        "Held: Anthropic refuses calls because of your account"
    )

    fake_llm.evaluation.respond_with(NO_DEAL_BREAKERS_JUDGED)
    async with page.expect_response("**/try-again"):
        await page.get_by_role("button", name="Try again").click()
    await run_queued_tasks()
    a_worker(settings)
    await expect(held).to_be_hidden(timeout=15_000)  # it refreshes every 10 seconds


@pytest.mark.parametrize("scheme", ["light", "dark"])
async def test_nothing_scrolls_sideways_on_a_phone(
    page: Page,
    api: httpx.AsyncClient,  # noqa: F811  # the fixture imported
    settings: Settings,
    runtime: Runtime,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
    scheme: str,
) -> None:
    # Whatever comes from outside may have no space to break a line at
    unbroken = "0123456789abcdef" * 10
    ids = await refused(api, runtime, fake_llm, run_queued_tasks, ended=OLD, queued=OLD)
    evaluated_as(settings, "ended", "failed")
    sql(
        settings,
        "UPDATE evaluations SET finished_at = now(), failure_reason = %s,"
        " requested_model = 'a-model-with-a-long-name-20261101', requested_effort = 'medium'"
        " WHERE status = 'failed'",
        unbroken,
    )
    await evaluate(api, ids["queued"])
    assert (await report_failure(api, await a_search(api), unbroken)).is_success
    assert (await report(api, error=unbroken)).is_success
    sql(settings, "UPDATE waits SET detail = %s", unbroken)
    sql(settings, "UPDATE job_postings SET title = %s, company = %s", unbroken, unbroken)
    sql(settings, "UPDATE watchlist_entries SET company_name = %s", unbroken)

    await page.emulate_media(color_scheme="dark" if scheme == "dark" else "light")
    await page.set_viewport_size({"width": 360, "height": 740})
    await page.goto("/#/activity")
    await expect(page.get_by_role("list", name="Recently ended")).to_be_visible()
    assert await page.evaluate("document.documentElement.scrollWidth") <= 360
    for name, shows_it in (("Evaluation", 3), ("Board pulls", 2), ("Discovery", 1)):
        await page.get_by_role("button", name=name).click()
        await expect(page.get_by_role("heading", name=name)).to_be_visible()
        assert await page.get_by_text(unbroken).count() >= shows_it
        assert await page.evaluate("document.documentElement.scrollWidth") <= 360
