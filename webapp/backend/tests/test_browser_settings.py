"""The sections of the Settings page in the browser (`test_browser_settings_structure.py` has how
they fit together): Provider keys shown masked, removing the last one
returning the app to the setup screen, hiding a model, each step's default model, the
recommended Evaluation default kept through setup and still shown as recommended when an
answer leaves out its effort, which steps setup says its model is for, each default's
recommendation and problem shown anew when the models are refreshed, a Search Provider's
key added, refused and removed, Fresh Runs, Full Sweeps and pages per Search Provider, each
saved when the user says, a month's estimate of searches before they do, the Monthly Cap and
when it stops Discovery, Discovery's limit on companies a day's run adds, model prices, and,
on the Costs page, this month's LLM tokens and their cost."""

import httpx
import httpx2
import psycopg
import pytest
from conftest import TEST_KEY, FakeSearchProviders, set_up_defaults, set_up_provider
from playwright.async_api import Dialog, Page, Route, expect
from settings_helpers import section_entry
from test_etl_api import report_adapters
from test_screening_rules import REMOTE_US, STAFF, location, saved, title
from test_searches import save_key

from job_scout.config import Settings
from job_scout.llm.fake import OPUS, SONNET_5_5, FakeModelLister
from job_scout.llm.interface import ListedModel
from job_scout.owners import LOCAL_USER_ID

pytestmark = pytest.mark.browser


async def test_removing_the_last_key_returns_the_app_to_the_setup_screen(
    page: Page, api_url: str
) -> None:
    async with httpx.AsyncClient(base_url=api_url) as client:
        await set_up_provider(client)
        await set_up_defaults(client)

    async def accept(dialog: Dialog) -> None:
        await dialog.accept()

    page.on("dialog", accept)
    await page.goto("/#/settings/accounts")
    anthropic = page.get_by_role("listitem", name="Anthropic")
    await expect(anthropic).to_contain_text("sk-…0000")
    await expect(anthropic).not_to_contain_text(TEST_KEY)
    await anthropic.get_by_role("button", name="Remove key").click()

    await expect(page.get_by_role("heading", name="Set up Job Scout")).to_be_visible()
    await expect(page.get_by_role("navigation", name="Main")).to_be_hidden()


async def test_a_model_hidden_in_settings_is_no_longer_offered(page: Page, api_url: str) -> None:
    async with httpx.AsyncClient(base_url=api_url) as client:
        await set_up_provider(client)
        await set_up_defaults(client)

        await page.goto("/#/settings/models")
        opus = page.get_by_role("table", name="Models and prices").get_by_role(
            "row", name="Claude Opus 5.5"
        )
        await expect(opus).to_contain_text("claude-opus-5-5")
        await opus.get_by_role("button", name="Hide claude-opus-5-5").click()

        await expect(opus).to_contain_text("Hidden")
        await expect(opus.get_by_role("button", name="Offer claude-opus-5-5 again")).to_be_visible()
        assert (await client.get("/api/models")).json() == []


async def test_a_steps_default_is_changed_and_a_default_that_cannot_be_used_is_flagged(
    page: Page, api_url: str
) -> None:
    async with httpx.AsyncClient(base_url=api_url) as client:
        await set_up_provider(client)
        await set_up_defaults(client)

        await page.goto("/#/settings/evaluate")
        evaluation = page.get_by_role("group", name="Default model")
        await expect(evaluation).to_contain_text("Claude Opus 5.5")
        await evaluation.get_by_label("Effort").select_option("max")
        await evaluation.get_by_role("button", name="Save").click()
        await expect(evaluation).to_contain_text("effort max")

        await page.goto("/#/settings/models")
        await page.get_by_role("button", name="Hide claude-opus-5-5").click()
        await section_entry(page, "Evaluate").click()

        problem = page.get_by_role("alert").filter(has_text="for evaluating postings")
        await expect(problem).to_contain_text(
            "The default model for evaluating postings cannot be used. Anthropic does not offer"
            " claude-opus-5-5, or it is hidden. Its runs fail until you offer it again or choose"
            " another."
        )
        await problem.get_by_role("link", name="Fix in Models and prices").click()
        await page.get_by_role("button", name="Offer claude-opus-5-5 again").click()
        await section_entry(page, "Evaluate").click()
        await expect(evaluation).to_contain_text("effort max")
        await expect(problem).to_have_count(0)
        defaults = (await client.get("/api/settings/defaults")).json()
        assert [default["choice"]["effort"] for default in defaults] == [None, "max", None, None]


async def test_setup_keeps_the_recommended_evaluation_default_and_settings_shows_it(
    page: Page, api_url: str, fake_lister: FakeModelLister
) -> None:
    fake_lister.listings["anthropic"] = [OPUS, SONNET_5_5]

    await page.goto("/#/settings")
    await page.get_by_label("Anthropic API key").fill(TEST_KEY)
    await page.get_by_role("button", name="Save key").click()
    chosen = page.get_by_role("list", name="Already chosen").get_by_role(
        "listitem", name="Evaluating a Job Posting"
    )
    await expect(chosen).to_contain_text("Claude Sonnet 5.5 claude-sonnet-5-5, effort medium")
    await expect(chosen).to_contain_text("Recommended")
    await expect(
        page.get_by_text(
            "The model, and its effort where it has one, for the other steps. "
            "The steps listed below keep theirs. "
            "You can choose another for each step later in Settings: "
            "a cheaper one for writing search words, say.",
            exact=True,
        )
    ).to_be_visible()
    await expect(page.get_by_text("reads, evaluates and writes")).to_have_count(0)
    await page.get_by_role("button", name="Use for the other steps").click()

    await section_entry(page, "Evaluate").click()
    evaluation = page.get_by_role("group", name="Default model")
    await expect(evaluation).to_contain_text("claude-sonnet-5-5, effort medium")
    await expect(evaluation).to_contain_text("Recommended")
    async with httpx.AsyncClient(base_url=api_url) as client:
        defaults = (await client.get("/api/settings/defaults")).json()
    assert [(default["choice"]["model"], default["choice"]["effort"]) for default in defaults] == [
        ("claude-opus-5-5", None),
        ("claude-sonnet-5-5", "medium"),
        ("claude-opus-5-5", None),
        ("claude-opus-5-5", None),
    ]


async def test_setup_says_the_model_does_every_step_when_none_has_a_default(
    page: Page, api_url: str
) -> None:
    async with httpx.AsyncClient(base_url=api_url) as client:
        await set_up_provider(client)
    await page.goto("/")

    await expect(page.get_by_role("button", name="Use for every step")).to_be_visible()
    await expect(
        page.get_by_text(
            "The model, and its effort where it has one, that reads, evaluates and writes. "
            "You can choose another for each step later in Settings: "
            "a cheaper one for writing search words, say.",
            exact=True,
        )
    ).to_be_visible()
    await expect(page.get_by_role("list", name="Already chosen")).to_have_count(0)


async def test_a_default_matches_its_recommended_choice_when_one_leaves_out_the_effort(
    page: Page, api_url: str
) -> None:
    async with httpx.AsyncClient(base_url=api_url) as client:
        await set_up_provider(client)
        await set_up_defaults(client)
        defaults = (await client.get("/api/settings/defaults")).json()
    for default in defaults:
        if default["step"] == "evaluation":
            # The same choice as the default (effort null), with no effort at all
            default["recommended"] = {"provider": "anthropic", "model": "claude-opus-5-5"}

    async def recommend_without_effort(route: Route) -> None:
        await route.fulfill(json=defaults)

    await page.route("**/api/settings/defaults", recommend_without_effort)
    await page.goto("/#/settings/evaluate")

    evaluation = page.get_by_role("group", name="Default model")
    await expect(evaluation).to_contain_text("Claude Opus 5.5")
    await expect(evaluation.get_by_text("Recommended", exact=True)).to_be_visible()
    await expect(evaluation.get_by_text("Recommended:")).to_have_count(0)


async def test_refreshing_the_models_shows_each_defaults_recommendation_and_problem_anew(
    page: Page, api_url: str, fake_lister: FakeModelLister
) -> None:
    async with httpx.AsyncClient(base_url=api_url) as client:
        await set_up_provider(client)
        await set_up_defaults(client)

    await page.goto("/#/settings/evaluate")
    evaluation = page.get_by_role("group", name="Default model")
    problem = page.get_by_role("alert").filter(has_text="The default model for evaluating postings")
    await expect(evaluation).to_contain_text("Claude Opus 5.5")
    await expect(evaluation.get_by_text("Recommended:")).to_have_count(0)
    await expect(problem).to_have_count(0)

    fake_lister.listings["anthropic"] = [SONNET_5_5]
    await section_entry(page, "Models and prices").click()
    await page.get_by_role("button", name="Refresh").click()
    await expect(page.get_by_role("row", name="Claude Sonnet 5.5")).to_be_visible()
    await section_entry(page, "Evaluate").click()

    await expect(evaluation.get_by_text("Recommended:")).to_contain_text(
        "Claude Sonnet 5.5 claude-sonnet-5-5, effort medium"
    )
    await expect(problem).to_contain_text(
        "cannot be used. Anthropic does not offer claude-opus-5-5"
    )


async def test_a_search_providers_key_is_added_refused_and_removed(
    page: Page, api_url: str, fake_search_providers: FakeSearchProviders
) -> None:
    async with httpx.AsyncClient(base_url=api_url) as client:
        await set_up_provider(client)
        await set_up_defaults(client)

    async def accept(dialog: Dialog) -> None:
        await dialog.accept()

    page.on("dialog", accept)
    no_key = page.get_by_text("No Search Provider has a key. Start with Serper.")
    await page.goto("/#/settings/accounts")
    serper = page.get_by_role("list", name="Search Providers").get_by_role(
        "listitem", name="Serper"
    )
    await expect(no_key).to_be_visible()
    await page.goto("/#/searches")
    notice = page.get_by_text("Discovery makes no searches: no Search Provider has a key.")
    await expect(notice).to_be_visible()
    await notice.get_by_role("link", name="Settings").click()

    await serper.get_by_label("Serper API key").fill("serper-key-0123456789")
    await serper.get_by_role("button", name="Save key").click()
    await expect(serper).to_contain_text("ser…6789")
    await expect(no_key).to_be_hidden()
    cap = page.get_by_role("form", name="Monthly Cap on Serper")
    await expect(cap).to_contain_text("This month: 1 requests used")

    fake_search_providers.answer(httpx2.Response(403, json={"message": "Unauthorized."}))
    await serper.get_by_role("button", name="Replace key").click()
    await serper.get_by_label("Serper API key").fill("another-key-0123456789")
    release = fake_search_providers.hold()
    await serper.get_by_role("button", name="Save key").click()
    # A check under way cannot be cancelled, only waited for
    try:
        await expect(serper.get_by_role("button", name="Checking…")).to_be_visible()
        await expect(serper.get_by_role("button", name="Cancel")).to_be_disabled()
    finally:
        release.set()  # or the API never stops
    await expect(serper.get_by_role("alert")).to_have_text("Serper refused the key: Unauthorized.")
    await expect(cap).to_contain_text("This month: 2 requests used")  # the refused one's too
    await serper.get_by_role("button", name="Cancel").click()
    await expect(serper).to_contain_text("ser…6789")

    await page.goto("/#/searches")
    await expect(page.get_by_role("heading", name="Searches")).to_be_visible()
    await expect(page.get_by_text("No Searches yet.")).to_be_visible()
    await expect(notice).to_be_hidden()

    await page.goto("/#/settings/accounts")
    await serper.get_by_role("button", name="Remove key").click()
    await expect(serper).to_contain_text("No key")
    await expect(no_key).to_be_visible()


async def test_how_often_each_ats_and_search_provider_is_searched_is_set(
    page: Page, api_url: str
) -> None:
    async with httpx.AsyncClient(base_url=api_url) as client:
        await set_up_provider(client)
        await set_up_defaults(client)
        await report_adapters(client, "lever")

    await page.goto("/#/settings/discover")
    atss = page.get_by_role("list", name="ATSs searched")
    lever = atss.get_by_role("listitem", name="Lever")
    icims = atss.get_by_role("listitem", name="iCIMS")
    await expect(lever).to_contain_text("Supported")
    await expect(lever.get_by_label("Search Lever")).to_have_value("every_3_days")
    await expect(icims).to_contain_text("Leads only")
    await expect(icims.get_by_label("Search iCIMS")).to_have_value("off")

    await icims.get_by_label("Search iCIMS").select_option("weekly")
    await expect(icims).to_contain_text("Not saved")
    await icims.get_by_role("button", name="Save Search iCIMS").click()
    await expect(icims).to_contain_text("Saved")
    brave = page.get_by_role("group", name="Brave")
    await expect(brave.get_by_label("Search through Brave")).to_have_value("weekly")
    await brave.get_by_label("Search through Brave").select_option("off")
    await brave.get_by_role("button", name="Save Search through Brave").click()
    await expect(brave).to_contain_text("Saved")

    await page.reload()
    await expect(icims.get_by_label("Search iCIMS")).to_have_value("weekly")
    await expect(brave.get_by_label("Search through Brave")).to_have_value("off")


async def test_fresh_runs_full_sweeps_and_pages_are_set_and_a_filter_that_misses_days_refused(
    page: Page, api_url: str
) -> None:
    async with httpx.AsyncClient(base_url=api_url) as client:
        await set_up_provider(client)
        await set_up_defaults(client)
        await report_adapters(client, "lever")  # searched every 3 days

    await page.goto("/#/settings/discover")
    serper = page.get_by_role("group", name="Serper")
    brave = page.get_by_role("group", name="Brave")
    freshness = serper.get_by_label("Fresh Runs ask for pages from")
    full_sweep = serper.get_by_label("Full Sweeps")
    await expect(freshness).to_have_value("past_week")
    await expect(full_sweep).to_have_value("every_4_weeks")
    await expect(serper.get_by_label("Pages read per run on Serper")).to_have_value("6")
    await expect(brave.get_by_label("Pages read per run on Brave")).to_have_value("2")
    await expect(brave.get_by_label("Fresh Runs ask for pages from")).to_have_count(0)
    await expect(brave).to_contain_text("Always runs Full Sweeps")

    save_freshness = serper.get_by_role("button", name="Save Fresh Runs ask for pages from")
    await freshness.select_option("past_day")
    await save_freshness.click()
    await expect(serper.get_by_role("alert")).to_contain_text(
        "Fresh Runs on Serper look back only the past day, but Discovery would search Lever"
        " every 3 days: the days in between would be missed."
    )
    await serper.get_by_role("button", name="Discard Fresh Runs ask for pages from").click()
    await expect(freshness).to_have_value("past_week")

    lever = page.get_by_role("list", name="ATSs searched").get_by_role("listitem", name="Lever")
    await lever.get_by_label("Search Lever").select_option("daily")
    await lever.get_by_role("button", name="Save Search Lever").click()
    await expect(lever).to_contain_text("Saved")
    await freshness.select_option("past_day")
    await save_freshness.click()
    await expect(serper).to_contain_text("Saved")
    await full_sweep.select_option("every_week")
    await serper.get_by_role("button", name="Save Full Sweeps").click()
    await brave.get_by_label("Pages read per run on Brave").select_option("4")
    await brave.get_by_role("button", name="Save Pages read per run on Brave").click()
    await expect(brave).to_contain_text("Saved")
    # From the other side: searching Lever less often would now miss days
    await lever.get_by_label("Search Lever").select_option("weekly")
    await lever.get_by_role("button", name="Save Search Lever").click()
    await expect(lever.get_by_role("alert")).to_contain_text("would be missed")

    await page.reload()
    await expect(freshness).to_have_value("past_day")
    await expect(full_sweep).to_have_value("every_week")
    await expect(brave.get_by_label("Pages read per run on Brave")).to_have_value("4")
    await expect(lever.get_by_label("Search Lever")).to_have_value("daily")


async def test_a_months_estimate_follows_changes_on_screen_before_they_are_saved(
    page: Page, api_url: str
) -> None:
    async with httpx.AsyncClient(base_url=api_url) as client:
        await set_up_provider(client)
        await set_up_defaults(client)
        await report_adapters(client, "lever")  # searched every 3 days
        await save_key(client)
        await saved(client, [title(STAFF)], [location(REMOTE_US, search_words=["remote"])])

    await page.goto("/#/settings/discover")
    serper = page.get_by_role("group", name="Serper")
    month = page.get_by_role("list", name="A month of searches").get_by_role(
        "listitem", name="Serper a month"
    )
    # Every 3 days for 30 days, and a Full Sweep 4 weeks after the first: 11 runs of 6 pages
    await expect(month).to_contain_text("about 66 requests a month, in 11 runs")

    await serper.get_by_label("Pages read per run on Serper").select_option("3")
    await expect(month).to_contain_text("about 33 requests a month, in 11 runs (66 as saved)")
    lever = page.get_by_role("list", name="ATSs searched").get_by_role("listitem", name="Lever")
    await lever.get_by_label("Search Lever").select_option("weekly")
    await expect(month).to_contain_text("about 15 requests a month, in 5 runs (66 as saved)")

    # The changes stay while the user looks at another section
    await section_entry(page, "Accounts").click()
    await expect(month).to_be_hidden()
    await section_entry(page, "Discover").click()
    await expect(month).to_contain_text("about 15 requests a month, in 5 runs (66 as saved)")
    await expect(serper.get_by_role("combobox", name="Pages read per run on Serper")).to_have_value(
        "3"
    )

    await page.reload()  # nothing was saved
    await expect(month).to_contain_text("about 66 requests a month, in 11 runs")
    await expect(month).not_to_contain_text("as saved")

    await serper.get_by_label("Pages read per run on Serper").select_option("3")
    await serper.get_by_role("button", name="Save Pages read per run on Serper").click()
    await expect(serper).to_contain_text("Saved")
    await expect(month).to_contain_text("about 33 requests a month, in 11 runs")
    await expect(month).not_to_contain_text("as saved")


async def test_a_monthly_cap_is_set_and_settings_and_searches_say_when_it_stops_discovery(
    page: Page, api_url: str
) -> None:
    async with httpx.AsyncClient(base_url=api_url) as client:
        await set_up_provider(client)
        await set_up_defaults(client)
        await save_key(client)  # its check: one request

    await page.goto("/#/settings/accounts")
    cap = page.get_by_role("form", name="Monthly Cap on Serper")
    await expect(cap).to_contain_text(
        "This month: 1 requests used of its Monthly Cap of 2000, 1999 left."
    )
    await expect(cap.get_by_label("Requests a month")).to_have_value("2000")
    await cap.get_by_label("Requests a month").fill("6")
    await cap.get_by_role("button", name="Save cap").click()
    await expect(cap).to_contain_text("Saved")

    # 5 left, fewer than the 6 pages a run reads, until the next month's 6
    stopped = (
        "Discovery on Serper has stopped: its Monthly Cap of 6 requests leaves 5 this month"
        " (1 are used), fewer than the 6 a run reads. Its Search Runs wait, and resume on "
    )
    notice = page.get_by_role("alert").filter(has_text="Discovery on Serper has stopped")
    await expect(notice).to_contain_text(stopped)
    await page.goto("/#/searches")
    await expect(notice).to_contain_text(stopped)
    searches_text = await notice.inner_text()

    await notice.get_by_role("link", name="raise its cap").click()
    await expect(cap).to_be_visible()
    assert searches_text in await notice.inner_text()  # word for word, the date too

    # A cap fewer than a run's pages never resumes on its own
    await cap.get_by_label("Requests a month").fill("4")
    await cap.get_by_role("button", name="Save cap").click()
    await expect(notice).to_contain_text(
        "fewer than the 6 a run reads. A whole month of it is fewer too, so its Search Runs"
        " wait until you raise or turn off its cap, or read fewer pages a run, in Settings."
    )
    await expect(notice).not_to_contain_text("resume on")
    await cap.get_by_label("Monthly Cap on Serper").uncheck()
    await cap.get_by_role("button", name="Save cap").click()
    await expect(cap).to_contain_text("This month: 1 requests used, with no Monthly Cap.")
    await expect(notice).to_have_count(0)


async def test_discoverys_limit_on_companies_per_run_is_changed_and_turned_off(
    page: Page, api_url: str
) -> None:
    async with httpx.AsyncClient(base_url=api_url) as client:
        await set_up_provider(client)
        await set_up_defaults(client)

    await page.goto("/#/settings/discover")
    form = page.get_by_role("form", name="New companies")
    limited = form.get_by_label("Limit companies added per run")
    per_run = form.get_by_label("Companies per run")
    await expect(limited).to_be_checked()
    await expect(per_run).to_have_value("50")

    await per_run.fill("20")
    await form.get_by_role("button", name="Save").click()
    await expect(form).to_contain_text("Saved")
    await per_run.fill("25")  # an unsaved change is not shown as saved
    await expect(form).not_to_contain_text("Saved")
    await per_run.fill("20")
    await form.get_by_role("button", name="Save").click()
    await expect(form).to_contain_text("Saved")
    await page.reload()
    await expect(per_run).to_have_value("20")

    await limited.uncheck()
    await expect(per_run).to_be_disabled()
    await form.get_by_role("button", name="Save").click()
    await expect(form).to_contain_text("Saved")
    async with httpx.AsyncClient(base_url=api_url) as client:
        response = await client.get("/api/settings/discovery")
    assert response.json() == {"limit_companies_per_run": None}
    await page.reload()
    await expect(limited).not_to_be_checked()


async def test_this_months_llm_tokens_are_shown_per_provider_model_and_step(
    page: Page, api_url: str, settings: Settings
) -> None:
    async with httpx.AsyncClient(base_url=api_url) as client:
        await set_up_provider(client)
        await set_up_defaults(client)
    await page.goto("/#/costs")
    await expect(page.get_by_text("No LLM calls yet this month.")).to_be_visible()

    with psycopg.connect(settings.database_url) as conn:
        conn.execute(
            "INSERT INTO llm_calls (owner_id, provider, model, requested_model, step, called_at,"
            " outcome, automatic, first_run, input_tokens, cache_read_tokens, cache_write_tokens,"
            " output_tokens, cost) VALUES"
            " (%(owner)s, 'anthropic', 'claude-opus-5-5', 'claude-opus-5-5', 'evaluation', now(),"
            " 'ok', false, false, 1200, 30000, 400, 500, 0.0228),"
            " (%(owner)s, 'anthropic', 'claude-opus-5-5', 'claude-opus-5-5', 'evaluation', now(),"
            " 'malformed', false, false, 1000, 0, 0, 700, null),"
            " (%(owner)s, 'openai', 'gpt-5', 'gpt-5', 'extraction', now(), 'ok', false, false,"
            " 800, 0, null, 90, null)",
            {"owner": LOCAL_USER_ID},
        )
    await page.reload()

    table = page.get_by_role("table", name="Tokens used this month")
    rows = table.get_by_role("row")
    await expect(rows).to_have_count(3)
    await expect(rows.nth(1)).to_have_text(
        "Anthropicclaude-opus-5-5Evaluation22,20030,0004001,200$0.0228 + 1 unknown"
    )
    await expect(rows.nth(2)).to_have_text("OpenAIgpt-5Extraction18000–90unknown")


GPT_5 = ListedModel(
    provider="openai", id="gpt-5", display_name="GPT-5", snapshot=False, efforts=("low",)
)


async def test_a_model_with_no_price_is_a_default_only_once_its_price_is_added(
    page: Page, api_url: str, fake_lister: FakeModelLister
) -> None:
    fake_lister.listings["openai"] = [GPT_5]
    async with httpx.AsyncClient(base_url=api_url) as client:
        await set_up_provider(client)
        await set_up_defaults(client)
        await client.put("/api/settings/providers/openai/key", json={"api_key": "sk-openai"})
    await page.goto("/#/settings/evaluate")

    evaluation = page.get_by_role("group", name="Default model")
    await evaluation.get_by_label("Model").select_option("openai/gpt-5")
    await evaluation.get_by_role("button", name="Save").click()
    await expect(evaluation.get_by_role("alert")).to_contain_text("gpt-5 has no price.")

    await section_entry(page, "Models and prices").click()
    table = page.get_by_role("table", name="Models and prices")
    await table.get_by_role("button", name="Add the price of gpt-5", exact=True).click()
    form = table.get_by_role("form", name="Price of gpt-5")
    for part, price in (
        ("Input", "1.25"),
        ("Cache read", "0.125"),
        ("Cache write", "1.25"),
        ("Output", "10"),
    ):
        await form.get_by_label(part).fill(price)
    await form.get_by_role("button", name="Save price").click()

    row = table.get_by_role("row", name="GPT-5 OpenAI")
    await expect(row).to_contain_text("Your price")
    await expect(row).to_contain_text("$1.25$0.125$1.25$10.00")
    await section_entry(page, "Evaluate").click()
    await evaluation.get_by_label("Model").select_option("openai/gpt-5")
    await evaluation.get_by_role("button", name="Save").click()
    await expect(evaluation).to_contain_text("GPT-5 gpt-5, Provider default effort")


async def test_a_shipped_price_is_replaced_and_taken_back(page: Page, api_url: str) -> None:
    async with httpx.AsyncClient(base_url=api_url) as client:
        await set_up_provider(client)
        await set_up_defaults(client)
    await page.goto("/#/settings/models")
    table = page.get_by_role("table", name="Models and prices")
    row = table.get_by_role("row").filter(has=page.get_by_text("claude-opus-5-5", exact=True))
    await expect(row).to_contain_text("$4.00$0.20$5.00$20.00")

    await row.get_by_role("button", name="Change the price of claude-opus-5-5").click()
    await table.get_by_label("Output").fill("0")
    await table.get_by_role("button", name="Save price").click()
    await expect(row).to_contain_text("$4.00$0.20$5.00$0.00")
    await expect(row).to_contain_text("Your price")

    await row.get_by_role("button", name="Change the price of claude-opus-5-5").click()
    await table.get_by_role("button", name="Drop your price").click()
    await expect(row).to_contain_text("$4.00$0.20$5.00$20.00")


async def test_setup_asks_for_the_price_of_a_model_that_has_none(
    page: Page, api_url: str, fake_lister: FakeModelLister
) -> None:
    fake_lister.listings["openai"] = [GPT_5]
    async with httpx.AsyncClient(base_url=api_url) as client:
        await client.put("/api/settings/providers/openai/key", json={"api_key": "sk-openai"})
    await page.goto("/")

    missing = page.get_by_role("region", name="Missing price")
    await expect(missing).to_contain_text("gpt-5 has no price.")
    for part in ("Input", "Cache read", "Cache write", "Output"):
        await missing.get_by_label(part).fill("1")
    await missing.get_by_role("button", name="Save price").click()
    await expect(missing).to_be_hidden()
    await page.get_by_role("button", name="Use for every step").click()

    await expect(page.get_by_role("heading", name="Set up Job Scout")).to_be_hidden()
