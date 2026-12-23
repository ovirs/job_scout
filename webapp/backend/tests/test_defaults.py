"""The default model choice per LLM step: set in Settings, required by the setup gate, and
taken by every run when it is queued."""

from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import pytest
from clipping_helpers import ENVELOPE, PASTED_TEXT, submit_and_extract
from conftest import TEST_KEY, set_up_provider
from test_applications import started_application
from test_cover_letters import cover_letter, generate
from test_evaluations import write_career_profile

from job_scout.llm.fake import OPUS as OPUS_LISTED
from job_scout.llm.fake import SONNET_5_5, FakeLlm, FakeModelLister
from job_scout.llm.interface import ListedModel, ModelChoice

RunTasks = Callable[[], Awaitable[None]]

OPUS = {"provider": "anthropic", "model": "claude-opus-5-5", "effort": None}
OPUS_HIGH = {**OPUS, "effort": "high"}
SONNET_MEDIUM = {"provider": "anthropic", "model": "claude-sonnet-5-5", "effort": "medium"}

GPT = ListedModel(
    provider="openai", id="gpt-5.1", display_name="GPT-5.1", snapshot=False, efforts=("low", "high")
)
GPT_LOW = {"provider": "openai", "model": "gpt-5.1", "effort": "low"}


async def save_defaults(client: httpx.AsyncClient, **choices: dict[str, Any]) -> httpx.Response:
    return await client.put("/api/settings/defaults", json=choices)


async def defaults(client: httpx.AsyncClient) -> dict[str, dict[str, Any]]:
    response = await client.get("/api/settings/defaults")
    assert response.status_code == 200
    return {entry["step"]: entry for entry in response.json()}


async def test_one_choice_saved_for_every_step_is_each_steps_default(
    client_with_provider_only: httpx.AsyncClient,
) -> None:
    client = client_with_provider_only

    saved = await save_defaults(
        client,
        extraction=OPUS_HIGH,
        evaluation=OPUS_HIGH,
        cover_letter=OPUS_HIGH,
        location_search_words=OPUS_HIGH,
    )

    assert saved.status_code == 204
    listed = await defaults(client)
    assert {step: entry["choice"] for step, entry in listed.items()} == {
        "extraction": OPUS_HIGH,
        "evaluation": OPUS_HIGH,
        "cover_letter": OPUS_HIGH,
        "location_search_words": OPUS_HIGH,
    }
    assert {entry["problem"] for entry in listed.values()} == {None}


async def test_saving_one_steps_default_leaves_the_others(
    client: httpx.AsyncClient,
) -> None:
    saved = await save_defaults(client, evaluation=OPUS_HIGH)

    assert saved.status_code == 204
    listed = await defaults(client)
    assert {step: entry["choice"] for step, entry in listed.items()} == {
        "extraction": OPUS,
        "evaluation": OPUS_HIGH,
        "cover_letter": OPUS,
        "location_search_words": OPUS,
    }


async def test_the_app_is_set_up_once_every_step_has_a_default(
    client_with_provider_only: httpx.AsyncClient,
) -> None:
    client = client_with_provider_only
    before = (await client.get("/api/setup")).json()
    listed_before = await defaults(client)
    await save_defaults(client, extraction=OPUS, evaluation=OPUS)
    with_two = (await client.get("/api/setup")).json()

    await save_defaults(client, cover_letter=OPUS, location_search_words=OPUS)

    assert before == {"has_provider": True, "has_defaults": False}
    assert {entry["choice"] for entry in listed_before.values()} == {None}
    assert with_two == {"has_provider": True, "has_defaults": False}
    assert (await client.get("/api/setup")).json() == {"has_provider": True, "has_defaults": True}


async def test_until_every_step_has_a_default_no_llm_run_starts(
    client_with_provider_only: httpx.AsyncClient,
    queued_tasks: Callable[[], Awaitable[list[str]]],
) -> None:
    client = client_with_provider_only
    await save_defaults(client, extraction=OPUS)

    refused = [
        await client.post("/api/clippings", json={"pasted_text": PASTED_TEXT}),
        await client.post("/api/evaluations/rerun-unacted"),
    ]

    assert [response.status_code for response in refused] == [409, 409]
    assert {response.json()["detail"] for response in refused} == {
        "Choose a default model for every step in Settings"
    }
    assert await queued_tasks() == []


async def test_a_default_whose_model_is_not_offered_is_refused(
    client: httpx.AsyncClient,
) -> None:
    await client.put("/api/settings/hidden-models/anthropic/claude-opus-5-5")

    refused = [
        await save_defaults(client, evaluation={**OPUS, "model": "claude-opus-4-1"}),
        await save_defaults(client, evaluation=OPUS),  # hidden
        await save_defaults(client, evaluation={**OPUS, "provider": "openai"}),
    ]

    assert [response.status_code for response in refused] == [422] * 3
    assert (
        refused[0].json()["detail"] == "Anthropic does not offer claude-opus-4-1, or it is hidden"
    )
    assert (
        refused[1].json()["detail"] == "Anthropic does not offer claude-opus-5-5, or it is hidden"
    )
    assert refused[2].json()["detail"] == "There is no API key for OpenAI"
    assert (await defaults(client))["evaluation"]["choice"] == OPUS


async def test_a_default_with_an_effort_the_model_does_not_take_is_refused_and_nothing_is_saved(
    client: httpx.AsyncClient,
) -> None:
    refused = await save_defaults(
        client, extraction=OPUS_HIGH, evaluation={**OPUS, "effort": "minimal"}
    )

    assert refused.status_code == 422
    assert refused.json()["detail"] == "claude-opus-5-5 does not take the effort minimal"
    assert (await defaults(client))["extraction"]["choice"] == OPUS


async def test_a_default_that_can_no_longer_be_used_is_shown_with_why(
    client: httpx.AsyncClient,
) -> None:
    await client.put("/api/settings/hidden-models/anthropic/claude-opus-5-5")
    hidden = await defaults(client)
    await client.delete("/api/settings/hidden-models/anthropic/claude-opus-5-5")
    await client.delete("/api/settings/providers/anthropic/key")

    without_key = await defaults(client)

    assert hidden["evaluation"]["choice"] == OPUS  # kept, to fix in Settings
    assert hidden["evaluation"]["problem"] == (
        "Anthropic does not offer claude-opus-5-5, or it is hidden"
    )
    assert without_key["evaluation"]["problem"] == "There is no API key for Anthropic"


def a_choice(effort: str | None) -> ModelChoice:
    return ModelChoice(provider="anthropic", model="claude-opus-5-5", effort=effort)


async def test_each_steps_runs_call_that_steps_default(
    client: httpx.AsyncClient, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    await write_career_profile(client)
    await save_defaults(
        client,
        extraction={**OPUS, "effort": "low"},
        evaluation={**OPUS, "effort": "high"},
        cover_letter={**OPUS, "effort": "max"},
        location_search_words={**OPUS, "effort": "medium"},
    )

    application = await started_application(client, fake_llm, run_queued_tasks)
    await generate(client, application["id"])
    await client.post(
        "/api/screening-rules/versions", json={"acceptable_locations": [{"location": "remote"}]}
    )
    await run_queued_tasks()

    assert fake_llm.connections == [
        (a_choice("low"), TEST_KEY),  # reading the Clipping
        (a_choice("high"), TEST_KEY),  # the Evaluation queued on confirming it
        (a_choice("max"), TEST_KEY),  # the Cover Letter
        (a_choice("medium"), TEST_KEY),  # the location's search words
    ]
    assert (await cover_letter(client, application["id"]))["draft"]["model"] == "claude-opus-5-5"


async def test_a_run_that_starts_on_its_own_with_an_unusable_default_fails_at_once(
    client: httpx.AsyncClient,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
    queued_tasks: Callable[[], Awaitable[list[str]]],
) -> None:
    await write_career_profile(client)
    clipping = await submit_and_extract(client, run_queued_tasks)
    await client.put("/api/settings/hidden-models/anthropic/claude-opus-5-5")

    # The Evaluation queued on confirming a Clipping starts on its own
    confirmed = await client.post(f"/api/clippings/{clipping['id']}/confirm", json=ENVELOPE)

    assert confirmed.status_code == 201
    assert await queued_tasks() == []  # never retried
    reason = (
        "The default model for this step cannot be used: Anthropic does not offer"
        " claude-opus-5-5, or it is hidden. Choose another in Settings"
    )
    posting = confirmed.json()
    assert posting["evaluation_status"] == "failed"
    assert posting["evaluation_failure"] == {"kind": "missing_input", "reason": reason}
    await run_queued_tasks()
    assert len(fake_llm.connections) == 1  # only the first Clipping's extraction


@pytest.fixture
def lists_sonnet_5_5(fake_lister: FakeModelLister) -> FakeModelLister:
    """The fake lister, with Anthropic offering Claude Sonnet 5.5 beside Claude Opus 5.5."""
    fake_lister.listings["anthropic"] = [OPUS_LISTED, SONNET_5_5]
    return fake_lister


@pytest.mark.usefixtures("lists_sonnet_5_5")
async def test_setting_up_anthropic_makes_sonnet_5_5_at_medium_the_recommended_evaluation_default(
    client_without_provider: httpx.AsyncClient,
) -> None:
    client = client_without_provider

    await set_up_provider(client)

    listed = await defaults(client)
    assert listed["evaluation"]["choice"] == SONNET_MEDIUM
    assert listed["evaluation"]["recommended"] == SONNET_MEDIUM
    assert listed["evaluation"]["problem"] is None
    other_steps = [entry for step, entry in listed.items() if step != "evaluation"]
    assert [(entry["choice"], entry["recommended"]) for entry in other_steps] == [(None, None)] * 3
    # The other steps still need a default before the app is set up
    assert (await client.get("/api/setup")).json() == {"has_provider": True, "has_defaults": False}


@pytest.mark.usefixtures("lists_sonnet_5_5")
async def test_an_evaluation_model_already_chosen_is_kept_when_anthropic_is_set_up(
    client_without_provider: httpx.AsyncClient, fake_lister: FakeModelLister
) -> None:
    client = client_without_provider
    fake_lister.listings["openai"] = [GPT]
    await client.put("/api/settings/providers/openai/key", json={"api_key": "sk-openai-0000000000"})
    await save_defaults(
        client,
        extraction=GPT_LOW,
        evaluation=GPT_LOW,
        cover_letter=GPT_LOW,
        location_search_words=GPT_LOW,
    )

    await set_up_provider(client)
    after_adding = await defaults(client)
    await save_defaults(client, evaluation=OPUS_HIGH)
    await set_up_provider(client)  # the key replaced

    assert after_adding["evaluation"]["choice"] == GPT_LOW
    assert after_adding["evaluation"]["recommended"] == SONNET_MEDIUM
    assert (await defaults(client))["evaluation"]["choice"] == OPUS_HIGH


async def test_nothing_is_recommended_while_sonnet_5_5_is_not_offered(
    client_with_provider_only: httpx.AsyncClient, fake_lister: FakeModelLister
) -> None:
    client = client_with_provider_only
    without_it = await defaults(client)
    fake_lister.listings["anthropic"] = [OPUS_LISTED, SONNET_5_5]
    await client.post("/api/settings/models/refresh")
    await client.put("/api/settings/hidden-models/anthropic/claude-sonnet-5-5")

    hidden = await defaults(client)

    assert without_it["evaluation"]["choice"] is None  # nothing seeded without it
    assert {entry["recommended"] for entry in without_it.values()} == {None}
    assert {entry["recommended"] for entry in hidden.values()} == {None}


@pytest.mark.usefixtures("lists_sonnet_5_5")
async def test_an_evaluation_on_the_recommended_default_calls_sonnet_5_5_at_medium_explicitly(
    client_without_provider: httpx.AsyncClient, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    client = client_without_provider
    await set_up_provider(client)
    await save_defaults(client, extraction=OPUS, cover_letter=OPUS, location_search_words=OPUS)
    await write_career_profile(client)
    clipping = await submit_and_extract(client, run_queued_tasks)

    confirmed = await client.post(f"/api/clippings/{clipping['id']}/confirm", json=ENVELOPE)
    await run_queued_tasks()

    assert confirmed.status_code == 201
    assert fake_llm.connections == [
        (a_choice(None), TEST_KEY),  # reading the Clipping
        (ModelChoice(provider="anthropic", model="claude-sonnet-5-5", effort="medium"), TEST_KEY),
    ]
