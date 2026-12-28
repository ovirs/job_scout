"""Screening in the browser: the banner while pulled postings wait for a Google key, the
backlog in Settings, what the Google key's form says is sent, the Screened out list with its
Evaluate anyway, the tier the Google key is on, and tuning in Settings: the thresholds with
their preview and confirmation, and the model. The API tests cover the behaviour."""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import pytest
from board_helpers import ingested, pulled
from playwright.async_api import APIResponse, Page, Route, expect
from settings_helpers import section_entry
from test_etl_api import report_adapters
from test_evaluations import write_career_profile
from test_screening import (
    BACKEND,
    DATA,
    PLATFORM,
    STAFF,
    add_google_key,
    by_title,
    noul,
    rules,
    set_paid_tier,
)
from test_screening_rules import title
from test_watchlist import WAVE_1, watched

from job_scout.llm.decisions import ChoiceAnswer
from job_scout.llm.fake import FakeLlm

pytestmark = pytest.mark.browser

PLATFORM_ENGINEER = "Platform Engineer"


async def test_without_a_google_key_the_banner_and_settings_say_postings_wait_unscreened(
    page: Page, api_url: str, client: httpx.AsyncClient
) -> None:
    await report_adapters(client, *WAVE_1)
    await watched(client, "https://jobs.lever.co/acme")
    await rules(client)
    await ingested(client, pulled("p1"), pulled("p2"))

    await page.goto("/#/settings/screen")

    banner = page.get_by_role("status", name="Screening cannot run")
    await expect(banner).to_contain_text("Postings are not screened without a Google key")
    await expect(banner).to_contain_text("2 postings wait.")
    screening = page.get_by_role("group", name="Waiting to be screened")
    await expect(screening).to_contain_text("2 (2 never screened yet)")
    await expect(page.get_by_role("combobox", name="Screening model")).to_have_value(
        "gemini-decision-2"
    )
    await banner.get_by_role("link", name="Add a Google key").click()
    google = page.get_by_role("listitem", name="Google")
    await expect(google).to_contain_text(
        "never your Career Profile, Preferences, Deal Breakers or Writing Guide"
    )

    await add_google_key(client)
    await page.reload()

    await expect(page.get_by_role("heading", name="Accounts")).to_be_visible()
    await expect(banner).to_be_hidden()


async def test_the_google_keys_tier_is_set_under_accounts_and_shown_by_the_backlog(
    page: Page, client: httpx.AsyncClient
) -> None:
    await page.goto("/#/settings/accounts")
    google = page.get_by_role("listitem", name="Google")
    paid = google.get_by_role("checkbox", name="This key is on Google's paid tier")
    await expect(google).to_contain_text("No key")
    await expect(paid).to_have_count(0)  # without a key there is nothing to say

    await add_google_key(client)
    await page.goto("/#/settings/screen")
    waiting = page.get_by_role("group", name="Waiting to be screened")
    await expect(waiting).to_contain_text("Paced for Google's free tier")
    await waiting.get_by_role("link", name="Change it in Accounts").click()
    await page.reload()
    await expect(paid).not_to_be_checked()
    await expect(paid).to_have_accessible_description(
        "Ticked, Screening and Discovery's board checks run faster, and their cost counts at the"
        " model's price. Unticked, they keep to the free tier's limits and count as $0. This does"
        " not change your plan with Google: ticked on a free key, Google refuses calls over its"
        " limits and work is delayed."
    )
    others = page.get_by_role("checkbox", name="This key is on Google's paid tier")
    await expect(others).to_have_count(1)  # Google's alone, though Anthropic has a key

    async def fail(route: Route) -> None:
        await route.fulfill(status=500, body="")

    await page.route("**/api/settings/providers/google/paid-tier", fail)
    await paid.click()
    await expect(google.get_by_role("alert")).to_have_text("Could not save the tier. Try again.")
    await expect(paid).not_to_be_checked()
    await expect(paid).to_be_enabled()

    await page.unroute("**/api/settings/providers/google/paid-tier")
    await paid.click()
    await expect(paid).to_be_checked()
    await expect(paid).to_be_enabled()
    await expect(google.get_by_role("alert")).to_have_count(0)
    await section_entry(page, "Screen").click()
    await expect(waiting).to_contain_text("Paced for Google's paid tier")
    await section_entry(page, "Accounts").click()
    await page.reload()
    await expect(paid).to_be_checked()


async def test_a_screened_out_posting_is_listed_with_its_scores_and_evaluated_anyway(
    page: Page,
    client: httpx.AsyncClient,
    fake_llm: FakeLlm,
    run_queued_tasks: Callable[[], Awaitable[None]],
) -> None:
    await write_career_profile(client)
    await report_adapters(client, *WAVE_1)
    await watched(client, "https://jobs.lever.co/acme")
    await add_google_key(client)
    await rules(client, [title(DATA, focuses=[BACKEND, PLATFORM])])
    answers: dict[str, dict[str, Any]] = {
        "Pastry Chef": {"title": noul(0.1)},
        "Platform Engineer": {"focus_1": noul(0.05), "focus_2": noul(0.1)},
    }
    fake_llm.decisions.decide_with(by_title(answers))
    await ingested(
        client,
        pulled("in"),
        pulled("chef", title="Pastry Chef"),
        pulled("pe", title=PLATFORM_ENGINEER),
    )
    await run_queued_tasks()
    # The evaluated posting screens out under tightened Screening Rules
    answers[DATA] = {"location": noul(0.2)}
    await rules(client, [title(DATA, focuses=[BACKEND, PLATFORM]), title(STAFF)])
    await run_queued_tasks()

    await page.goto("/#/")
    await page.get_by_role("tab", name="Screened out").click()

    rows = page.locator("ul.rows > li")
    evaluated = rows.filter(has_text=DATA)
    await expect(evaluated).to_contain_text("Location 0.20, needs 0.40")
    await expect(evaluated).to_contain_text("Score")  # its earlier Evaluation, still shown
    await expect(evaluated.get_by_role("button", name="Evaluate anyway")).to_be_visible()
    platform = rows.filter(has_text=PLATFORM_ENGINEER)
    await expect(platform).to_contain_text("Title 0.90")
    await expect(platform).to_contain_text("Location 0.90")
    await expect(platform).to_contain_text(f"Focus: {BACKEND['centres_on']} 0.05, needs 0.20")
    await expect(platform).to_contain_text(f"Focus: {PLATFORM['centres_on']} 0.10, needs 0.20")
    chef = rows.filter(has_text="Pastry Chef")
    await expect(chef).to_contain_text("Title 0.10, needs 0.50")

    await page.get_by_label("Failing").select_option("location")
    await expect(chef).to_be_hidden()
    await expect(evaluated).to_be_visible()
    await page.get_by_label("Failing").select_option("title")
    await expect(evaluated).to_be_hidden()
    await chef.get_by_role("button", name="Evaluate anyway").click()
    await expect(page.get_by_text("No open posting screened out.")).to_be_visible()

    await run_queued_tasks()
    await page.get_by_role("tab", name="Inbox").click()
    await expect(page.get_by_role("link", name="Pastry Chef")).to_be_visible()


async def test_a_posting_screened_out_for_want_of_a_description_says_so(
    page: Page,
    client: httpx.AsyncClient,
    fake_llm: FakeLlm,
    run_queued_tasks: Callable[[], Awaitable[None]],
) -> None:
    await report_adapters(client, *WAVE_1)
    await watched(client, "https://jobs.lever.co/acme")
    await add_google_key(client)
    await rules(client, [title(DATA, focuses=[BACKEND])])
    fake_llm.decisions.decide_with(
        by_title({"Pastry Chef": {"title": noul(0.1)}, PLATFORM_ENGINEER: {"focus_1": noul(0.05)}})
    )
    others = [
        pulled("chef", title="Pastry Chef", description=""),
        pulled("pe", title=PLATFORM_ENGINEER),
    ]
    await ingested(client, pulled("thin", description=""), *others)
    await run_queued_tasks()

    await page.goto("/#/")
    await page.get_by_role("tab", name="Screened out").click()

    rows = page.locator("ul.rows > li")
    hint = "No description yet to check a Focus against."
    await expect(rows).to_have_count(3)
    await expect(rows.filter(has_text=hint)).to_have_count(1)
    thin = rows.filter(has_text=DATA)
    await expect(thin).to_contain_text(hint)

    # Its description comes, and it is not screened again yet
    await ingested(client, pulled("thin"), *others)
    await page.reload()
    await page.get_by_role("tab", name="Screened out").click()
    await expect(thin).to_contain_text("Title 0.90")
    await expect(thin).not_to_contain_text(hint)


NEAR = "Near miss with a Focus"
UNFOCUSED = "Near miss without a Focus"


async def tuned(
    client: httpx.AsyncClient, fake_llm: FakeLlm, run_queued_tasks: Callable[[], Awaitable[None]]
) -> None:
    """Two postings screened out on a title of 0.45, one of which would need a Focus check to
    screen in, and one that screened in on a title of 0.90."""
    await write_career_profile(client)
    await report_adapters(client, *WAVE_1)
    await watched(client, "https://jobs.lever.co/acme")
    await add_google_key(client)
    await rules(client, [title(DATA, focuses=[BACKEND]), title(STAFF)])
    on_staff = ChoiceAnswer(choice="target_2", probabilities={"target_2": 1.0})
    fake_llm.decisions.decide_with(
        by_title(
            {
                NEAR: {"title": noul(0.45), "focus_1": noul(0.8)},
                UNFOCUSED: {"title": noul(0.45), "target_title": on_staff},
            }
        )
    )
    await ingested(client, pulled("n", title=NEAR), pulled("u", title=UNFOCUSED), pulled("in"))
    await run_queued_tasks()
    fake_llm.decisions.calls.clear()


async def saved_thresholds(client: httpx.AsyncClient) -> dict[str, float]:
    found: dict[str, float] = (await client.get("/api/screening")).json()["posting_thresholds"]
    return found


async def test_new_thresholds_are_previewed_and_their_focus_checks_confirmed_before_saving(
    page: Page,
    client: httpx.AsyncClient,
    fake_llm: FakeLlm,
    run_queued_tasks: Callable[[], Awaitable[None]],
) -> None:
    await tuned(client, fake_llm, run_queued_tasks)
    before = await saved_thresholds(client)
    await page.goto("/#/settings/screen")
    await page.get_by_text("Advanced").click()
    form = page.get_by_role("form", name="Posting Screening")
    preview = form.get_by_role("status", name="What saving would do")
    save = form.get_by_role("button", name="Save", exact=True)
    await expect(save).to_be_disabled()

    # Raised, the scores stored settle it, none of them screening in
    await form.get_by_label("Title").fill("0.95")
    await expect(preview).to_contain_text("0 will screen in immediately.")
    await expect(preview).to_contain_text("1 will screen out.")

    await form.get_by_label("Title").fill("0.4")
    await expect(preview).to_contain_text(
        "2 more postings pass title and location. 1 will screen in immediately. "
        "1 needs a Focus check. 0 will screen out."
    )
    await save.click()
    ask = form.get_by_role("group", name="Confirm the Focus checks")
    await expect(ask).to_contain_text("That costs nothing.")  # on Google's free tier
    await ask.get_by_role("button", name="Cancel").click()

    await expect(ask).to_be_hidden()
    await run_queued_tasks()
    assert await saved_thresholds(client) == before
    assert fake_llm.decisions.calls == []

    await set_paid_tier(client)
    await save.click()
    await expect(ask).to_contain_text("That costs less than $0.0001.")
    await ask.get_by_role("button", name="Save and screen 1 posting").click()
    await expect(form.get_by_text("Saved", exact=True)).to_be_visible()
    await expect(preview).to_be_hidden()
    assert await saved_thresholds(client) == {**before, "title": 0.4}
    await page.goto("/#/")
    await page.get_by_role("tab", name="Screened out").click()
    waiting = page.locator("ul.rows > li").filter(has_text=NEAR)
    await expect(waiting).to_contain_text("Waiting for a Focus check")

    await run_queued_tasks()
    assert [set(call.questions) for call in fake_llm.decisions.calls] == [{"focus_1"}]
    await page.reload()
    await page.get_by_role("tab", name="Inbox").click()
    await expect(page.get_by_role("link", name=NEAR)).to_be_visible()
    await expect(page.get_by_role("link", name=UNFOCUSED)).to_be_visible()


async def test_nothing_typed_while_the_save_looks_afresh_is_saved_unseen(
    page: Page,
    client: httpx.AsyncClient,
    fake_llm: FakeLlm,
    run_queued_tasks: Callable[[], Awaitable[None]],
) -> None:
    await tuned(client, fake_llm, run_queued_tasks)
    await page.goto("/#/settings/screen")
    await page.get_by_text("Advanced").click()
    form = page.get_by_role("form", name="Posting Screening")
    await form.get_by_label("Title").fill("0.4")
    await expect(form.get_by_role("status", name="What saving would do")).to_be_visible()
    held: asyncio.Queue[Route] = asyncio.Queue()
    await page.route("**/api/screening/thresholds-preview", held.put)
    await form.get_by_role("button", name="Save", exact=True).click()
    look = await held.get()
    focus = form.get_by_role("spinbutton", name="Focus")
    await expect(focus).to_be_disabled()
    await look.continue_()
    await page.unroute("**/api/screening/thresholds-preview")

    confirm = form.get_by_role("button", name="Save and screen 1 posting")
    await expect(confirm).to_be_visible()
    await focus.fill("")  # an edit after it asks takes the question back
    await expect(confirm).to_be_hidden()
    await expect(form.get_by_role("button", name="Save", exact=True)).to_be_disabled()
    assert (await saved_thresholds(client))["title"] == 0.5


async def test_thresholds_saved_in_another_tab_take_the_question_back(
    page: Page,
    client: httpx.AsyncClient,
    fake_llm: FakeLlm,
    run_queued_tasks: Callable[[], Awaitable[None]],
) -> None:
    await tuned(client, fake_llm, run_queued_tasks)
    await page.goto("/#/settings/screen")
    await page.get_by_text("Advanced").click()
    form = page.get_by_role("form", name="Posting Screening")
    await form.get_by_label("Title").fill("0.4")
    await form.get_by_role("button", name="Save", exact=True).click()
    confirm = form.get_by_role("button", name="Save and screen 1 posting")
    await expect(confirm).to_be_visible()
    elsewhere = {"title": 0.5, "location": 0.4, "focus": 0.99, "model": "gemini-decision-2"}
    response = await client.put("/api/screening/posting-thresholds", json=elsewhere)
    assert response.status_code == 204, response.text

    # Coming back to this tab refreshes what is saved
    await page.evaluate("window.dispatchEvent(new Event('visibilitychange'))")

    await expect(form.get_by_role("spinbutton", name="Focus")).to_have_value("0.99")
    await expect(confirm).to_be_hidden()
    await form.get_by_role("button", name="Save", exact=True).click()
    await confirm.click()
    await expect(form.get_by_text("Saved", exact=True)).to_be_visible()
    assert await saved_thresholds(client) == {"title": 0.4, "location": 0.4, "focus": 0.99}


async def test_a_tier_changed_in_another_tab_takes_the_question_and_its_cost_back(
    page: Page,
    client: httpx.AsyncClient,
    fake_llm: FakeLlm,
    run_queued_tasks: Callable[[], Awaitable[None]],
) -> None:
    await tuned(client, fake_llm, run_queued_tasks)
    before = await saved_thresholds(client)
    await page.goto("/#/settings/screen")
    await page.get_by_text("Advanced").click()
    form = page.get_by_role("form", name="Posting Screening")
    save = form.get_by_role("button", name="Save", exact=True)
    ask = form.get_by_role("group", name="Confirm the Focus checks")
    waiting = page.get_by_role("group", name="Waiting to be screened")
    await form.get_by_label("Title").fill("0.4")
    await save.click()
    tiers = [
        (True, "paid", "That costs less than $0.0001."),
        (False, "free", "That costs nothing."),
    ]
    await expect(ask).to_contain_text("That costs nothing.")
    for paid_tier, name, cost in tiers:
        await set_paid_tier(client, paid_tier)

        # Coming back to this tab refreshes what is saved
        await page.evaluate("window.dispatchEvent(new Event('visibilitychange'))")

        await expect(waiting).to_contain_text(f"Paced for Google's {name} tier.")
        await expect(ask).to_be_hidden()
        await expect(form.get_by_label("Title")).to_have_value("0.4")
        assert await saved_thresholds(client) == before
        await save.click()
        await expect(ask).to_contain_text(cost)
    await ask.get_by_role("button", name="Save and screen 1 posting").click()
    await expect(form.get_by_text("Saved", exact=True)).to_be_visible()
    assert await saved_thresholds(client) == {**before, "title": 0.4}


async def test_a_look_from_before_the_tier_changed_is_not_what_a_save_asks_with(
    page: Page,
    client: httpx.AsyncClient,
    fake_llm: FakeLlm,
    run_queued_tasks: Callable[[], Awaitable[None]],
) -> None:
    await tuned(client, fake_llm, run_queued_tasks)
    await page.goto("/#/settings/screen")
    await page.get_by_text("Advanced").click()
    form = page.get_by_role("form", name="Posting Screening")
    save = form.get_by_role("button", name="Save", exact=True)
    ask = form.get_by_role("group", name="Confirm the Focus checks")
    waiting = page.get_by_role("group", name="Waiting to be screened")
    await form.get_by_label("Title").fill("0.4")
    await save.click()
    await expect(ask).to_contain_text("That costs nothing.")

    # The next look is worked out on the free tier, and its answer is slow to arrive
    looked: asyncio.Queue[tuple[Route, APIResponse]] = asyncio.Queue()

    async def hold(route: Route) -> None:
        await looked.put((route, await route.fetch()))

    await page.route("**/api/screening/thresholds-preview", hold, times=1)
    await page.evaluate("window.dispatchEvent(new Event('visibilitychange'))")
    route, on_free = await looked.get()
    await set_paid_tier(client)
    await page.evaluate("window.dispatchEvent(new Event('visibilitychange'))")
    await expect(waiting).to_contain_text("Paced for Google's paid tier.")
    await expect(ask).to_be_hidden()
    await save.click()
    await route.fulfill(response=on_free)

    await expect(ask).to_contain_text("That costs less than $0.0001.")
    await expect(ask.get_by_role("button", name="Save and screen 1 posting")).to_be_enabled()


async def test_a_save_that_would_check_more_than_was_shown_asks_again(
    page: Page,
    client: httpx.AsyncClient,
    fake_llm: FakeLlm,
    run_queued_tasks: Callable[[], Awaitable[None]],
) -> None:
    await tuned(client, fake_llm, run_queued_tasks)
    await page.goto("/#/settings/screen")
    await page.get_by_text("Advanced").click()
    form = page.get_by_role("form", name="Posting Screening")
    await form.get_by_label("Title").fill("0.4")
    await form.get_by_role("button", name="Save", exact=True).click()
    confirm = form.get_by_role("button", name="Save and screen 1 posting")
    await expect(confirm).to_be_visible()
    fake_llm.decisions.decide_with(by_title({"Another": {"title": noul(0.45)}}))
    await ingested(
        client,
        pulled("n", title=NEAR),
        pulled("u", title=UNFOCUSED),
        pulled("in"),
        pulled("another", title="Another"),
    )
    await run_queued_tasks()

    await confirm.click()

    await expect(form.get_by_role("alert")).to_contain_text("Not saved")
    assert (await saved_thresholds(client))["title"] == 0.5
    await form.get_by_role("button", name="Save and screen 2 postings").click()
    await expect(form.get_by_text("Saved", exact=True)).to_be_visible()
    assert (await saved_thresholds(client))["title"] == 0.4


async def test_discovery_thresholds_save_at_once_and_switching_the_model_resets_all_five(
    page: Page,
    client: httpx.AsyncClient,
    fake_llm: FakeLlm,
    run_queued_tasks: Callable[[], Awaitable[None]],
) -> None:
    await tuned(client, fake_llm, run_queued_tasks)
    await page.goto("/#/settings/discover")
    await page.get_by_text("Advanced").click()
    discovery = page.get_by_role("form", name="Discovery filtering")
    await expect(discovery).to_contain_text("only to boards checked from then on")
    await discovery.get_by_label("Aggregator").fill("0.6")
    await discovery.get_by_role("button", name="Save").click()
    await expect(discovery.get_by_text("Saved", exact=True)).to_be_visible()
    status = (await client.get("/api/screening")).json()
    assert status["discovery_thresholds"] == {"aggregator": 0.6, "it_services": 0.7}
    assert status["waiting"] == 0

    await section_entry(page, "Screen").click()
    model = page.get_by_role("form", name="Screening model")
    await model.get_by_role("combobox").select_option("gemini-decision-1")
    await model.get_by_role("button", name="Switch model").click()

    waiting = page.get_by_role("group", name="Waiting to be screened")
    await expect(waiting).to_contain_text("3")
    await page.get_by_text("Advanced").click()
    posting = page.get_by_role("form", name="Posting Screening")
    await expect(posting.get_by_label("Title")).to_have_value("0.3")
    await expect(posting.get_by_label("Focus")).to_have_value("0.1")
    await section_entry(page, "Discover").click()
    await page.get_by_text("Advanced").click()
    await expect(discovery.get_by_label("Aggregator")).to_have_value("0.4")
