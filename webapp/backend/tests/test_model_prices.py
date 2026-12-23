"""Model prices and the cost of each call: a price table ships with the app, and the owner
may put their own price in place of a shipped one or add a missing one. Each call is saved with
its cost at its model's price when it was made. A call the user starts on a model with no price
goes ahead, its cost unknown; automatic work on one waits, until the model has a price."""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
from clipping_helpers import PASTED_TEXT
from test_defaults import OPUS, defaults, save_defaults
from test_llm_usage import call_fields, run_sql, usage
from test_run_order import (
    NEWER,
    NEWEST,
    OLD,
    api,  # noqa: F401  # a fixture
    automatic_evaluation,
    board,
    evaluate,
    evaluated,
    queue_automatic,
    statuses,
)
from test_waits import NO_CREDIT, fifteen_minutes_pass, waiting

from job_scout import migrations, queue
from job_scout.config import Settings
from job_scout.evaluations.tasks import EVALUATION
from job_scout.llm.fake import NO_DEAL_BREAKERS_JUDGED, FakeLlm, FakeModelLister
from job_scout.llm.interface import PROVIDERS, STEPS, ListedModel, ModelChoice, Provider, Usage
from job_scout.llm_runs import domain as llm_runs
from job_scout.model_prices.domain import Prices
from job_scout.model_prices.shipped import SHIPPED
from job_scout.owners import LOCAL_USER_ID
from job_scout.runtime import Runtime
from job_scout.settings.domain import RECOMMENDED, SCREENING_PROVIDER
from job_scout.settings.screening import SCREENING_MODEL

RunTasks = Callable[[], Awaitable[None]]

# A model the app ships a price for, and one of the same Provider it ships none for
PRICED = ListedModel(
    provider="openai", id="gpt-5.1", display_name="GPT-5.1", snapshot=False, efforts=()
)
UNPRICED = ListedModel(
    provider="openai", id="gpt-5", display_name="GPT-5", snapshot=False, efforts=()
)
ON_UNPRICED = {"provider": "openai", "model": "gpt-5", "effort": None}
ON_PRICED = {"provider": "openai", "model": "gpt-5.1", "effort": None}

A_PRICE = {"input": 1, "cache_read": 0.1, "cache_write": 2, "output": 10}
# What the fake LLM's usual call costs at that price, and on Claude Opus 5.5 and GPT-5.1:
# 1,200 tokens in, 3,000 read from the cache, 400 written to it and 500 out
AT_A_PRICE = Decimal("0.0073")
ON_OPUS = Decimal("0.0174")
ON_GPT_5_1 = Decimal("0.007375")


@pytest.fixture
async def openai(client: httpx.AsyncClient, fake_lister: FakeModelLister) -> None:
    """OpenAI set up too, offering a model with a price and one without."""
    fake_lister.listings["openai"] = [PRICED, UNPRICED]
    saved = await client.put("/api/settings/providers/openai/key", json={"api_key": "sk-openai"})
    saved.raise_for_status()


async def save_price(
    client: httpx.AsyncClient, model: str = "gpt-5", provider: str = "openai", **price: Any
) -> httpx.Response:
    return await client.put(
        f"/api/settings/model-prices/{provider}/{model}", json={**A_PRICE, **price}
    )


async def reset_price(
    client: httpx.AsyncClient, model: str, provider: str = "openai"
) -> httpx.Response:
    return await client.delete(f"/api/settings/model-prices/{provider}/{model}")


async def prices(client: httpx.AsyncClient) -> dict[str, dict[str, Any]]:
    """The models Settings lists with their prices, by model."""
    response = await client.get("/api/settings/model-prices")
    assert response.status_code == 200, response.text
    return {entry["model"]: entry for entry in response.json()["prices"]}


async def read_a_clipping(client: httpx.AsyncClient, choice: dict[str, Any] = ON_UNPRICED) -> None:
    """A user-started call of the model chosen."""
    started = await client.post(
        "/api/clippings", json={"pasted_text": PASTED_TEXT, "model_choice": choice}
    )
    assert started.status_code == 201, started.text


async def queue_automatic_on(runtime: Runtime, model: ListedModel, *posting_ids: int) -> None:
    """Queue an automatic Evaluation of each posting on the model."""
    async with runtime.sessions() as session:
        runs = [await automatic_evaluation(session, posting_id) for posting_id in posting_ids]
        for run in runs:
            run.requested = ModelChoice(provider=model.provider, model=model.id, effort=None)
        session.add_all(runs)
        await llm_runs.commit_and_enqueue(
            session, runtime.task_queue, FakeModelLister(), EVALUATION, *runs
        )


def costs(settings: Settings) -> list[Decimal | None]:
    return [cost for (cost,) in call_fields(settings, "cost")]


async def the_look_every_minute(runtime: Runtime, run_queued_tasks: RunTasks) -> None:
    await queue.look_soon(runtime.task_queue, queue.PRICED_WORK_TASK)
    await run_queued_tasks()


# Automatic work on a model with no price


@pytest.mark.usefixtures("openai")
async def test_only_automatic_work_on_the_model_with_no_price_waits_and_its_first_price_resumes_it(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    runtime: Runtime,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
) -> None:
    ids = await board(api, old=OLD, newer=NEWER, newest=NEWEST, by_the_user=OLD)
    await queue_automatic_on(runtime, UNPRICED, ids["old"], ids["newest"])
    await queue_automatic_on(runtime, PRICED, ids["newer"])
    started = await api.post(
        f"/api/job-postings/{ids['by_the_user']}/evaluations", json={"model_choice": ON_UNPRICED}
    )
    assert started.status_code == 201

    await run_queued_tasks()

    # Automatic work on the other model of the same Provider runs, and so does the user's own
    assert evaluated(fake_llm) == ["by_the_user", "newer"]
    assert costs(settings) == [None, ON_GPT_5_1]
    assert await statuses(api, ids["old"]) == await statuses(api, ids["newest"]) == ["waiting"]
    [wait] = await waiting(api)
    assert (wait["reason"], wait["provider"], wait["model"]) == ("no_price", "openai", "gpt-5")
    assert (wait["waiting_postings"], wait["next_try_at"], wait["detail"]) == (2, None, None)
    assert (await api.post(f"/api/waits/{wait['id']}/try-again")).status_code == 409

    assert (await save_price(api)).status_code == 204
    assert costs(settings) == [AT_A_PRICE, ON_GPT_5_1]
    await run_queued_tasks()

    assert evaluated(fake_llm) == ["by_the_user", "newer", "newest", "old"]
    assert await waiting(api) == []
    assert costs(settings) == [AT_A_PRICE, ON_GPT_5_1, AT_A_PRICE, AT_A_PRICE]

    assert (await save_price(api, output=1000)).status_code == 204
    await run_queued_tasks()

    assert costs(settings) == [AT_A_PRICE, ON_GPT_5_1, AT_A_PRICE, AT_A_PRICE]


@pytest.mark.usefixtures("openai")
async def test_a_refusing_provider_is_tried_with_work_on_a_model_that_has_a_price(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    runtime: Runtime,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
) -> None:
    ids = await board(api, priced=OLD, unpriced=NEWEST)
    await queue_automatic_on(runtime, PRICED, ids["priced"])
    fake_llm.evaluation.respond_with(NO_CREDIT)
    await run_queued_tasks()
    fake_llm.evaluation.respond_with(NO_DEAL_BREAKERS_JUDGED)
    await queue_automatic_on(runtime, UNPRICED, ids["unpriced"])

    await fifteen_minutes_pass(settings, runtime)
    await run_queued_tasks()

    assert evaluated(fake_llm) == ["priced", "priced"]
    assert await statuses(api, ids["priced"]) == ["done"]
    assert [wait["reason"] for wait in await waiting(api)] == ["no_price"]


@pytest.mark.usefixtures("openai")
async def test_work_a_refusal_held_before_models_needed_a_price_waits_for_it_once_a_try_is_due(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    runtime: Runtime,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
) -> None:
    ids = await board(api, priced=OLD, unpriced=NEWEST)
    await queue_automatic_on(runtime, PRICED, ids["priced"], ids["unpriced"])
    fake_llm.evaluation.respond_with(NO_CREDIT)
    await run_queued_tasks()
    run_sql(
        settings,
        "UPDATE evaluations SET requested_model = 'gpt-5' WHERE job_posting_id = %(id)s",
        id=ids["unpriced"],
    )
    fake_llm.evaluation.respond_with(NO_DEAL_BREAKERS_JUDGED)

    await fifteen_minutes_pass(settings, runtime)
    await run_queued_tasks()

    assert await statuses(api, ids["priced"]) == ["done"]
    assert await statuses(api, ids["unpriced"]) == ["waiting"]
    [wait] = await waiting(api)
    assert (wait["reason"], wait["waiting_postings"]) == ("no_price", 1)


@pytest.mark.usefixtures("openai")
async def test_a_wait_for_a_price_that_holds_nothing_any_more_is_not_shown(
    api: httpx.AsyncClient,  # noqa: F811
    runtime: Runtime,
    run_queued_tasks: RunTasks,
) -> None:
    ids = await board(api, posting=OLD)
    await queue_automatic_on(runtime, UNPRICED, ids["posting"])
    await run_queued_tasks()
    assert len(await waiting(api)) == 1

    assert (await evaluate(api, ids["posting"])).status_code == 201  # on the default, instead

    assert await waiting(api) == []


@pytest.mark.usefixtures("openai")
async def test_a_wait_left_when_its_model_got_a_price_is_lifted_by_the_next_look(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    runtime: Runtime,
    run_queued_tasks: RunTasks,
) -> None:
    """The app was stopped before the look that follows a price saved, or a new version of it
    ships the price."""
    ids = await board(api, posting=OLD)
    await queue_automatic_on(runtime, UNPRICED, ids["posting"])
    await run_queued_tasks()
    await save_price(api)
    run_sql(settings, "DELETE FROM procrastinate_jobs WHERE status = 'todo'")

    await the_look_every_minute(runtime, run_queued_tasks)

    assert await statuses(api, ids["posting"]) == ["done"]
    assert await waiting(api) == []


# The cost of each call


async def test_a_call_costs_its_tokens_at_its_models_price(
    client: httpx.AsyncClient, settings: Settings, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    await read_a_clipping(client, OPUS)
    await run_queued_tasks()
    fake_llm.manual_entry_extraction.usage = Usage(
        input_tokens=10, cache_read_tokens=0, cache_write_tokens=None, output_tokens=5
    )
    await read_a_clipping(client, OPUS)
    await run_queued_tasks()

    assert costs(settings) == [ON_OPUS, Decimal("0.00014")]
    [row] = (await usage(client))["tokens"]
    assert (row["cost"], row["unknown_cost_calls"]) == (0.01754, 0)


async def test_the_owners_price_replaces_the_shipped_one_until_it_is_reset_and_saved_costs_stay(
    client: httpx.AsyncClient, settings: Settings, run_queued_tasks: RunTasks
) -> None:
    async def call() -> None:
        await read_a_clipping(client, OPUS)
        await run_queued_tasks()

    await call()
    assert (await save_price(client, OPUS["model"] or "", "anthropic")).status_code == 204
    overridden = (await prices(client))["claude-opus-5-5"]
    await call()
    assert (await reset_price(client, OPUS["model"] or "", "anthropic")).status_code == 204
    after = (await prices(client))["claude-opus-5-5"]
    await call()

    shipped = {"input": 4, "cache_read": 0.2, "cache_write": 5, "output": 20}
    assert (overridden["price"], overridden["own"]) == (A_PRICE, True)
    assert overridden["reset_to"] == shipped
    assert (after["price"], after["own"], after["reset_to"]) == (shipped, False, None)
    assert costs(settings) == [ON_OPUS, AT_A_PRICE, ON_OPUS]


@pytest.mark.usefixtures("openai")
async def test_an_unknown_cost_is_not_zero_and_a_price_of_zero_is_a_known_one(
    client: httpx.AsyncClient, run_queued_tasks: RunTasks
) -> None:
    await read_a_clipping(client)
    await run_queued_tasks()
    [unknown] = (await usage(client))["tokens"]

    await save_price(client, input=0, cache_read=0, cache_write=0, output=0)
    [free] = (await usage(client))["tokens"]

    assert (unknown["cost"], unknown["unknown_cost_calls"]) == (None, 1)
    assert (free["cost"], free["unknown_cost_calls"]) == (0, 0)


@pytest.mark.usefixtures("openai")
async def test_a_first_price_saved_while_a_call_is_under_way_counts_for_it(
    client: httpx.AsyncClient, settings: Settings, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    async def a_price_is_saved_then_changed(_: object) -> None:
        assert (await save_price(client)).status_code == 204
        assert (await save_price(client, output=1000)).status_code == 204

    fake_llm.manual_entry_extraction.while_answering(a_price_is_saved_then_changed)
    await read_a_clipping(client)
    await run_queued_tasks()

    assert costs(settings) == [AT_A_PRICE]


async def test_a_price_changed_while_a_call_is_under_way_counts_for_the_next_one(
    client: httpx.AsyncClient, settings: Settings, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    async def the_price_changes(_: object) -> None:
        assert (await save_price(client, "claude-opus-5-5", "anthropic")).status_code == 204

    fake_llm.manual_entry_extraction.while_answering(the_price_changes)
    for _ in range(2):
        await read_a_clipping(client, OPUS)
        await run_queued_tasks()

    assert costs(settings) == [ON_OPUS, AT_A_PRICE]


async def test_a_price_saved_before_earlier_calls_are_priced_leaves_them_the_shipped_one(
    client: httpx.AsyncClient, settings: Settings, runtime: Runtime, run_queued_tasks: RunTasks
) -> None:
    await read_a_clipping(client, OPUS)
    await run_queued_tasks()
    migrations.downgrade(settings.database_url, "0035")
    migrations.upgrade(settings.database_url)

    assert (await save_price(client, "claude-opus-5-5", "anthropic")).status_code == 204
    await the_look_every_minute(runtime, run_queued_tasks)

    assert costs(settings) == [ON_OPUS]


@pytest.mark.usefixtures("openai")
async def test_undoing_the_migration_frees_the_runs_held_for_a_price(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    runtime: Runtime,
    run_queued_tasks: RunTasks,
) -> None:
    ids = await board(api, posting=OLD)
    await queue_automatic_on(runtime, UNPRICED, ids["posting"])
    await run_queued_tasks()

    migrations.downgrade(settings.database_url, "0035")
    migrations.upgrade(settings.database_url)

    assert await statuses(api, ids["posting"]) == ["queued"]
    assert await waiting(api) == []


async def test_calls_from_before_costs_were_kept_are_priced_by_the_shipped_table_once(
    client: httpx.AsyncClient,
    settings: Settings,
    runtime: Runtime,
    run_queued_tasks: RunTasks,
) -> None:
    for _ in range(4):
        await read_a_clipping(client, OPUS)
    await run_queued_tasks()
    # A dated release goes by its model's price; a price goes by when the call was made
    in_2027 = datetime(2027, 1, 1, tzinfo=UTC)
    for call_id, provider, model, called_at in (
        (2, "openai", "gpt-5.1-2025-11-13", in_2027),
        (3, "google", "gemini-3.8-flash", in_2027 - timedelta(seconds=1)),
        (4, "openai", "gpt-5", in_2027),
    ):
        run_sql(
            settings,
            "UPDATE llm_calls SET provider = %(provider)s, model = %(model)s,"
            " called_at = %(called_at)s WHERE id = %(id)s",
            id=call_id,
            provider=provider,
            model=model,
            called_at=called_at,
        )
    run_sql(
        settings,
        "INSERT INTO llm_calls (owner_id, provider, model, requested_model, step, called_at,"
        " outcome, automatic, first_run, input_tokens, cache_read_tokens, output_tokens)"
        " VALUES (%(owner)s, 'google', 'gemini-3.8-flash', '', 'extraction', %(at)s, 'ok', false,"
        " false, 1000000, 0, 0)",
        owner=LOCAL_USER_ID,
        at=in_2027,
    )
    migrations.downgrade(settings.database_url, "0035")
    migrations.upgrade(settings.database_url)
    assert costs(settings) == [None] * 5

    await the_look_every_minute(runtime, run_queued_tasks)

    gemini_at_half_price = Decimal("0.0033")
    assert costs(settings) == [ON_OPUS, ON_GPT_5_1, gemini_at_half_price, None, Decimal("1.50")]


# Which model may be a default


@pytest.mark.usefixtures("openai")
async def test_a_model_with_no_price_is_refused_as_the_default_of_a_step_that_runs_automatically(
    client: httpx.AsyncClient,
) -> None:
    refused = [
        await save_defaults(client, extraction=ON_UNPRICED),
        await save_defaults(client, cover_letter=ON_PRICED, evaluation=ON_UNPRICED),
    ]
    only_the_user_starts = await save_defaults(
        client, cover_letter=ON_UNPRICED, location_search_words=ON_UNPRICED
    )
    before = await defaults(client)
    await save_price(client)
    accepted = await save_defaults(client, extraction=ON_UNPRICED, evaluation=ON_UNPRICED)

    assert [response.status_code for response in refused] == [422, 422]
    assert refused[1].json()["detail"] == (
        "gpt-5 has no price. Evaluating a Job Posting also runs automatically, and automatic"
        " work never calls a model whose cost is unknown. Add its price first, or choose"
        " another model"
    )
    assert only_the_user_starts.status_code == 204
    assert {step: entry["choice"] for step, entry in before.items()} == {
        "extraction": OPUS,
        "evaluation": OPUS,
        "cover_letter": ON_UNPRICED,
        "location_search_words": ON_UNPRICED,
    }
    assert {entry["unpriced"] for entry in before.values()} == {False}
    assert accepted.status_code == 204


@pytest.mark.usefixtures("openai")
async def test_automatic_work_waits_on_a_default_chosen_before_it_needed_a_price(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    runtime: Runtime,
    fake_llm: FakeLlm,
    fake_lister: FakeModelLister,
    run_queued_tasks: RunTasks,
) -> None:
    run_sql(
        settings,
        "UPDATE step_defaults SET provider = 'openai', model_id = 'gpt-5'"
        " WHERE step = 'evaluation'",
    )
    ids = await board(api, automatic=NEWEST, by_the_user=OLD)

    before = (await defaults(api))["evaluation"]
    await queue_automatic(runtime, ids["automatic"])
    assert (await evaluate(api, ids["by_the_user"])).status_code == 201
    await run_queued_tasks()

    assert (before["choice"], before["unpriced"], before["problem"]) == (ON_UNPRICED, True, None)
    assert evaluated(fake_llm) == ["by_the_user"]
    assert await statuses(api, ids["automatic"]) == ["waiting"]
    # Another step's default is still changed without giving this one a price
    assert (await save_defaults(api, cover_letter=OPUS)).status_code == 204

    await save_price(api)
    await run_queued_tasks()

    assert (await defaults(api))["evaluation"]["unpriced"] is False
    assert await statuses(api, ids["automatic"]) == ["done"]


# The prices Settings lists


@pytest.mark.usefixtures("openai")
async def test_every_model_offered_or_missing_a_price_is_listed_those_with_none_first(
    client: httpx.AsyncClient,
) -> None:
    response = (await client.get("/api/settings/model-prices")).json()

    listed = [entry for entry in response["prices"] if entry["provider"] == "openai"]
    assert listed[0] == {
        "provider": "openai",
        "model": "gpt-5",
        "price": None,
        "own": False,
        "reset_to": None,
        "next": None,
    }
    assert all(entry["price"] for entry in listed[1:])
    assert {source["provider"] for source in response["sources"]} == set(PROVIDERS)
    assert response["checked_on"] >= "2026-12-23"


async def test_a_change_of_price_a_provider_announced_is_listed_and_applied_from_its_date(
    client: httpx.AsyncClient,
) -> None:
    neon = SHIPPED["google", "gemini-4-neon"]
    changes_at = neon[1].starts_at
    assert changes_at is not None
    shipped = Prices({})

    before = shipped.at("google", "gemini-4-neon", changes_at - timedelta(seconds=1))
    after = shipped.at("google", "gemini-4-neon", changes_at)
    listed = (await prices(client))["gemini-4-neon"]

    assert before is not None and after is not None
    assert (before.cache_write, after.cache_write) == (Decimal("3"), Decimal("3.75"))
    if datetime.now(UTC) < changes_at:
        assert listed["next"]["price"]["cache_write"] == 3.75
        assert listed["price"]["cache_write"] == 3
    else:
        assert (listed["next"], listed["price"]["cache_write"]) == (None, 3.75)


@pytest.mark.usefixtures("openai")
async def test_a_price_is_refused_when_it_is_not_one_or_its_model_is_not_known(
    client: httpx.AsyncClient,
) -> None:
    refused = [
        await save_price(client, output=-1),
        await save_price(client, output="NaN"),
        await save_price(client, output="Infinity"),
        await save_price(client, output=None),
        await client.put("/api/settings/model-prices/openai/gpt-5", json={"input": 1}),
    ]
    mistyped = await save_price(client, "gpt5")

    assert [response.status_code for response in refused] == [422] * 5
    assert mistyped.status_code == 404
    assert (await prices(client))["gpt-5"]["price"] is None


@pytest.mark.usefixtures("openai")
async def test_the_only_price_of_a_model_can_be_changed_but_not_taken_away(
    client: httpx.AsyncClient,
) -> None:
    await save_price(client)

    refused = await reset_price(client, "gpt-5")
    unchanged = await reset_price(client, "gpt-5.1")  # it has no price of the owner's

    assert refused.status_code == 409
    assert refused.json()["detail"] == "This model has no shipped price to go back to"
    assert unchanged.status_code == 204
    listed = await prices(client)
    assert (listed["gpt-5"]["price"], listed["gpt-5"]["reset_to"]) == (A_PRICE, None)
    assert listed["gpt-5.1"]["price"]["output"] == 10


# The shipped table


def test_the_table_ships_a_price_for_what_the_app_chooses_by_itself() -> None:
    shipped = Prices({})

    assert shipped.priced(SCREENING_PROVIDER, SCREENING_MODEL)
    assert all(shipped.priced(choice.provider, choice.model) for choice in RECOMMENDED.values())
    assert set(RECOMMENDED) <= set(STEPS)
    assert {provider for provider, _ in SHIPPED} == set(PROVIDERS)


def test_every_shipped_price_is_in_order_and_never_dearer_to_read_from_the_cache() -> None:
    for schedule in SHIPPED.values():
        assert schedule[0].starts_at is None
        starts = [dated.starts_at for dated in schedule[1:] if dated.starts_at]
        assert len(starts) == len(schedule) - 1
        assert starts == sorted(starts)
        for dated in schedule:
            assert Decimal(0) < dated.price.cache_read <= dated.price.input
            assert dated.price.input <= dated.price.cache_write


@pytest.mark.parametrize(
    ("provider", "release", "model"),
    [
        ("anthropic", "claude-haiku-4-5-20251001", "claude-haiku-4-5"),
        ("openai", "gpt-5.1-2025-11-13", "gpt-5.1"),
        ("google", "gemini-3.1-flash-lite-001", "gemini-3.1-flash-lite"),
        ("google", "gemini-3.1-flash-lite-09-2026", "gemini-3.1-flash-lite"),
    ],
)
def test_a_release_pinned_by_its_date_or_version_costs_what_its_model_does(
    provider: Provider, release: str, model: str
) -> None:
    prices = Prices({})
    now = datetime.now(UTC)

    assert prices.at(provider, release, now) is not None
    assert prices.at(provider, release, now) == prices.at(provider, model, now)
