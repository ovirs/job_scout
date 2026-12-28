"""A Job Posting's own page: its description to read, with what the user decides it by beside
it, on a desktop and on a phone. What it reads is tested through the API."""

import asyncio
import contextlib
import re
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import pytest
from board_helpers import ingested, pulled
from clipping_helpers import PASTED_TEXT, save_manual_entry, submit_and_extract
from conftest import DEFAULT_CHOICE
from playwright.async_api import Error, Locator, Page, Route, ViewportSize, expect
from test_browser_logos import ICON, loaded, logo
from test_costs import called
from test_evaluations import a_result, a_verdict, add_deal_breaker
from test_logos import kept
from test_model_prices import PRICED
from test_pipeline_extraction import posting, triage
from test_screening import BACKEND, DATA, PLATFORM, noul, rules
from test_screening_rules import title
from test_screening_thresholds import (
    D1,
    D2,
    NEAR,
    api,  # noqa: F401  # a fixture
    confirm,
    fake_decisions,  # noqa: F401  # a fixture
    save,
    screened,
    switch,
)
from test_watchlist import watchlist

from job_scout.config import Settings
from job_scout.llm import Failure
from job_scout.llm.fake import NO_FACTS, FakeDecisions, FakeLlm, FakeModelLister

pytestmark = pytest.mark.browser

RunTasks = Callable[[], Awaitable[None]]

DESKTOP = ViewportSize(width=1440, height=900)
PHONE = ViewportSize(width=390, height=844)

FILLER = "We care about the craft, and about the people who do the work. " * 8
ONCE_A_WEEK = "on call one week in four"
PIPELINES = "You will design batch and streaming pipelines"
OVERLAPPING = "streaming pipelines in Python"
DESCRIPTION = "\n\n".join(
    [
        "🚀 About the job 🚀",
        *[FILLER] * 6,
        f"{PIPELINES} in Python, and be {ONCE_A_WEEK}.",
        *[FILLER] * 6,
        "https://jobs.example.com/" + "a-very-long-address/" * 20,
        "You must be able to work from Berlin three days a week.",
    ]
)
SALARIES = [
    {
        "minimum": 90000,
        "maximum": 110000,
        "currency": "EUR",
        "period": "year",
        "applies_to": "Berlin",
    },
    {
        "minimum": 120000,
        "maximum": 150000,
        "currency": "USD",
        "period": "year",
        "applies_to": "New York",
    },
]


@pytest.fixture
async def judged(
    api: httpx.AsyncClient,  # noqa: F811  # the fixture imported
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
) -> int:
    """A posting with a long description and two salaries, which the LLM recommends although it
    violates a Deal Breaker; its id."""
    office, contract, country = [
        await add_deal_breaker(api, text)
        for text in (
            "More than two days a week in an office.",
            "Contract work, not a permanent job.",
            "Outside the countries I can work in.",
        )
    ]
    fake_llm.pipeline_extraction.respond_with(
        NO_FACTS.model_validate({**NO_FACTS.model_dump(), "salary_ranges": SALARIES})
    )
    fake_llm.evaluation.respond_with(
        a_result(
            deal_breaker_verdicts=[
                a_verdict(
                    office,
                    "violated",
                    evidence=["work from Berlin three days a week"],
                    explanation="Three days in the Berlin office.",
                ),
                a_verdict(contract),
                a_verdict(
                    country, "clear", evidence=["Berlin, Germany"], explanation="It is in Germany."
                ),
            ],
            red_flags=[{"point": "On call often.", "evidence": [ONCE_A_WEEK]}],
            green_flags=[{"point": "Core of the work.", "evidence": [PIPELINES, OVERLAPPING]}],
        )
    )
    await ingested(api, pulled("p1", location_text="Berlin, Germany", description=DESCRIPTION))
    await run_queued_tasks()
    found: int = (await posting(api, "p1"))["id"]
    return found


def fold(page: Page, name: str) -> Locator:
    """A folded section of the page, by its title."""
    heading = page.get_by_role("heading", name=name, level=3, exact=True)
    return page.locator("details.fold").filter(has=heading)


# Every folded section, in its order
SECTIONS = ("Notes", "Facts", "Flags & Deal Breakers", "Cost", "Screening", "Evaluation history")


async def unfold(page: Page, name: str) -> Locator:
    section = fold(page, name)
    await section.locator("summary").first.click()
    return section


def text_of(page: Page) -> Locator:
    return page.get_by_role("region", name="Description")


async def in_view(page: Page, element: Locator) -> bool:
    """Whether the element is inside both the window and the box it scrolls in, if any."""
    seen: bool = await element.evaluate(
        """element => {
          const { top, bottom } = element.getBoundingClientRect()
          const box = element.closest('.reader-text, .passage-field').getBoundingClientRect()
          return top >= Math.max(0, box.top) && bottom <= Math.min(innerHeight, box.bottom)
        }"""
    )
    return seen


async def pass_time(page: Page, seconds: int) -> None:
    """Move the page's clock on, leaving each request it makes the time to be answered."""
    for _ in range(seconds):
        await page.clock.run_for(1000)
        await asyncio.sleep(0.1)


async def fits_across(page: Page) -> None:
    """Nothing makes the page scroll sideways."""
    widths = await page.evaluate(
        "[document.documentElement.scrollWidth, document.documentElement.clientWidth]"
    )
    assert widths[0] <= widths[1]


# Its quotes


async def test_a_quote_is_shown_in_the_description_beside_the_finding_and_cleared(
    page: Page, judged: int
) -> None:
    await page.set_viewport_size(DESKTOP)
    await page.goto(f"/#/job-postings/{judged}")

    flags = await unfold(page, "Flags & Deal Breakers")
    await flags.get_by_text("Core of the work.").click()
    first = flags.get_by_role("button", name=PIPELINES)
    await first.click()

    active = text_of(page).locator("mark.active")
    # In two parts, since the quotes overlap; an emoji before them moves neither
    assert "".join(await active.all_text_contents()) == PIPELINES
    await expect(first).to_have_attribute("aria-pressed", "true")
    await expect(first).to_be_in_viewport()
    assert await in_view(page, active.first)
    await expect(page.get_by_role("status").filter(has_text="Green flag")).to_have_text(
        "Green flag: Core of the work."
    )

    second = flags.get_by_role("button", name=OVERLAPPING)
    await second.click()
    assert "".join(await active.all_text_contents()) == OVERLAPPING
    await expect(first).to_have_attribute("aria-pressed", "false")

    await page.get_by_role("button", name="Clear selection").click()
    await expect(active).to_have_count(0)
    await expect(second).to_be_focused()
    await expect(page.get_by_role("dialog")).to_have_count(0)


async def test_a_quote_from_another_field_opens_over_the_page_and_gives_the_focus_back(
    page: Page, judged: int
) -> None:
    await page.set_viewport_size(DESKTOP)
    await page.goto(f"/#/job-postings/{judged}")
    flags = await unfold(page, "Flags & Deal Breakers")
    await flags.get_by_text("Clear Deal Breakers (1)").click()
    await flags.get_by_text("Quotes (1)").last.click()
    quote = flags.get_by_role("button", name="Berlin, Germany")

    for close in ("Escape", "button"):
        await quote.focus()
        await page.keyboard.press("Enter")
        passage = page.get_by_role("dialog", name="The quote in the posting")
        await expect(passage).to_contain_text("Clear: Outside the countries I can work in.")
        await expect(passage.get_by_role("heading", name="Location")).to_be_visible()
        await expect(passage.locator("mark.active")).to_have_text("Berlin, Germany")
        if close == "Escape":
            await page.keyboard.press("Escape")
        else:
            await passage.get_by_role("button", name="Close").click()
        await expect(page.locator(".passage")).to_have_count(0)
        await expect(quote).to_be_focused()


@pytest.mark.parametrize("theme", ["light", "dark"])
async def test_on_a_phone_the_page_is_one_column_and_a_quote_opens_over_it(
    page: Page, judged: int, theme: Any
) -> None:
    await page.emulate_media(color_scheme=theme)
    await page.set_viewport_size(PHONE)
    await page.goto(f"/#/job-postings/{judged}")

    # The identity, the actions, the Evaluation, the folded sections, the description
    in_order = [
        page.get_by_role("heading", name="Data Engineer"),
        page.get_by_role("group", name="Triage"),
        page.get_by_role("region", name="Evaluation"),
        *[fold(page, name) for name in SECTIONS],
        text_of(page),
    ]
    await expect(in_order[-2]).to_be_visible()
    tops = [box["y"] for each in in_order if (box := await each.bounding_box())]
    assert len(tops) == len(in_order) and tops == sorted(tops)

    await page.evaluate("document.querySelectorAll('details').forEach(each => each.open = true)")
    await fits_across(page)

    quote = page.get_by_role("button", name="work from Berlin three days a week")
    await quote.click()
    passage = page.get_by_role("dialog", name="The quote in the posting")
    await expect(passage.locator("blockquote")).to_have_text("work from Berlin three days a week")
    assert await in_view(page, passage.locator("mark.active"))
    await fits_across(page)
    await page.keyboard.press("Escape")
    await expect(quote).to_be_focused()


async def test_on_a_desktop_the_sections_are_in_the_same_order(page: Page, judged: int) -> None:
    await page.set_viewport_size(DESKTOP)
    await page.goto(f"/#/job-postings/{judged}")

    await expect(fold(page, "Evaluation history")).to_be_visible()
    await expect(page.locator("details.fold h3")).to_have_text(list(SECTIONS))


async def test_quotes_are_not_highlighted_in_a_text_changed_since(
    page: Page,
    api: httpx.AsyncClient,  # noqa: F811
    judged: int,
    run_queued_tasks: RunTasks,
) -> None:
    await triage(api, judged, "interested")
    await ingested(
        api,
        pulled("p1", location_text="Berlin, Germany", description=f"New here. {DESCRIPTION}"),
    )
    await run_queued_tasks()

    await page.goto(f"/#/job-postings/{judged}")

    evaluation = page.get_by_role("region", name="Evaluation")
    await expect(evaluation).to_contain_text(
        "Edited since you triaged it: this Evaluation is of the earlier text."
    )
    await expect(evaluation).to_contain_text("work from Berlin three days a week")
    await expect(page.locator("mark")).to_have_count(0)
    await expect(page.locator("button.quote")).to_have_count(0)
    history = await unfold(page, "Evaluation history")
    await expect(history.locator("li")).to_contain_text("Outdated")


async def test_a_quote_of_a_company_renamed_since_is_not_highlighted(
    page: Page,
    api: httpx.AsyncClient,  # noqa: F811
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
) -> None:
    flag = {"point": "A company I know.", "evidence": ["Company: Acme"]}
    fake_llm.evaluation.respond_with(a_result(green_flags=[flag]))
    await ingested(api, pulled("p1"))
    await run_queued_tasks()
    company = page.locator(".posting-company")
    await page.goto(f"/#/job-postings/{(await posting(api, 'p1'))['id']}")
    await expect(company.locator("mark")).to_have_text("Acme")

    [entry] = await watchlist(api)
    renamed = await api.patch(f"/api/watchlist/{entry['id']}", json={"company_name": "Globex"})
    assert renamed.is_success, renamed.text
    await page.reload()

    await expect(company).to_contain_text("Globex")
    flags = await unfold(page, "Flags & Deal Breakers")
    await flags.get_by_text("A company I know.").click()
    await expect(flags.locator("q")).to_have_text("Company: Acme")
    await expect(page.locator("mark")).to_have_count(0)


# Its facts and its Evaluation


async def test_a_disqualified_recommendation_and_every_salary_are_told(
    page: Page, judged: int
) -> None:
    await page.goto(f"/#/job-postings/{judged}")

    evaluation = page.get_by_role("region", name="Evaluation")
    await expect(evaluation).to_contain_text(
        "Disqualified but recommended. The LLM recommended apply, but a Deal Breaker is "
        "violated, so it is stored as skip."
    )
    await expect(evaluation).to_contain_text("More than two days a week in an office.")
    await expect(evaluation).to_contain_text("Three days in the Berlin office.")
    await expect(page.get_by_text("+ 1 more under Facts")).to_be_visible()
    facts = await unfold(page, "Facts")
    for amount in ("110,000", "150,000"):
        await expect(facts).to_contain_text(amount)
    flags = await unfold(page, "Flags & Deal Breakers")
    await expect(flags).to_contain_text("Contract work, not a permanent job.")
    await expect(flags).to_contain_text("The violated Deal Breaker is above")
    await expect(flags.get_by_text("It is in Germany.")).to_be_hidden()


async def test_a_failed_rerun_stands_apart_from_the_result_before_it_and_is_tried_again(
    page: Page,
    api: httpx.AsyncClient,  # noqa: F811
    judged: int,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
) -> None:
    await page.goto(f"/#/job-postings/{judged}")
    evaluation = page.get_by_role("region", name="Evaluation")
    fake_llm.evaluation.respond_with(Failure("rejected", "The Provider said no"))

    again = evaluation.get_by_role("button", name="Run the Evaluation again")
    await expect(again).to_be_hidden()
    await evaluation.get_by_text("Run it again, or on another model").click()
    async with page.expect_response("**/evaluations") as response:
        await again.click()
    assert (await response.value).request.method == "POST"
    await expect(evaluation).to_contain_text("Evaluation queued…")
    await expect(evaluation.get_by_role("button", name=re.compile("again|Evaluate"))).to_have_count(
        0
    )
    await run_queued_tasks()

    await expect(evaluation).to_contain_text("The latest run failed.")
    await expect(evaluation).to_contain_text("The Provider said no")
    await expect(evaluation).to_contain_text("Below is the last completed Evaluation, from")
    await expect(evaluation).to_contain_text("Three days in the Berlin office.")
    history = await unfold(page, "Evaluation history")
    await expect(history.locator("li")).to_have_count(2)
    await expect(history.locator("li").first).to_contain_text("Not evaluated")

    fake_llm.evaluation.respond_with(a_result(summary="A second opinion."))
    # Refused by the checks, since it judges none of the Deal Breakers
    await evaluation.get_by_role("button", name="Try again").click()
    await expect(evaluation).to_contain_text("Evaluation queued…")
    await run_queued_tasks()
    await expect(history.locator("li")).to_have_count(3)


@pytest.mark.parametrize("run", ["evaluation", "clipping"])
async def test_a_retry_says_that_the_model_that_failed_can_no_longer_be_used(
    page: Page,
    client: httpx.AsyncClient,
    fake_llm: FakeLlm,
    fake_lister: FakeModelLister,
    run_queued_tasks: RunTasks,
    run: str,
) -> None:
    fake_lister.listings["openai"] = [PRICED]
    await client.put("/api/settings/providers/openai/key", json={"api_key": "sk-openai"})
    unknown = Failure("rejected", "Unknown model")
    if run == "evaluation":
        fake_llm.evaluation.respond_with(unknown)
        entry = await save_manual_entry(client, run_queued_tasks)
        await run_queued_tasks()
        address = f"/#/job-postings/{entry['id']}"
    else:
        fake_llm.manual_entry_extraction.respond_with(unknown)
        address = f"/#/clippings/{(await submit_and_extract(client, run_queued_tasks))['id']}"
    await client.put(f"/api/settings/hidden-models/anthropic/{DEFAULT_CHOICE.model}")

    await page.goto(address)

    await expect(page.get_by_role("button", name="Try again")).to_be_visible()
    await expect(
        page.get_by_text("can no longer be used: check the model picked instead.")
    ).to_be_visible()


async def test_a_stuck_run_is_replaced(
    page: Page,
    api: httpx.AsyncClient,  # noqa: F811
    judged: int,
    make_stuck: Callable[[str, int], None],
) -> None:
    rerun = await api.post(f"/api/job-postings/{judged}/evaluations", json={})
    assert rerun.is_success, rerun.text
    make_stuck("evaluations", rerun.json()["id"])

    await page.goto(f"/#/job-postings/{judged}")

    evaluation = page.get_by_role("region", name="Evaluation")
    await expect(evaluation).to_contain_text("The Evaluation got stuck and never finished.")
    await evaluation.get_by_role("button", name="Try again").click()
    await expect(evaluation).to_contain_text("Evaluation queued…")


async def test_the_posting_stays_readable_when_what_stands_beside_it_fails_to_load(
    page: Page, judged: int
) -> None:
    await page.clock.install()
    for read in ("evaluations", "screenings", "costs", "notes"):
        await page.route(f"**/api/job-postings/{judged}/{read}", lambda route: route.abort())
    await page.goto(f"/#/job-postings/{judged}")
    await expect(text_of(page)).to_contain_text(PIPELINES)
    for _ in range(4):  # each request is tried a few times before it counts as failed
        await page.clock.run_for(10_000)

    await expect(page.get_by_text("Could not load the posting's Evaluations.")).to_be_visible()
    screening = await unfold(page, "Screening")
    await expect(screening).to_contain_text("Screened in")
    await expect(screening).to_contain_text("Could not load the Screening history.")
    await expect(screening).to_contain_text("Scores against today's thresholds")
    await expect(await unfold(page, "Cost")).to_contain_text("Could not load the costs.")
    await expect(await unfold(page, "Notes")).to_contain_text("Could not load the notes.")
    await expect(text_of(page)).to_contain_text(PIPELINES)


async def test_the_evaluation_shows_by_itself_on_a_page_opened_during_the_extraction(
    page: Page,
    api: httpx.AsyncClient,  # noqa: F811
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
) -> None:
    await page.clock.install()

    async def open_the_page(_: object) -> None:
        await page.goto(f"/#/job-postings/{(await posting(api, 'p1'))['id']}")
        await expect(fold(page, "Screening").locator("summary").first).to_contain_text(
            "Screened in"
        )
        await expect(page.get_by_text("This posting has not been evaluated yet.")).to_be_visible()

    fake_llm.pipeline_extraction.while_answering(open_the_page)
    await ingested(api, pulled("p1"))
    await run_queued_tasks()

    await pass_time(page, 15)
    await expect(page.get_by_role("region", name="Evaluation")).to_contain_text("Score 5/10")
    await expect(page.get_by_text("No salary stated")).to_be_visible()


async def test_a_look_begun_before_an_action_does_not_undo_what_it_shows(
    page: Page,
    api: httpx.AsyncClient,  # noqa: F811
    run_queued_tasks: RunTasks,
) -> None:
    await page.clock.install()
    await ingested(api, pulled("p1"))
    await run_queued_tasks()
    posting_id = (await posting(api, "p1"))["id"]
    await page.goto(f"/#/job-postings/{posting_id}")
    close = page.get_by_role("button", name="Close posting")
    await expect(close).to_be_visible()
    read, acted = asyncio.Event(), asyncio.Event()

    async def answer_late(route: Route) -> None:
        before = await route.fetch()
        read.set()
        await acted.wait()
        # Given up on by then, so there may be no one to answer
        with contextlib.suppress(Error):
            await route.fulfill(response=before)

    await page.route(f"**/api/job-postings/{posting_id}", answer_late)
    await page.clock.run_for(10_000)
    await asyncio.wait_for(read.wait(), 5)

    await close.click()
    await expect(page.get_by_role("button", name="Reopen")).to_be_visible()
    acted.set()

    await asyncio.sleep(0.5)
    await expect(page.get_by_role("button", name="Reopen")).to_be_visible()


async def test_what_could_not_be_refreshed_is_said_to_be_out_of_date_until_it_is(
    page: Page,
    api: httpx.AsyncClient,  # noqa: F811
    judged: int,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
) -> None:
    await page.clock.install()
    await page.goto(f"/#/job-postings/{judged}")
    evaluation = page.get_by_role("region", name="Evaluation")
    screening = await unfold(page, "Screening")
    cost = await unfold(page, "Cost")
    await expect(evaluation).to_contain_text("Score 7/10")
    await expect(screening).to_contain_text("Scores against today's thresholds")
    stale = page.get_by_text("so what shows may be out of date")
    await expect(stale).to_have_count(0)

    reads = f"**/api/job-postings/{judged}"
    for read in (f"{reads}/evaluations", f"{reads}/screenings", f"{reads}/costs", reads):
        await page.route(read, lambda route: route.abort())
    await pass_time(page, 25)  # each look is tried a few times before it counts as failed

    await expect(evaluation).to_contain_text("Could not refresh the Evaluations")
    await expect(screening).to_contain_text(
        "Could not refresh its Screening and today's thresholds"
    )
    await expect(screening).to_contain_text("Could not refresh the Screening history")
    await expect(cost).to_contain_text("Could not refresh the costs")
    await expect(cost).to_contain_text("Evaluation $0.0174 · 1 call")  # as it was loaded
    # Over the page, under Evaluation, and in each section with what it could not refresh
    await expect(stale).to_have_count(7)
    await expect(text_of(page)).to_contain_text(PIPELINES)

    await page.unroute_all()
    await pass_time(page, 25)
    await expect(stale).to_have_count(0)


# What it cost


@pytest.mark.parametrize("size", [DESKTOP, PHONE])
async def test_its_cost_is_told_folded_and_call_by_call_under_each_step(
    page: Page, settings: Settings, judged: int, size: ViewportSize
) -> None:
    long_name = "a-model-with-quite-a-long-name-" * 4
    for at, cost, fields in (
        ("2026-06-03T10:00Z", 0.1, {"outcome": "malformed", "effort": "medium"}),
        ("2026-06-02T10:00Z", None, {"provider": "openai", "model": long_name}),
        ("2026-06-04T10:00Z", 1.5, {"step": "cover_letter"}),
    ):
        called(settings, at, cost, job_posting_id=judged, **fields)
    await page.set_viewport_size(size)
    await page.goto(f"/#/job-postings/{judged}")

    cost_fold = fold(page, "Cost")
    # Reading and evaluating it cost $0.0174 each; Screening is on Google's free tier
    await expect(cost_fold.locator("summary")).to_have_text("Cost$1.6348 + 1 unknown")
    await expect(cost_fold.get_by_role("list")).to_have_count(0)

    await unfold(page, "Cost")
    await expect(cost_fold.locator("h4")).to_have_text(
        [
            re.compile(r"^Screening \$0\.00 · \d calls?$"),
            "Extraction $0.0174 · 1 call",
            "Evaluation $0.1174 + 1 unknown · 3 calls",
            "Cover Letter $1.50 · 1 call",
        ]
    )
    screened = cost_fold.get_by_role("list", name="Screening calls").get_by_role("listitem")
    await expect(screened.first).to_contain_text("$0.00")
    await expect(screened.first).not_to_contain_text("effort")
    evaluated = cost_fold.get_by_role("list", name="Evaluation calls").get_by_role("listitem")
    await expect(evaluated).to_have_count(3)
    await expect(evaluated.nth(0)).to_contain_text("$0.0174")
    await expect(evaluated.nth(0)).not_to_contain_text("Failed")
    await expect(evaluated.nth(1)).to_contain_text("$0.10")
    await expect(evaluated.nth(1)).to_contain_text("Failed")
    await expect(evaluated.nth(1)).to_contain_text("Anthropic a-model, effort medium")
    await expect(evaluated.nth(2)).to_contain_text("unknown")
    await expect(evaluated.nth(2)).not_to_contain_text("$")
    await expect(cost_fold).to_contain_text("Only recorded calls count")
    await fits_across(page)


async def test_no_recorded_calls_are_told_from_a_cost_of_nothing_and_a_new_one_shows_by_itself(
    page: Page,
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
) -> None:
    await page.clock.install()
    await ingested(api, pulled("p1"))
    posting_id = (await posting(api, "p1"))["id"]
    await page.goto(f"/#/job-postings/{posting_id}")

    cost = await unfold(page, "Cost")
    await expect(cost.locator("summary")).to_have_text("CostNo recorded calls")
    await expect(cost).to_contain_text("No LLM calls are recorded for this posting.")
    await expect(cost).not_to_contain_text("$")

    called(settings, "2026-06-03T10:00Z", 0, step="screening", job_posting_id=posting_id)
    await pass_time(page, 11)
    await expect(cost.locator("summary")).to_have_text("Cost$0.00")
    await expect(cost).not_to_contain_text("No LLM calls")


# Its Screening


async def test_what_changes_while_the_page_is_idle_shows_by_itself(
    page: Page,
    api: httpx.AsyncClient,  # noqa: F811
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,  # noqa: F811
) -> None:
    await page.clock.install()
    ids = await screened(api, run_queued_tasks, fake_decisions, {NEAR: {"title": noul(0.45)}})
    await page.goto(f"/#/job-postings/{ids[NEAR]}")
    screening = await unfold(page, "Screening")
    await expect(screening.locator("summary").first).to_contain_text("Screened out")
    await expect(screening).to_contain_text("Screening history (1)")

    # No run is under way as the page looks, only due
    await confirm(api, title=0.4)
    await pass_time(page, 11)
    await expect(screening.locator("summary").first).to_contain_text("Focus check pending")
    await run_queued_tasks()
    await pass_time(page, 12)

    await expect(screening.locator("summary").first).to_contain_text("Screened in")
    await expect(screening).to_contain_text("Screening history (2)")
    await expect(page.get_by_role("region", name="Evaluation")).to_contain_text("Score 5/10")


async def test_new_scores_never_stand_beside_the_thresholds_of_the_model_before(
    page: Page,
    api: httpx.AsyncClient,  # noqa: F811
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,  # noqa: F811
) -> None:
    await page.clock.install()
    ids = await screened(api, run_queued_tasks, fake_decisions, {NEAR: {"title": noul(0.35)}})
    await page.goto(f"/#/job-postings/{ids[NEAR]}")
    screening = await unfold(page, "Screening")
    title_row = screening.get_by_role("row", name=re.compile("^Title")).first
    await expect(title_row).to_contain_text("Fail")
    await expect(screening).to_contain_text("Screening history (1)")

    # Its history is slow to arrive, not failed: nothing says that it is behind
    late = asyncio.Event()

    async def answer_late(route: Route) -> None:
        await late.wait()
        with contextlib.suppress(Error):
            await route.continue_()

    await page.route("**/screenings", answer_late)
    await switch(api, D1)
    await run_queued_tasks()
    await pass_time(page, 12)

    await expect(screening.locator("summary").first).to_contain_text("Screened in")
    await expect(title_row).to_have_text(re.compile(r"0\.35.*0\.30.*Pass"))
    await expect(screening.get_by_role("cell", name="Fail")).to_have_count(0)
    await expect(screening).to_contain_text("Screening history (1)")
    late.set()


async def test_scores_of_another_model_are_not_said_to_fail_todays_thresholds(
    page: Page,
    api: httpx.AsyncClient,  # noqa: F811
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,  # noqa: F811
) -> None:
    # A title that passes for the model that screened it, but not for the one after it
    await switch(api, D1)
    answers = {NEAR: {"title": noul(0.35), "location": noul(0.2)}}
    ids = await screened(api, run_queued_tasks, fake_decisions, answers)
    await page.goto(f"/#/job-postings/{ids[NEAR]}")
    screening = await unfold(page, "Screening")
    await expect(screening).to_contain_text("It did not pass its Screening.")

    await switch(api, D2)
    await page.reload()

    await unfold(page, "Screening")
    await expect(screening).to_contain_text(f"These scores are from {D1}.")
    await expect(screening).to_contain_text("It did not pass its Screening.")
    await expect(screening.get_by_role("columnheader", name="Result")).to_have_count(0)


async def test_one_passing_focus_is_enough_and_scores_are_compared_before_rounding(
    page: Page,
    api: httpx.AsyncClient,  # noqa: F811
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,  # noqa: F811
) -> None:
    await rules(api, [title(DATA, focuses=[BACKEND, PLATFORM])])
    answers = {"One fits": {"focus_1": noul(0.1996), "focus_2": noul(0.6)}}
    ids = await screened(api, run_queued_tasks, fake_decisions, answers)

    await page.goto(f"/#/job-postings/{ids['One fits']}")

    screening = fold(page, "Screening")
    await expect(screening.locator("summary").first).to_contain_text("Screened in")
    await unfold(page, "Screening")
    scores = screening.get_by_role("table", name="Scores against today's thresholds")
    rows = scores.get_by_role("row")
    await expect(rows.nth(1)).to_have_text(re.compile(r"Title.*0\.90.*0\.50.*Pass"))
    await expect(rows.nth(3)).to_contain_text(BACKEND["centres_on"])
    await expect(rows.nth(3).get_by_role("cell")).to_have_text(["0.1996", "0.20", "Fail"])
    await expect(rows.nth(4).get_by_role("cell")).to_have_text(["0.60", "0.20", "Pass"])
    await expect(screening).to_contain_text("One passing Focus is enough.")


async def test_a_screened_out_posting_names_what_was_not_asked_and_is_evaluated_anyway(
    page: Page,
    api: httpx.AsyncClient,  # noqa: F811
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,  # noqa: F811
) -> None:
    ids = await screened(api, run_queued_tasks, fake_decisions, {NEAR: {"location": noul(0.1)}})
    await page.goto(f"/#/job-postings/{ids[NEAR]}")

    screening = await unfold(page, "Screening")
    await expect(screening.locator("summary").first).to_contain_text("Screened out")
    scores = screening.get_by_role("table", name="Scores against today's thresholds")
    await expect(scores.get_by_role("row", name=re.compile("Location"))).to_contain_text("Fail")
    await expect(scores.get_by_role("row", name=re.compile("Focus"))).to_contain_text("Not asked")

    evaluation = page.get_by_role("region", name="Evaluation")
    await expect(evaluation.get_by_role("button", name="Evaluate", exact=True)).to_be_hidden()
    await expect(evaluation).to_contain_text("Whatever was not done yet on its current text")
    await evaluation.get_by_role("button", name="Evaluate anyway").click()
    await expect(evaluation).to_contain_text("Screened out, and sent on with Evaluate anyway.")
    await expect(evaluation.get_by_role("button", name="Evaluate anyway")).to_have_count(0)
    await expect(screening.locator("summary").first).to_contain_text("Evaluate anyway")
    await run_queued_tasks()
    await expect(evaluation).to_contain_text("Score 5/10")
    await expect(page.get_by_text("No salary stated")).to_be_visible()


async def test_a_screened_out_posting_is_evaluated_once_and_stays_screened_out(
    page: Page,
    api: httpx.AsyncClient,  # noqa: F811
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,  # noqa: F811
) -> None:
    ids = await screened(api, run_queued_tasks, fake_decisions, {NEAR: {"location": noul(0.1)}})
    await page.goto(f"/#/job-postings/{ids[NEAR]}")

    evaluation = page.get_by_role("region", name="Evaluation")
    await evaluation.get_by_text("Evaluate it once, leaving it screened out").click()
    await evaluation.get_by_role("button", name="Evaluate", exact=True).click()
    await expect(evaluation).to_contain_text("Evaluation queued…")
    await run_queued_tasks()

    await expect(evaluation).to_contain_text("Score 5/10")
    await expect(evaluation.get_by_role("button", name="Evaluate anyway")).to_be_visible()


async def test_the_history_keeps_each_outcome_whatever_todays_thresholds_say(
    page: Page,
    api: httpx.AsyncClient,  # noqa: F811
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,  # noqa: F811
) -> None:
    ids = await screened(api, run_queued_tasks, fake_decisions, {NEAR: {"title": noul(0.45)}})
    await confirm(api, title=0.4)
    await run_queued_tasks()
    assert (await save(api, title=0.6)).status_code == 204

    await page.goto(f"/#/job-postings/{ids[NEAR]}")

    screening = await unfold(page, "Screening")
    await expect(screening.locator("summary").first).to_contain_text("Screened out")
    await expect(screening).to_contain_text("title and location scores are carried over")
    await screening.get_by_text("Screening history (2)").click()
    runs = screening.locator(".runs > li")
    await expect(runs.nth(0)).to_contain_text("Screened in")
    await expect(runs.nth(0)).to_contain_text("Focus only")
    await expect(runs.nth(1)).to_contain_text("Screened out")
    await expect(runs.nth(1)).to_contain_text("Not asked")
    await expect(runs.nth(1)).not_to_contain_text("Focus only")
    await expect(runs.get_by_text(re.compile("Pass|Fail"))).to_have_count(0)


async def test_a_failed_screening_says_why(
    page: Page,
    api: httpx.AsyncClient,  # noqa: F811
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,  # noqa: F811
) -> None:
    fake_decisions.respond_with(Failure("rejected", "Google rejected the request"))
    await ingested(api, pulled("p1"))
    await run_queued_tasks()

    await page.goto(f"/#/job-postings/{(await posting(api, 'p1'))['id']}")

    screening = await unfold(page, "Screening")
    await expect(screening.locator("summary").first).to_contain_text("Failed")
    await screening.get_by_text("Screening history (1)").click()
    await expect(screening.locator(".runs > li")).to_contain_text("Google rejected the request")

    # It failed, whether or not its history can be loaded
    await page.clock.install()
    await page.route("**/screenings", lambda route: route.abort())
    await page.reload()
    screening = await unfold(page, "Screening")
    await pass_time(page, 40)
    await expect(screening).to_contain_text("Could not load the Screening history.")
    await expect(screening.locator("summary").first).to_contain_text("Failed")


# What the user does with it


async def test_a_manual_entry_is_triaged_noted_applied_to_and_closed(
    page: Page, client: httpx.AsyncClient, run_queued_tasks: RunTasks
) -> None:
    entry = await save_manual_entry(client, run_queued_tasks)
    await run_queued_tasks()
    await page.goto(f"/#/job-postings/{entry['id']}")

    await expect(fold(page, "Screening").locator("summary")).to_contain_text("Manual Entry")
    pasted = page.get_by_text(PASTED_TEXT.splitlines()[0])
    await expect(pasted).to_be_hidden()
    await page.get_by_text("Everything you pasted").click()
    await expect(pasted).to_be_visible()

    # Folded until the posting is triaged
    notes = fold(page, "Notes")
    await expect(notes.get_by_label("New note on the posting")).to_be_hidden()
    await page.get_by_role("button", name="Interested").click()
    await expect(page.get_by_role("button", name="Interested")).to_have_attribute(
        "aria-pressed", "true"
    )
    await page.reload()
    await notes.get_by_label("New note on the posting").fill("Ask about the team")
    await notes.get_by_role("button", name="Add note").click()
    await expect(notes.locator("summary")).to_contain_text("1")
    page.on("dialog", lambda dialog: dialog.accept())
    await notes.get_by_role("button", name="Delete").click()
    await expect(notes.locator("summary")).to_contain_text("0")

    await page.get_by_role("button", name="Close posting").click()
    await expect(page.get_by_text(re.compile("^Closed"))).to_be_visible()
    await page.get_by_role("button", name="Reopen").click()
    await expect(page.get_by_role("button", name="Close posting")).to_be_visible()

    await page.get_by_role("button", name="Start application").click()
    await expect(page).to_have_url(re.compile("#/applications/"))
    await page.goto(f"/#/job-postings/{entry['id']}")
    await expect(page.get_by_role("link", name="Your Application")).to_be_visible()
    await expect(page.get_by_role("button", name="Maybe")).to_be_disabled()
    await expect(page.get_by_text("Locked while you have an Application")).to_be_visible()


# Its company's logo


async def test_the_logo_of_its_board_stands_beside_the_company_or_else_its_initials(
    page: Page,
    api: httpx.AsyncClient,  # noqa: F811
) -> None:
    await ingested(api, pulled("p1"))
    url = f"/#/job-postings/{(await posting(api, 'p1'))['id']}"
    asked: list[str] = []
    page.on("request", lambda request: asked.append(request.url))
    company = page.locator(".posting-company")

    await page.goto(url)
    await expect(logo(company)).to_have_text("A")
    without = await logo(company).bounding_box()
    assert not [each for each in asked if "/logo?" in each]

    await kept(api, ICON)
    await page.reload()
    await loaded(company)
    await expect(company.locator("img")).to_have_attribute("alt", "")
    assert await logo(company).bounding_box() == without

    await page.route("**/logo?*", lambda route: route.abort())
    await page.reload()
    await expect(logo(company)).to_have_text("A")
    assert await logo(company).bounding_box() == without
