"""What every LLM call used: each call a Provider answered is recorded with its tokens, for
whom, which step and posting, whether the work was automatic and part of a First Run; and the
API sums this month's tokens per Provider, model and step for Settings."""

import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import psycopg
import pytest
from board_helpers import board_postings, ingested, pulled
from clipping_helpers import PASTED_TEXT, save_manual_entry
from psycopg.rows import dict_row
from test_cover_letter_drafts import generated_application
from test_cover_letters import a_letter, generate
from test_discovery import a_search, filed, result
from test_etl_api import report_adapters
from test_evaluations import write_career_profile
from test_run_order import automatic_evaluation
from test_screening_rules import REMOTE_US, location, saved
from test_search_runs import LEVER

from job_scout import migrations
from job_scout.config import Settings
from job_scout.evaluations.tasks import EVALUATION
from job_scout.llm import Failure
from job_scout.llm.fake import A_CALLS_USAGE, NO_DEAL_BREAKERS_JUDGED, FakeLlm, FakeModelLister
from job_scout.llm.interface import Usage
from job_scout.llm_runs import domain as llm_runs
from job_scout.months import month_of, start
from job_scout.owners import LOCAL_USER_ID
from job_scout.runtime import Runtime

RunTasks = Callable[[], Awaitable[None]]

OPUS_HIGH = {"provider": "anthropic", "model": "claude-opus-5-5", "effort": "high"}

# The tokens every fake call reports, as stored
TOKENS = {
    "input_tokens": A_CALLS_USAGE.input_tokens,
    "cache_read_tokens": A_CALLS_USAGE.cache_read_tokens,
    "cache_write_tokens": A_CALLS_USAGE.cache_write_tokens,
    "output_tokens": A_CALLS_USAGE.output_tokens,
}


def calls(settings: Settings) -> list[dict[str, Any]]:
    """Every LLM call recorded, in order: what no API shows call by call."""
    with psycopg.connect(settings.database_url, row_factory=dict_row) as conn:
        return conn.execute("SELECT * FROM llm_calls ORDER BY id").fetchall()


def call_fields(settings: Settings, *fields: str) -> list[tuple[Any, ...]]:
    return [tuple(call[field] for field in fields) for call in calls(settings)]


def run_sql(settings: Settings, sql: str, **params: Any) -> None:
    with psycopg.connect(settings.database_url) as conn:
        conn.execute(sql, params)


async def usage(client: httpx.AsyncClient) -> dict[str, Any]:
    response = await client.get("/api/settings/llm-usage")
    assert response.status_code == 200, response.text
    found: dict[str, Any] = response.json()
    return found


# Each step's calls are recorded


async def test_a_clipping_extraction_is_recorded_with_its_model_choice_and_tokens(
    client: httpx.AsyncClient, settings: Settings, run_queued_tasks: RunTasks
) -> None:
    before = datetime.now(UTC)
    submitted = await client.post(
        "/api/clippings", json={"pasted_text": PASTED_TEXT, "model_choice": OPUS_HIGH}
    )
    await run_queued_tasks()

    (call,) = calls(settings)
    assert before <= call.pop("called_at") <= datetime.now(UTC)
    del call["id"]
    clipping_id = submitted.json()["id"]
    assert call == {
        "owner_id": LOCAL_USER_ID,
        "provider": "anthropic",
        "model": "claude-opus-5-5",
        "effort": "high",
        "step": "extraction",
        "outcome": "ok",
        "job_posting_id": None,  # a Clipping is not a Job Posting
        "clipping_id": clipping_id,
        "watchlist_entry_id": None,
        "automatic": False,
        "first_run": False,
        "requested_model": "claude-opus-5-5",
        "cost": Decimal("0.0174"),
        **TOKENS,
    }


async def test_an_evaluation_and_a_cover_letter_are_recorded_against_their_posting(
    client: httpx.AsyncClient, settings: Settings, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    application = await generated_application(client, fake_llm, run_queued_tasks, "Generated.")
    posting_id = application["job_posting_id"]

    assert call_fields(settings, "step", "job_posting_id", "automatic", "effort") == [
        ("extraction", None, False, None),
        ("evaluation", posting_id, False, None),  # a Manual Entry's, which the user started
        ("cover_letter", posting_id, False, None),
    ]


async def test_a_locations_search_words_are_recorded(
    client: httpx.AsyncClient, settings: Settings, run_queued_tasks: RunTasks
) -> None:
    await saved(client, [], [location(REMOTE_US)])
    await run_queued_tasks()

    assert call_fields(settings, "step", "job_posting_id", "automatic", "outcome") == [
        ("location_search_words", None, False, "ok")
    ]


# Failed calls the Provider answered are recorded too


async def test_a_refused_or_malformed_answer_and_each_retry_are_recorded_with_their_tokens(
    client: httpx.AsyncClient, settings: Settings, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    await write_career_profile(client)
    fake_llm.evaluation.respond_with(
        Failure("refusal", "The model declined to answer"),
        Failure("malformed", "The answer did not have the expected shape"),
        NO_DEAL_BREAKERS_JUDGED,
    )
    await save_manual_entry(client, run_queued_tasks)
    await run_queued_tasks()

    evaluation_calls = [call for call in calls(settings) if call["step"] == "evaluation"]
    assert [call["outcome"] for call in evaluation_calls] == ["refusal", "malformed", "ok"]
    assert all(call["output_tokens"] == A_CALLS_USAGE.output_tokens for call in evaluation_calls)


async def test_an_answer_failing_a_check_in_code_is_recorded_as_malformed(
    client: httpx.AsyncClient, settings: Settings, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    application = await generated_application(client, fake_llm, run_queued_tasks, "Generated.")
    fake_llm.cover_letter.respond_with(a_letter(letter="  "), a_letter())
    await generate(client, application["id"])
    await run_queued_tasks()

    assert [call["outcome"] for call in calls(settings) if call["step"] == "cover_letter"] == [
        "ok",
        "malformed",  # a blank letter
        "ok",
    ]


async def test_a_call_the_provider_never_answered_is_not_recorded(
    client: httpx.AsyncClient, settings: Settings, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    fake_llm.manual_entry_extraction.respond_with(
        Failure("error", "The Anthropic API call failed: Connection error")
    )
    await client.post("/api/clippings", json={"pasted_text": PASTED_TEXT})
    await run_queued_tasks()

    assert len(fake_llm.manual_entry_extraction.calls) == 3  # every attempt failed
    assert calls(settings) == []


async def test_a_provider_without_cache_writes_records_none(
    client: httpx.AsyncClient, settings: Settings, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    fake_llm.manual_entry_extraction.usage = Usage(
        input_tokens=10, cache_read_tokens=0, cache_write_tokens=None, output_tokens=5
    )
    await client.post("/api/clippings", json={"pasted_text": PASTED_TEXT})
    await run_queued_tasks()

    assert call_fields(settings, "input_tokens", "cache_write_tokens", "output_tokens") == [
        (10, None, 5)
    ]


# Automatic work and First Runs


@pytest.fixture
async def api(client: httpx.AsyncClient) -> httpx.AsyncClient:
    """The API with a Career Profile written, after the ETL reported its Lever adapter."""
    await write_career_profile(client)
    await report_adapters(client, "lever")
    return client


async def discovered(api: httpx.AsyncClient, board: str) -> None:
    """Discovery finds the Lever board during Lever's First Run, and the user pastes it before
    its first pull, so that its board is not checked."""
    url = f"https://jobs.lever.co/{board}"
    await filed(api, await a_search(api), result(url), host=LEVER)
    assert (await api.post("/api/watchlist", json={"url": url})).status_code == 201


async def pull(api: httpx.AsyncClient, board: str, *posting_ids: str) -> None:
    """A pull of the board finding these postings, each published on a later day than the
    one before it."""
    await ingested(
        api,
        *[
            pulled(each, ats_published_at=f"2026-11-{day:02}T09:30:00Z")
            for day, each in enumerate(posting_ids, start=1)
        ],
        ats_board=board,
    )


async def queue_automatic(runtime: Runtime, *posting_ids: int) -> None:
    """Queue an automatic Evaluation of each posting, as the Pipeline look does once it
    screened in."""
    async with runtime.sessions() as session:
        runs = [await automatic_evaluation(session, posting_id) for posting_id in posting_ids]
        session.add_all(runs)
        await llm_runs.commit_and_enqueue(
            session, runtime.task_queue, FakeModelLister(), EVALUATION, *runs
        )


def first_run_postings(settings: Settings) -> list[str]:
    with psycopg.connect(settings.database_url) as conn:
        rows = conn.execute(
            "SELECT ats_posting_id FROM job_postings WHERE in_first_run ORDER BY ats_posting_id"
        ).fetchall()
    return [ats_posting_id for (ats_posting_id,) in rows]


async def test_only_the_first_pull_of_a_company_found_in_a_first_run_brings_in_its_postings(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    await discovered(api, "found")
    await api.post("/api/watchlist", json={"url": "https://jobs.lever.co/pasted"})

    await pull(api, "found", "first-1", "first-2")
    await pull(api, "found", "first-1", "later")
    await pull(api, "pasted", "pasted-1")

    assert first_run_postings(settings) == ["first-1", "first-2"]


async def test_automatic_work_on_a_first_run_posting_belongs_to_the_first_run(
    api: httpx.AsyncClient, settings: Settings, runtime: Runtime, run_queued_tasks: RunTasks
) -> None:
    await discovered(api, "found")
    await pull(api, "found", "first")
    await pull(api, "found", "first", "later")
    ids = {name: posting["id"] for name, posting in (await board_postings(api)).items()}

    await queue_automatic(runtime, ids["first"], ids["later"])
    await run_queued_tasks()
    await api.post(f"/api/job-postings/{ids['first']}/evaluations")  # the user's own
    await run_queued_tasks()

    assert call_fields(settings, "job_posting_id", "automatic", "first_run") == [
        (ids["later"], True, False),  # the newest published first; a later pull's
        (ids["first"], True, True),
        (ids["first"], False, False),  # user-started work never belongs to a First Run
    ]


# This month's tokens, for Settings


async def test_this_months_tokens_are_summed_per_provider_model_and_step(
    client: httpx.AsyncClient, settings: Settings, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    for choice in (OPUS_HIGH, OPUS_HIGH, {**OPUS_HIGH, "effort": "low"}):
        await client.post(
            "/api/clippings", json={"pasted_text": PASTED_TEXT, "model_choice": choice}
        )
    await saved(client, [], [location(REMOTE_US)])
    fake_llm.location_search_words.usage = Usage(
        input_tokens=7, cache_read_tokens=0, cache_write_tokens=None, output_tokens=3
    )
    await run_queued_tasks()
    # One call from last month, and one of another owner's, which do not count
    run_sql(
        settings,
        "UPDATE llm_calls SET called_at = %(last_month)s"
        " WHERE id = (SELECT min(id) FROM llm_calls)",
        last_month=start(month_of(datetime.now(UTC))) - timedelta(seconds=1),
    )
    run_sql(
        settings,
        "INSERT INTO llm_calls (owner_id, provider, model, requested_model, step, called_at,"
        " outcome, automatic, first_run, input_tokens, cache_read_tokens, output_tokens)"
        " VALUES (%(other)s, 'anthropic', 'claude-opus-5-5', 'claude-opus-5-5', 'extraction',"
        " now(), 'ok', false, false, 1, 1, 1)",
        other=uuid.uuid4(),
    )

    found = await usage(client)

    assert found["since"] == datetime.now(UTC).replace(
        day=1, hour=0, minute=0, second=0, microsecond=0
    ).isoformat().replace("+00:00", "Z")
    assert found["tokens"] == [
        {
            "provider": "anthropic",
            "model": "claude-opus-5-5",
            "step": "extraction",
            "calls": 2,  # whatever their effort
            "input_tokens": 2 * A_CALLS_USAGE.input_tokens,
            "cache_read_tokens": 2 * A_CALLS_USAGE.cache_read_tokens,
            "cache_write_tokens": 2 * (A_CALLS_USAGE.cache_write_tokens or 0),
            "output_tokens": 2 * A_CALLS_USAGE.output_tokens,
            "cost": 0.0348,
            "unknown_cost_calls": 0,
        },
        {
            "provider": "anthropic",
            "model": "claude-opus-5-5",
            "step": "location_search_words",
            "calls": 1,
            "input_tokens": 7,
            "cache_read_tokens": 0,
            "cache_write_tokens": None,  # the Provider reported none
            "output_tokens": 3,
            "cost": 0.000088,
            "unknown_cost_calls": 0,
        },
    ]


async def test_with_no_calls_this_month_there_are_no_tokens(client: httpx.AsyncClient) -> None:
    assert (await usage(client))["tokens"] == []


# Postings stored before the First Run mark


async def test_a_first_run_companys_earliest_pulled_postings_are_marked_by_the_migration(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    await discovered(api, "found")
    await api.post("/api/watchlist", json={"url": "https://jobs.lever.co/pasted"})
    await pull(api, "found", "first-1", "first-2")
    await pull(api, "found", "first-1", "later")
    await pull(api, "pasted", "pasted-1")

    migrations.downgrade(settings.database_url, "0027")
    migrations.upgrade(settings.database_url)

    assert first_run_postings(settings) == ["first-1", "first-2"]
