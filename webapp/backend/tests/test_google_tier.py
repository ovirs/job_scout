"""Whether the Google key is on Google's free or paid tier, as the owner says: how it is saved,
and what it changes of the Decisions calls of Screening and the board checks, their pace and
their cost; through the webapp's HTTP API and the worker against a real Postgres. The pacing is
tested with Google's real adapter, answered by a canned Google, on a clock that moves when told."""

import json
from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import Any

import httpx
import httpx2
import pytest
from board_helpers import board_postings, ingested, pulled
from clipping_helpers import PASTED_TEXT
from test_board_checks import (
    Pull,
    found,
    pull,  # noqa: F401  # a fixture
)
from test_costs import spent
from test_first_run_budget import budget_of
from test_gemini_decisions import Clock, error
from test_llm_usage import calls, run_sql
from test_provider_caps import capped, in_a_first_run
from test_screening import (
    BACKEND,
    STAFF,
    add_google_key,
    api,  # noqa: F401  # a fixture
    decisions_calls,
    noul,
    rules,
    screen_now,
    screening,
    set_paid_tier,
)
from test_screening_rules import title
from test_settings import providers, save_key

from job_scout.config import Settings
from job_scout.llm.decisions import DecisionRequest
from job_scout.llm.fake import FakeDecisions, FakeLlm, FakeModelLister
from job_scout.llm.gemini_adapter import GeminiLlm
from job_scout.llm.gemini_decisions import Pacer
from job_scout.llm.interface import Failure, ListedModel, Llm, ModelChoice

RunTasks = Callable[[], Awaitable[None]]

TIER = "/api/settings/providers/{}/paid-tier"
A_CALL = Decimal("0.00004")  # the fake's 400 tokens, at the shipped 10 cents per million


@pytest.fixture
def fake_decisions(fake_llm: FakeLlm) -> FakeDecisions:
    return fake_llm.decisions


async def tier(client: httpx.AsyncClient) -> bool | None:
    """The tier Settings shows for the Google key."""
    paid: bool | None = (await providers(client))["google"]["paid_tier"]
    return paid


# The setting


async def test_a_google_key_is_on_the_free_tier_until_the_owner_says_otherwise(
    client: httpx.AsyncClient,
) -> None:
    before = await providers(client)
    assert {name: each["paid_tier"] for name, each in before.items()} == {
        "anthropic": None,  # though it has a key
        "openai": None,
        "google": None,
    }

    await add_google_key(client)
    assert await tier(client) is False
    assert (await screening(client))["google_paid_tier"] is False

    saved = await client.put(TIER.format("google"), json={"paid_tier": True})
    assert (saved.status_code, saved.json()["paid_tier"]) == (200, True)
    assert await tier(client) is True
    assert (await screening(client))["google_paid_tier"] is True

    await set_paid_tier(client, False)
    assert await tier(client) is False


async def test_replacing_the_key_keeps_the_tier_and_removing_it_clears_it(
    client: httpx.AsyncClient,
) -> None:
    await add_google_key(client)
    await set_paid_tier(client)

    assert (await save_key(client, "AIza-another-000000000", "google")).json()["paid_tier"] is True
    assert await tier(client) is True

    assert (await client.delete("/api/settings/providers/google/key")).status_code == 204
    assert await tier(client) is None
    assert (await screening(client))["google_paid_tier"] is False
    await add_google_key(client)
    assert await tier(client) is False


async def test_changing_the_tier_is_not_saving_the_key(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,
    fake_lister: FakeModelLister,
) -> None:
    fake_decisions.respond_with(Failure("rejected", "Unknown model"))
    await ingested(api, pulled("p1"))
    await run_queued_tasks()
    key = (await providers(api))["google"]["key"]
    fake_lister.calls.clear()

    for paid_tier in (True, False):
        await set_paid_tier(api, paid_tier)
        await screen_now(settings)
        await run_queued_tasks()

    assert (await providers(api))["google"]["key"] == key  # saved when it was
    assert fake_lister.calls == []  # not checked with Google
    assert len(fake_decisions.calls) == 1  # nor is the failed Screening due again


async def test_the_tier_is_refused_without_a_google_key_and_for_any_other_provider(
    client: httpx.AsyncClient,
) -> None:
    without_key = await client.put(TIER.format("google"), json={"paid_tier": True})
    another = await client.put(TIER.format("anthropic"), json={"paid_tier": True})

    assert (without_key.status_code, without_key.json()["detail"]) == (
        404,
        "No key for this Provider",
    )
    assert (another.status_code, another.json()["detail"]) == (
        422,
        "Anthropic's key has no tier to set: only Google's has",
    )
    await add_google_key(client)
    assert await tier(client) is False


# What calls cost


@pytest.mark.parametrize("first_run", [False, True])
async def test_a_free_call_costs_nothing_whatever_the_models_price(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,
    first_run: bool,
) -> None:
    # Screened out by its Focus, so that no other step's call follows
    fake_decisions.respond_with({}, {"focus_1": noul(0.1)})
    price = await api.put(
        "/api/settings/model-prices/google/gemini-decision-2",
        json={"input": 1000, "cache_read": 1000, "cache_write": 1000, "output": 1000},
    )
    assert price.status_code == 204
    await rules(api, [title(STAFF, focuses=[BACKEND])])
    await ingested(api, pulled("p1", title=STAFF))
    if first_run:
        in_a_first_run(settings, (await board_postings(api))["p1"]["id"])

    await run_queued_tasks()

    # Both requests, with their tokens
    assert [
        (call["cost"], call["input_tokens"], call["first_run"])
        for call in decisions_calls(settings)
    ] == [(0, 400, first_run)] * 2
    assert (await capped(api, "google"))["toward_cap"] == spent(0 if first_run else 2, 0)
    assert (await budget_of(api))["spent"] == spent(2 if first_run else 0, 0)


@pytest.mark.parametrize(("paid_tier", "cost"), [(False, Decimal(0)), (True, A_CALL)])
async def test_a_board_check_costs_by_the_tier_too(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    pull: Pull,  # noqa: F811
    paid_tier: bool,
    cost: Decimal,
) -> None:
    await set_paid_tier(api, paid_tier)
    await found(api, "globex")

    await pull(ats_board="globex")

    (check,) = [call for call in calls(settings) if call["step"] == "board_check"]
    assert (check["cost"], check["input_tokens"]) == (cost, 400)


@pytest.mark.parametrize("paid_tier", [False, True])
async def test_a_call_costs_by_the_tier_it_was_made_with_and_so_for_good(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,
    paid_tier: bool,
) -> None:
    async def the_owner_changes_it(request: DecisionRequest) -> None:
        await set_paid_tier(api, not paid_tier)

    await set_paid_tier(api, paid_tier)
    await rules(api, [title(STAFF, focuses=[BACKEND])])
    fake_decisions.while_answering(the_owner_changes_it)
    await ingested(api, pulled("before", title=STAFF))
    await run_queued_tasks()
    cost = A_CALL if paid_tier else Decimal(0)
    # The attempt's second request too, made with the tier the attempt read with the key
    assert [call["cost"] for call in decisions_calls(settings)] == [cost] * 2

    await ingested(api, pulled("before", title=STAFF), pulled("after"))
    await run_queued_tasks()

    later = Decimal(0) if paid_tier else A_CALL
    assert [call["cost"] for call in decisions_calls(settings)] == [cost] * 2 + [later] * 2


async def test_other_gemini_calls_cost_the_same_on_either_tier(
    client: httpx.AsyncClient,
    settings: Settings,
    run_queued_tasks: RunTasks,
    fake_lister: FakeModelLister,
) -> None:
    fake_lister.listings["google"] = [
        ListedModel("google", "gemini-3.1-flash-lite", "Flash Lite", snapshot=False, efforts=())
    ]
    await add_google_key(client)
    choice = {"provider": "google", "model": "gemini-3.1-flash-lite", "effort": None}
    for paid_tier in (False, True):
        await set_paid_tier(client, paid_tier)
        asked = await client.post(
            "/api/clippings", json={"pasted_text": PASTED_TEXT, "model_choice": choice}
        )
        assert asked.status_code == 201, asked.text
        await run_queued_tasks()

    free, paid = [call["cost"] for call in calls(settings) if call["step"] == "extraction"]
    assert free == paid > 0


# The pace, in the worker


class Google:
    """Google's Decisions API, answering every question with a clear yes, or a choice with its
    first option, and counting the tokens given; or refusing with a 429 while `refusing`."""

    def __init__(self) -> None:
        self.asked: list[str] = []  # the first question of each request
        self.tokens = 30_000
        self.refusing = False

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        questions = json.loads(request.content)["questions"]
        self.asked.append(next(iter(questions)))
        if self.refusing:
            return httpx2.Response(429, json=error(429, "RESOURCE_EXHAUSTED", "Quota exceeded."))
        answers = {
            key: {"type": "noul", "noul": 0.1 if key in ("aggregator", "it_services") else 0.9}
            if question["type"] == "noul"
            else {
                "type": "choice",
                "choice": next(iter(question["criteria"])),
                "probabilities": {next(iter(question["criteria"])): 1.0},
            }
            for key, question in questions.items()
        }
        usage = {"total_input_tokens": self.tokens}
        return httpx2.Response(200, json={"answers": answers, "usage": usage})


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def google(fake_llm: FakeLlm, clock: Clock, monkeypatch: pytest.MonkeyPatch) -> Google:
    """What the worker's Decisions calls reach, through the real adapter and one pacer for the
    whole test, as for as long as a worker runs; other calls reach the fake LLM."""
    google, pacer, fake = Google(), Pacer(clock=clock), fake_llm.connect

    def connect(choice: ModelChoice, api_key: str, owner_id: Any, paid_tier: bool) -> Llm:
        if choice.provider != "google":
            return fake(choice, api_key, owner_id, paid_tier)
        http = httpx2.AsyncClient(transport=httpx2.MockTransport(google))
        return GeminiLlm(choice, api_key, owner_id, paid_tier, http=http, pacer=pacer)

    monkeypatch.setattr(fake_llm, "connect", connect)
    return google


async def screened(client: httpx.AsyncClient) -> set[str]:
    return {
        name
        for name, posting in (await board_postings(client)).items()
        if posting["screened_in"] is not None
    }


async def test_the_worker_paces_screening_by_the_tier_as_it_is_at_each_attempt(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    run_queued_tasks: RunTasks,
    google: Google,
    clock: Clock,
) -> None:
    so_far: list[dict[str, Any]] = []

    async def arrives(name: str) -> None:
        so_far.append(pulled(name))
        await ingested(api, *so_far)
        await run_queued_tasks()

    for name in ("free 1", "free 2", "free 3"):
        await arrives(name)
    # 60,000 tokens in the minute, over the free tier's 45,000: the third is put off
    assert await screened(api) == {"free 1", "free 2"}

    await set_paid_tier(api)
    for name in ("paid 1", "paid 2"):
        await arrives(name)
    # At once, with the same worker's pacer; the one put off before starts when it was to
    assert await screened(api) == {"free 1", "free 2", "paid 1", "paid 2"}

    await set_paid_tier(api, False)
    await arrives("free 4")
    # The paid tier's calls still count
    assert await screened(api) == {"free 1", "free 2", "paid 1", "paid 2"}

    clock.now += 60
    run_sql(settings, "UPDATE procrastinate_jobs SET scheduled_at = NULL WHERE status = 'todo'")
    google.tokens = 100
    await run_queued_tasks()
    assert await screened(api) == {each["ats_posting_id"] for each in so_far}
    price = Decimal("0.003")  # 30,000 tokens at 10 cents per million
    assert [call["cost"] for call in decisions_calls(settings)] == [0, 0, price, price, 0, 0]
    assert (await api.get("/api/waits")).json() == []


@pytest.mark.parametrize("paid_tier", [False, True])
async def test_a_board_check_shares_the_tiers_limits_with_screening(
    api: httpx.AsyncClient,  # noqa: F811
    pull: Pull,  # noqa: F811
    run_queued_tasks: RunTasks,
    google: Google,
    paid_tier: bool,
) -> None:
    google.tokens = 45_000
    await set_paid_tier(api, paid_tier)
    await found(api, "globex")

    assert (await pull(ats_board="globex"))["board"] == "ingested"
    await run_queued_tasks()

    # The check fills the free tier's minute, and leaves the posting it let in to the next
    assert google.asked == (["aggregator", "title"] if paid_tier else ["aggregator"])


@pytest.mark.parametrize("paid_tier", [False, True])
async def test_google_answering_429_stops_the_workers_calls_for_a_minute_on_either_tier(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    run_queued_tasks: RunTasks,
    google: Google,
    clock: Clock,
    paid_tier: bool,
) -> None:
    await set_paid_tier(api, paid_tier)
    google.refusing = True
    await ingested(api, pulled("p1"))
    await run_queued_tasks()
    assert len(google.asked) == 1

    google.refusing, google.tokens = False, 100
    clock.now += 59
    await ingested(api, pulled("p1"), pulled("p2"))
    await run_queued_tasks()
    assert len(google.asked) == 1

    clock.now += 1
    run_sql(settings, "UPDATE procrastinate_jobs SET scheduled_at = NULL WHERE status = 'todo'")
    await run_queued_tasks()
    assert await screened(api) == {"p1", "p2"}
