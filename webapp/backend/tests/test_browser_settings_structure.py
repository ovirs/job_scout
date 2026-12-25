"""How Settings is laid out in the browser: each section at its own address, the bar of stages
with what each runs on, what it cost and a mark when something holds back its work, the links
that open the section a message is about, the Advanced settings, and the width of a phone. What
each section saves is covered by the other browser tests."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import timedelta

import httpx
import pytest
from conftest import set_up_defaults, set_up_provider
from playwright.async_api import Page, Response, Route, expect
from settings_helpers import SECTIONS, section_entry
from test_etl_api import report_adapters
from test_first_run_budget import first_runs_spend
from test_model_prices import UNPRICED
from test_models import age_listings
from test_provider_caps import set_cap, spend
from test_searches import save_key
from test_waits import NO_CREDIT, api, refused  # noqa: F401  # fixtures

from job_scout.config import Settings
from job_scout.llm.fake import OPUS, SONNET_5_5, FakeLlm, FakeModelLister
from job_scout.llm.interface import ListedModel
from job_scout.runtime import Runtime

pytestmark = pytest.mark.browser

STAGES = ["Discover", "Screen", "Read", "Evaluate", "Write"]


async def marked(page: Page) -> dict[str, str]:
    """What each marked stage of the bar is marked with, once everything has loaded."""
    await page.wait_for_load_state("networkidle")
    found = {}
    for stage in STAGES:
        mark = section_entry(page, stage).locator(".mark")
        if await mark.count():
            found[stage] = await mark.get_attribute("title") or ""
    return found


async def everything_works(client: httpx.AsyncClient) -> None:
    """The app set up so that nothing holds back any stage."""
    await set_up_provider(client)
    await set_up_defaults(client)
    await report_adapters(client, "lever")
    await save_key(client)
    response = await client.put("/api/settings/providers/google/key", json={"api_key": "a-key"})
    assert response.is_success, response.text


async def test_each_section_has_an_address_that_works_with_back_and_on_reload(
    page: Page, api_url: str
) -> None:
    async with httpx.AsyncClient(base_url=api_url) as client:
        await everything_works(client)
    current = page.get_by_role("navigation", name="Settings").locator("[aria-current=page]")

    await page.goto("/#/settings/read")
    for section, name in SECTIONS.items():
        await section_entry(page, name).click()
        await expect(page).to_have_url(f"/#/settings/{section}")
        await expect(page.get_by_role("heading", name=name, level=3)).to_be_visible()
        await expect(current).to_have_count(1)
        await expect(current).to_contain_text(name)

    await page.go_back()
    await expect(page.get_by_role("heading", name="Accounts", level=3)).to_be_visible()
    await page.reload()
    await expect(page.get_by_role("heading", name="Accounts", level=3)).to_be_visible()
    await expect(current).to_contain_text("Accounts")
    main = page.get_by_role("navigation", name="Main").locator("[aria-current=page]")
    await expect(main).to_contain_text("Settings")


@pytest.mark.parametrize("address", ["", "/", "/nothing", "/read/more", "/toString"])
async def test_settings_and_an_unknown_section_open_discover(
    page: Page, api_url: str, address: str
) -> None:
    async with httpx.AsyncClient(base_url=api_url) as client:
        await everything_works(client)

    await page.goto(f"/#/settings{address}")

    await expect(page.get_by_role("heading", name="Discover", level=3)).to_be_visible()
    await expect(section_entry(page, "Discover")).to_have_attribute("aria-current", "page")


async def test_each_stage_shows_what_it_runs_on_and_what_it_cost_this_month(
    page: Page, api_url: str, settings: Settings
) -> None:
    async with httpx.AsyncClient(base_url=api_url) as client:
        await everything_works(client)
        choice = {"provider": "anthropic", "model": OPUS.id, "effort": "high"}
        await client.put("/api/settings/defaults", json={"evaluation": choice})
    spend(settings, 1.5, step="evaluation")
    spend(settings, 0.25, step="extraction")
    spend(settings, None, step="cover_letter")
    spend(settings, 0.02, step="board_check", provider="google", automatic=True)
    spend(settings, 0.01, step="location_search_words")
    spend(settings, 0.1, step="screening", provider="google", automatic=True)

    await page.goto("/#/settings")

    await expect(section_entry(page, "Discover")).to_contain_text("Serper$0.03 this month")
    await expect(section_entry(page, "Screen")).to_contain_text("gemini-decision-2$0.10 this month")
    await expect(section_entry(page, "Read")).to_contain_text("Claude Opus 5.5$0.25 this month")
    await expect(section_entry(page, "Evaluate")).to_contain_text(
        "Claude Opus 5.5, high$1.50 this month"
    )
    await expect(section_entry(page, "Write")).to_contain_text("Claude Opus 5.5unknown this month")
    await expect(section_entry(page, "Accounts")).to_contain_text(
        "3 of 5 keys, $1.88 + 1 unknown spent this month"
    )
    assert await marked(page) == {}


async def test_missing_keys_mark_the_stages_that_need_them_and_link_to_accounts(
    page: Page, api_url: str
) -> None:
    async with httpx.AsyncClient(base_url=api_url) as client:
        await set_up_provider(client)
        await set_up_defaults(client)
        await report_adapters(client, "lever")

    await page.goto("/#/settings")

    await expect(section_entry(page, "Discover")).to_contain_text("Not searching")
    assert await marked(page) == {
        "Discover": "Discovery makes no searches. Screening needs a Google key",
        "Screen": "Screening needs a Google key",
    }
    notice = page.get_by_role("alert").filter(has_text="Discovery makes no searches")
    await expect(notice).to_contain_text("No Search Provider has a key. Start with Serper.")
    await notice.get_by_role("link", name="Fix in Accounts").click()
    await expect(page).to_have_url("/#/settings/accounts")
    google = page.get_by_role("listitem", name="Google")
    await expect(google.get_by_role("alert")).to_contain_text("Screening needs a Google key")
    await expect(google.get_by_role("link", name="Fix in")).to_have_count(0)


async def test_discover_is_marked_while_everything_it_searches_through_is_off(
    page: Page, api_url: str
) -> None:
    async with httpx.AsyncClient(base_url=api_url) as client:
        await everything_works(client)
    await page.goto("/#/settings")
    assert await marked(page) == {}
    notice = page.get_by_role("alert").filter(has_text="Discovery makes no searches")

    serper = page.get_by_role("group", name="Serper")
    await serper.get_by_label("Search through Serper").select_option("off")
    await serper.get_by_role("button", name="Save Search through Serper").click()
    await expect(notice).to_contain_text("Every Search Provider with a key is off.")
    await expect(section_entry(page, "Discover")).to_contain_text("Not searching")

    await serper.get_by_label("Search through Serper").select_option("daily")
    await serper.get_by_role("button", name="Save Search through Serper").click()
    await expect(notice).to_have_count(0)
    lever = page.get_by_role("listitem", name="Lever")
    await lever.get_by_label("Search Lever").select_option("off")
    await lever.get_by_role("button", name="Save Search Lever").click()
    await expect(notice).to_contain_text("No ATS is searched.")
    assert await marked(page) == {"Discover": "Discovery makes no searches"}


async def test_a_reached_monthly_cap_marks_the_stages_it_holds_back_but_not_write(
    page: Page, api_url: str, settings: Settings
) -> None:
    async with httpx.AsyncClient(base_url=api_url) as client:
        await everything_works(client)
        spend(settings, 5)
        await set_cap(client, 5)
        await page.goto("/#/settings/evaluate")
        reached = "Anthropic reached its Monthly Cap"
        await expect(page.get_by_role("alert")).to_contain_text(reached)

        # Nor Discover, whose search words, the only work it has there, the user starts
        assert await marked(page) == {"Read": reached, "Evaluate": reached}
        await page.get_by_role("alert").get_by_role("link", name="Fix in Accounts").click()
        anthropic = page.get_by_role("listitem", name="Anthropic")
        await expect(anthropic.get_by_role("alert")).to_contain_text("resumes on 1 ")

        await set_cap(client, None)
        spend(settings, 5, provider="google", step="screening", automatic=True)
        await set_cap(client, 5, "google")
        await client.put(
            "/api/settings/search-providers/serper/monthly-cap", json={"monthly_cap": 1}
        )
    await page.goto("/#/settings/discover")
    await page.reload()

    assert await marked(page) == {
        "Discover": "Serper reached its Monthly Cap. Google reached its Monthly Cap",
        "Screen": "Google reached its Monthly Cap",
    }


async def test_a_spent_first_run_budget_marks_every_stage_a_first_run_goes_through(
    page: Page, api_url: str, settings: Settings
) -> None:
    async with httpx.AsyncClient(base_url=api_url) as client:
        await everything_works(client)
    first_runs_spend(settings, 75)

    await page.goto("/#/settings/read")

    spent = "First Runs used up the First Run Budget"
    notice = page.get_by_role("alert").filter(has_text=spent)
    await expect(notice).to_be_visible()
    assert await marked(page) == dict.fromkeys(["Discover", "Screen", "Read", "Evaluate"], spent)
    await notice.get_by_role("link", name="Fix in Discover").click()
    await expect(page.get_by_role("form", name="First Run Budget")).to_be_visible()
    await expect(notice).to_be_visible()
    await expect(notice.get_by_role("link")).to_have_count(0)


async def test_a_provider_that_refuses_calls_marks_every_stage_on_it_write_too(
    page: Page,
    api: httpx.AsyncClient,  # noqa: F811  # the fixture imported
    runtime: Runtime,
    fake_llm: FakeLlm,
    run_queued_tasks: Callable[[], Awaitable[None]],
) -> None:
    await refused(api, runtime, fake_llm, run_queued_tasks)

    await page.goto("/#/settings/write")

    title = "Anthropic refuses calls because of your account"
    notice = page.get_by_role("alert").filter(has_text=title)
    await expect(notice).to_contain_text(NO_CREDIT.reason)
    await expect(notice.get_by_role("link", name="Fix in Accounts")).to_be_visible()
    marks = await marked(page)
    assert {stage for stage in STAGES if title in marks.get(stage, "")} == {
        "Discover",  # whose search words it writes
        "Read",
        "Evaluate",
        "Write",
    }


async def test_a_key_refused_when_the_models_are_listed_marks_the_stages_on_it(
    page: Page, api_url: str, fake_lister: FakeModelLister
) -> None:
    async with httpx.AsyncClient(base_url=api_url) as client:
        await everything_works(client)
    await page.goto("/#/settings/models")
    await expect(page.get_by_role("row", name=OPUS.display_name)).to_be_visible()

    fake_lister.refuse("API key expired.")
    await page.get_by_role("button", name="Refresh").click()

    await expect(section_entry(page, "Write").locator(".mark")).to_have_count(1)
    marks = await marked(page)
    assert set(marks) == set(STAGES)
    assert marks["Screen"] == "Google did not accept its key"
    assert marks["Write"] == "Anthropic did not accept its key"
    await section_entry(page, "Write").click()
    notice = page.get_by_role("alert").filter(has_text="Anthropic did not accept its key")
    await expect(notice).to_contain_text("Anthropic refused the key: API key expired.")


async def test_a_default_with_no_price_marks_its_stage_only_where_work_runs_by_itself(
    page: Page, api_url: str, fake_lister: FakeModelLister
) -> None:
    fake_lister.listings["openai"] = [UNPRICED]
    unpriced = {"provider": "openai", "model": UNPRICED.id}
    async with httpx.AsyncClient(base_url=api_url) as client:
        await everything_works(client)
        await client.put("/api/settings/providers/openai/key", json={"api_key": "sk-openai"})
        await client.put("/api/settings/defaults", json={"cover_letter": unpriced})
        defaults = (await client.get("/api/settings/defaults")).json()
    # Settings refuses such a default for Evaluation, but one chosen before is kept
    evaluation = next(default for default in defaults if default["step"] == "evaluation")
    evaluation |= {"choice": unpriced, "unpriced": True}

    async def answer(route: Route) -> None:
        await route.fulfill(json=defaults)

    await page.route("**/api/settings/defaults", answer)

    await page.goto("/#/settings/evaluate")

    await expect(section_entry(page, "Evaluate").locator(".mark")).to_have_count(1)
    assert await marked(page) == {"Evaluate": f"{UNPRICED.id} has no price"}
    await page.get_by_role("link", name="Fix in Models and prices").click()
    row = page.get_by_role("row", name=UNPRICED.display_name)
    await expect(row).to_contain_text("No price")
    await expect(row).to_contain_text("EvaluationCover Letter")


async def test_a_default_whose_key_is_gone_is_fixed_in_accounts(
    page: Page, api_url: str, fake_lister: FakeModelLister
) -> None:
    fake_lister.listings["openai"] = [
        ListedModel(
            provider="openai", id="gpt-5.1", display_name="GPT-5.1", snapshot=False, efforts=()
        )
    ]
    async with httpx.AsyncClient(base_url=api_url) as client:
        await everything_works(client)
        await client.put("/api/settings/providers/openai/key", json={"api_key": "sk-openai"})
        choice = {"provider": "openai", "model": "gpt-5.1"}
        await client.put("/api/settings/defaults", json={"cover_letter": choice})
        await client.delete("/api/settings/providers/openai/key")

    await page.goto("/#/settings/write")

    notice = page.get_by_role("alert").filter(has_text="cannot be used")
    await expect(notice).to_contain_text("There is no API key for OpenAI.")
    assert await marked(page) == {
        "Write": "The default model for writing Cover Letters cannot be used"
    }
    await notice.get_by_role("link", name="Fix in Accounts").click()
    openai = page.get_by_role("listitem", name="OpenAI")
    await expect(openai.get_by_role("alert")).to_contain_text("cannot be used")


@pytest.mark.parametrize(
    ("listed", "chosen", "why"),
    [
        (SONNET_5_5, SONNET_5_5, f"does not offer {OPUS.id}"),
        (replace(OPUS, efforts=()), OPUS, f"{OPUS.id} does not take the effort high"),
    ],
    ids=["no longer listed", "no longer takes the effort"],
)
async def test_a_default_that_models_and_prices_cannot_fix_is_changed_where_it_shows(
    page: Page,
    api_url: str,
    fake_lister: FakeModelLister,
    listed: ListedModel,
    chosen: ListedModel,
    why: str,
) -> None:
    async with httpx.AsyncClient(base_url=api_url) as client:
        await everything_works(client)
        choice = {"provider": "anthropic", "model": OPUS.id, "effort": "high"}
        await client.put("/api/settings/defaults", json={"evaluation": choice})
        fake_lister.listings["anthropic"] = [listed]
        await client.post("/api/settings/models/refresh")

    await page.goto("/#/settings/evaluate")

    notice = page.get_by_role("alert").filter(has_text="for evaluating postings cannot be used")
    await expect(notice).to_contain_text(why)
    await expect(notice.get_by_role("link")).to_have_count(0)
    default = page.get_by_role("group", name="Default model")
    await default.get_by_label("Model").select_option(f"anthropic/{chosen.id}")
    await default.get_by_role("button", name="Save").click()
    await expect(notice).to_have_count(0)
    assert "Evaluate" not in await marked(page)


@pytest.mark.parametrize("last", ["the models", "the defaults"])
async def test_a_default_its_provider_withdrew_is_marked_once_a_day_old_listing_is_replaced(
    page: Page, api_url: str, settings: Settings, fake_lister: FakeModelLister, last: str
) -> None:
    async with httpx.AsyncClient(base_url=api_url) as client:
        await everything_works(client)
    fake_lister.listings["anthropic"] = [SONNET_5_5]
    age_listings(settings, by=timedelta(days=1))
    defaults_read, models_answered = asyncio.Event(), asyncio.Event()

    async def read_the_old_listing(route: Route) -> None:
        if defaults_read.is_set():
            await route.continue_()
            return
        answered = await route.fetch()
        body = await answered.body()
        defaults_read.set()
        if last == "the defaults":
            await models_answered.wait()
            await asyncio.sleep(0.2)
        await route.fulfill(status=200, content_type="application/json", body=body)

    async def wait_for_the_defaults(route: Route) -> None:
        await defaults_read.wait()
        if last == "the models":
            await asyncio.sleep(0.2)
        await route.continue_()

    def answered(response: Response) -> None:
        if response.url.endswith("/api/settings/models"):
            models_answered.set()

    page.on("response", answered)
    await page.route("**/api/settings/defaults", read_the_old_listing)
    await page.route("**/api/settings/models", wait_for_the_defaults)

    await page.goto("/#/settings/screen")

    await expect(section_entry(page, "Evaluate").locator(".mark")).to_have_attribute(
        "title", "The default model for evaluating postings cannot be used"
    )


async def test_the_thresholds_are_closed_and_say_how_many_differ_from_the_defaults(
    page: Page, api_url: str
) -> None:
    async with httpx.AsyncClient(base_url=api_url) as client:
        await everything_works(client)
        model = {"model": "gemini-decision-2"}
        posting = {"title": 0.6, "location": 0.4, "focus": 0.3}
        response = await client.put("/api/screening/posting-thresholds", json=posting | model)
        assert response.is_success, response.text
    await page.goto("/#/settings/screen")

    advanced = page.locator("details").filter(has_text="Advanced")
    await expect(advanced.locator("summary")).to_contain_text(
        "2 of 3 differ from the model's defaults"
    )
    title = page.get_by_role("form", name="Posting Screening").get_by_label("Title")
    await expect(title).to_be_hidden()
    await advanced.locator("summary").click()
    await expect(title).to_have_value("0.6")

    await section_entry(page, "Discover").click()
    summary = advanced.locator("summary")
    await expect(summary).to_contain_text("None differ from the model's defaults")
    aggregator = page.get_by_label("Aggregator")
    await expect(aggregator).to_be_hidden()
    await summary.click()
    await aggregator.fill("0.5")
    form = page.get_by_role("form", name="Discovery filtering")
    await form.get_by_role("button", name="Save").click()
    await expect(summary).to_contain_text("1 of 2 differs from the model's defaults")


async def test_the_models_table_finds_a_model_and_says_which_have_no_price(
    page: Page, api_url: str, fake_lister: FakeModelLister
) -> None:
    fake_lister.listings["openai"] = [UNPRICED]
    async with httpx.AsyncClient(base_url=api_url) as client:
        await everything_works(client)
        await client.put("/api/settings/providers/openai/key", json={"api_key": "sk-openai"})
    await page.goto("/#/settings/models")
    rows = page.get_by_role("table", name="Models and prices").locator("tbody > tr")

    # Claude Opus, gpt-5, and the screening model, which no picker offers
    await expect(rows).to_have_count(3)
    opus = rows.filter(has_text=OPUS.id)
    await expect(opus).to_contain_text("ExtractionEvaluationCover LetterLocation search words")
    await expect(rows.filter(has_text="gemini-decision-2")).to_contain_text("ScreeningBoard check")

    await page.get_by_role("button", name="No price 1").click()
    await expect(rows).to_have_count(1)
    await expect(rows).to_contain_text(UNPRICED.id)
    await page.get_by_role("button", name="All", exact=False).filter(has_text="All").click()
    await page.get_by_label("Find a model").fill("gemini-decision-1")
    await expect(rows).to_have_count(1)
    await expect(rows).to_contain_text("Not listed")
    await expect(page.get_by_role("link", name="Anthropic's price page")).to_be_visible()


async def test_links_elsewhere_open_the_section_they_are_about(
    page: Page, api_url: str, settings: Settings
) -> None:
    async with httpx.AsyncClient(base_url=api_url) as client:
        await everything_works(client)
    await page.goto("/#/costs")
    for name, section in (
        ("Prices", "models"),
        ("Monthly Caps", "accounts"),
        ("First Run Budget", "discover"),
    ):
        link = page.get_by_role("main").get_by_role("link", name=name, exact=True)
        await expect(link).to_have_attribute("href", f"#/settings/{section}")
    await page.goto("/#/searches")
    link = page.get_by_role("main").get_by_role("link", name="Settings")
    await expect(link).to_have_attribute("href", "#/settings/discover")


async def test_a_past_month_shows_no_token_counts(page: Page, api_url: str) -> None:
    async with httpx.AsyncClient(base_url=api_url) as client:
        await everything_works(client)
        costs = (await client.get("/api/costs")).json()
    past = "2026-01-01"

    async def two_months(route: Route) -> None:
        month = past if past in route.request.url else costs["month"]
        months = [costs["month"], past]
        await route.fulfill(json=costs | {"month": month, "months": months})

    await page.route("**/api/costs*", two_months)
    await page.goto("/#/costs")
    tokens = page.get_by_role("heading", name="Tokens")
    await expect(tokens).to_be_visible()

    await page.get_by_role("combobox", name="Month").select_option("January 2026")

    await expect(page.get_by_text("No LLM calls in January 2026.").first).to_be_visible()
    await expect(tokens).to_have_count(0)


async def test_no_section_scrolls_sideways_on_a_phone(
    page: Page, api_url: str, settings: Settings, fake_lister: FakeModelLister
) -> None:
    fake_lister.listings["openai"] = [UNPRICED]
    async with httpx.AsyncClient(base_url=api_url) as client:
        await everything_works(client)
        await client.put("/api/settings/providers/openai/key", json={"api_key": "sk-openai"})
        await client.put(
            "/api/settings/search-providers/serper/monthly-cap", json={"monthly_cap": 1}
        )
    first_runs_spend(settings, 75)
    await page.set_viewport_size({"width": 390, "height": 844})
    await page.goto("/#/settings")

    for section, name in SECTIONS.items():
        await page.goto(f"/#/settings/{section}")
        await expect(page.get_by_role("heading", name=name, level=3)).to_be_visible()
        await page.wait_for_load_state("networkidle")
        for details in await page.locator("main details > summary").all():
            await details.click()
        if section == "models":
            await page.get_by_role("button", name=f"Add the price of {UNPRICED.id}").click()
        if section == "discover":  # the widest a picker gets
            await page.get_by_label("Fresh Runs ask for pages from").select_option("none")
        width = await page.evaluate("document.documentElement.scrollWidth")
        assert width <= 390, f"{name} is {width}px wide"
