"""Screening: every open Pipeline posting is screened on Google's Gemini Decisions API
(gemini-decision-2) against the Screening Rules, through the webapp's HTTP API against a
real Postgres, with the fake Decisions API answering."""

import json
from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import Any

import httpx
import psycopg
import pytest
from board_helpers import board_postings, ingested, pulled
from clipping_helpers import save_manual_entry
from psycopg.rows import dict_row
from test_etl_api import report_adapters
from test_screening_rules import as_saved, location, saved, set_frequency, title
from test_watchlist import WAVE_1, watched

from job_scout.config import Settings
from job_scout.llm.decisions import (
    ChoiceAnswer,
    ChoiceQuestion,
    DecisionRequest,
    NoulAnswer,
    NoulQuestion,
)
from job_scout.llm.fake import FakeDecisions, FakeLlm
from job_scout.llm.interface import Failure, ModelChoice

RunTasks = Callable[[], Awaitable[None]]

GOOGLE_KEY = "AIza-test-0000000000000000"
DATA = "Data Engineer"
STAFF = "Staff Software Engineer"
REMOTE_US = "remote in US"
NYC = "remote, hybrid or on-site in New York City"
BACKEND = {
    "centres_on": "backend work on APIs and data services",
    "is_not": "a specialized subfield such as infrastructure or machine learning",
}
PLATFORM = {"centres_on": "developer platforms", "is_not": None}


@pytest.fixture
def fake_decisions(fake_llm: FakeLlm) -> FakeDecisions:
    """Google's Decisions API as the worker calls it in tests."""
    return fake_llm.decisions


async def add_google_key(client: httpx.AsyncClient) -> None:
    response = await client.put("/api/settings/providers/google/key", json={"api_key": GOOGLE_KEY})
    assert response.status_code == 200, response.text


async def set_paid_tier(client: httpx.AsyncClient, paid_tier: bool = True) -> None:
    """Say whether the Google key is on Google's paid tier, on which Decisions calls cost."""
    response = await client.put(
        "/api/settings/providers/google/paid-tier", json={"paid_tier": paid_tier}
    )
    assert response.status_code == 200, response.text


async def rules(
    client: httpx.AsyncClient,
    titles: list[dict[str, Any]] | None = None,
    locations: list[str] | None = None,
) -> dict[str, Any]:
    """Save Screening Rules, with search words given, so that none are written by the LLM."""
    return await saved(
        client,
        titles if titles is not None else [title(DATA)],
        [location(text, search_words=["remote"]) for text in (locations or [REMOTE_US])],
    )


@pytest.fixture
async def api(client: httpx.AsyncClient) -> httpx.AsyncClient:
    """The API with Acme watched on Lever, a Google key, and Screening Rules: Data Engineer,
    remote in US."""
    await report_adapters(client, *WAVE_1)
    await watched(client, "https://jobs.lever.co/acme")
    await add_google_key(client)
    await rules(client)
    return client


def noul(score: float) -> NoulAnswer:
    return NoulAnswer(noul=score)


def other() -> ChoiceAnswer:
    return ChoiceAnswer(choice="other", probabilities={"target_1": 0.2, "other": 0.8})


def by_title(answers: dict[str, dict[str, Any]]) -> Callable[[DecisionRequest], Any]:
    """Answer each request by the title of the posting it is about."""

    def decide(request: DecisionRequest) -> Any:
        return answers.get(json.loads(request.input)["title"], {})

    return decide


async def screening(client: httpx.AsyncClient) -> dict[str, Any]:
    response = await client.get("/api/screening")
    assert response.status_code == 200
    found: dict[str, Any] = response.json()
    return found


def decisions_calls(settings: Settings) -> list[dict[str, Any]]:
    """Every Decisions call recorded, in order."""
    with psycopg.connect(settings.database_url, row_factory=dict_row) as conn:
        return conn.execute(
            "SELECT * FROM llm_calls WHERE step = 'screening' ORDER BY id"
        ).fetchall()


# What is asked


async def test_a_pulled_posting_is_screened_on_its_title_and_location_string_alone(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,
    fake_llm: FakeLlm,
) -> None:
    await rules(api, [title(DATA), title(STAFF)], [REMOTE_US, NYC])

    await ingested(api, pulled("p1", workplace_type="remote", location_text="Remote, US"))
    await run_queued_tasks()

    [request] = fake_decisions.calls
    # The ATS's location string alone: never its workplace fields
    assert json.loads(request.input) == {"title": "Data Engineer", "location": "Remote, US"}
    assert set(request.questions) == {"title", "location", "target_title"}
    assert request.questions["title"] == NoulQuestion(
        instructions=(
            "Is the job title in `title` the same role as one of these target titles:"
            " Data Engineer; Staff Software Engineer?"
        ),
        true_description=(
            "The job is the same kind of work as one of the target titles. If a target title"
            " names a level (such as Junior, Senior, Staff, Principal or Lead), the job must be"
            " at that level; if it names no level, any level matches. Words that only add a"
            " team, product area, technology or specialty do not change the role."
        ),
        false_description=(
            "The job is a different kind of work, even if its title shares words with a target"
            " title, or it is at a different level than the target title names."
        ),
    )
    assert request.questions["location"] == NoulQuestion(
        instructions=(
            "Is the job in `location` somewhere the candidate accepts: remote in US; remote,"
            " hybrid or on-site in New York City? If several places are listed, answer yes"
            " when any one of them is acceptable."
        ),
        true_description=(
            "At least one listed place is acceptable to the candidate, or the job is remote"
            " and open to the candidate's accepted regions."
        ),
        false_description=(
            "Every listed place is outside what the candidate accepts, or the job is remote"
            " only outside the candidate's accepted regions."
        ),
    )
    choice = request.questions["target_title"]
    assert isinstance(choice, ChoiceQuestion)
    assert list(choice.options.values()) == [
        DATA,
        STAFF,
        "None of the target titles: different work or a different level.",
    ]
    assert list(choice.options)[-1] == "other"
    # On gemini-decision-2, with the Google key; the posting's extraction follows, on its own
    assert fake_llm.connections[0] == (
        ModelChoice(provider="google", model="gemini-decision-2", effort=None),
        GOOGLE_KEY,
    )


async def test_a_posting_whose_title_and_location_pass_screens_in_with_every_score_stored(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_decisions: FakeDecisions
) -> None:
    version = await rules(api, [title(DATA), title(STAFF)])
    fake_decisions.respond_with(
        {
            "title": noul(0.93),
            "location": noul(0.71),
            "target_title": ChoiceAnswer(
                choice="target_2",
                probabilities={"target_1": 0.3, "target_2": 0.6, "other": 0.1},
            ),
        }
    )

    await ingested(api, pulled("p1"))
    await run_queued_tasks()

    posting = (await board_postings(api))["p1"]
    assert posting["screened_in"] is True
    assert posting["matched_target_title"] == STAFF
    assert posting["screening_rules_version_id"] == version["id"]
    assert posting["screening_scores"] == {
        "title": 0.93,
        "location": 0.71,
        "target_title": STAFF,
        "target_title_matched": True,
        "target_title_probabilities": {DATA: 0.3, STAFF: 0.6, "other": 0.1},
        "focuses": None,
    }


@pytest.mark.parametrize(
    ("answers", "screened_in"),
    [
        ({"title": noul(0.5), "location": noul(0.4)}, True),  # each threshold reached
        ({"title": noul(0.49), "location": noul(1.0)}, False),
        ({"title": noul(1.0), "location": noul(0.39)}, False),
        ({"title": noul(0.0), "location": noul(0.0)}, False),
    ],
)
async def test_title_and_location_each_gate_at_their_thresholds(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,
    answers: dict[str, Any],
    screened_in: bool,
) -> None:
    fake_decisions.respond_with(answers)

    await ingested(api, pulled("p1"))
    await run_queued_tasks()

    posting = (await board_postings(api))["p1"]
    assert posting["screened_in"] is screened_in
    # Scores span the whole range, 0 and 1 included, as Google gives them
    scores = posting["screening_scores"]
    assert (scores["title"], scores["location"]) == (
        answers["title"].noul,
        answers["location"].noul,
    )


# Focuses


async def test_a_title_with_focuses_is_screened_on_its_description_too(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_decisions: FakeDecisions
) -> None:
    await rules(api, [title(STAFF, focuses=[BACKEND, PLATFORM])])
    fake_decisions.respond_with({}, {"focus_1": noul(0.05), "focus_2": noul(0.2)})

    await ingested(api, pulled("p1", title=STAFF, description="Build APIs."))
    await run_queued_tasks()

    first, second = fake_decisions.calls
    assert json.loads(second.input) == {"title": STAFF, "description": "Build APIs."}
    # A follow-up, which the pacing keeps room for and never puts off
    assert (second.follow_up, first.follow_up_size) == (True, second.size())
    assert second.questions == {
        "focus_1": NoulQuestion(
            instructions=(
                "Does the job in `description` fit this focus: backend work on APIs and data"
                " services, rather than a specialized subfield such as infrastructure or"
                " machine learning?"
            )
        ),
        # Without what it is not, when the user left that blank
        "focus_2": NoulQuestion(
            instructions="Does the job in `description` fit this focus: developer platforms?"
        ),
    }
    posting = (await board_postings(api))["p1"]
    # One Focus fitting is enough
    assert posting["screened_in"] is True
    assert posting["screening_scores"]["focuses"] == [
        {**BACKEND, "score": 0.05},
        {**PLATFORM, "score": 0.2},
    ]


async def test_a_posting_fitting_none_of_its_titles_focuses_screens_out(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_decisions: FakeDecisions
) -> None:
    await rules(api, [title(STAFF, focuses=[BACKEND, PLATFORM])])
    fake_decisions.respond_with({}, {"focus_1": noul(0.19), "focus_2": noul(0.0)})

    await ingested(api, pulled("p1", title=STAFF))
    await run_queued_tasks()

    posting = (await board_postings(api))["p1"]
    assert posting["screened_in"] is False
    assert posting["matched_target_title"] == STAFF


async def test_only_the_matched_titles_focuses_are_asked(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_decisions: FakeDecisions
) -> None:
    await rules(api, [title(DATA), title(STAFF, focuses=[BACKEND])])
    # The title matches Data Engineer, which has no Focus: screened on title and location
    fake_decisions.respond_with(
        {"target_title": ChoiceAnswer(choice="target_1", probabilities={"target_1": 1.0})}
    )

    await ingested(api, pulled("p1"))
    await run_queued_tasks()

    assert len(fake_decisions.calls) == 1
    posting = (await board_postings(api))["p1"]
    assert (posting["screened_in"], posting["matched_target_title"]) == (True, DATA)
    assert posting["screening_scores"]["focuses"] is None


async def test_a_title_passing_with_no_target_title_matched_screens_in_without_focuses(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_decisions: FakeDecisions
) -> None:
    await rules(api, [title(STAFF, focuses=[BACKEND])])
    fake_decisions.respond_with({"target_title": other()})

    await ingested(api, pulled("p1", title="Staff Engineer, Payments"))
    await run_queued_tasks()

    # Recall first: the attribution never gates
    assert len(fake_decisions.calls) == 1
    posting = (await board_postings(api))["p1"]
    assert posting["screened_in"] is True
    assert posting["matched_target_title"] is None
    assert posting["screening_scores"]["target_title"] == "other"


async def test_a_title_or_location_failing_asks_no_focus(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_decisions: FakeDecisions
) -> None:
    await rules(api, [title(STAFF, focuses=[BACKEND])])
    fake_decisions.respond_with({"location": noul(0.1)})

    await ingested(api, pulled("p1", title=STAFF))
    await run_queued_tasks()

    assert len(fake_decisions.calls) == 1
    posting = (await board_postings(api))["p1"]
    assert posting["screened_in"] is False
    assert posting["screening_scores"]["focuses"] is None


# What is screened, and when


async def test_saving_screening_rules_rescreens_every_open_pipeline_posting_only(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_decisions: FakeDecisions
) -> None:
    await ingested(api, pulled("p1"), pulled("p2"), pulled("p3"))
    await run_queued_tasks()
    await ingested(api, pulled("p1"), pulled("p2"))  # p3 closes
    manual = await save_manual_entry(api, run_queued_tasks)
    await run_queued_tasks()
    assert len(fake_decisions.calls) == 3  # p3 too, while it was open, but no Manual Entry
    fake_decisions.calls.clear()

    version = await rules(api, [title(STAFF)])
    await run_queued_tasks()

    assert sorted(json.loads(call.input)["title"] for call in fake_decisions.calls) == [
        "Data Engineer",
        "Data Engineer",
    ]
    postings = await board_postings(api)
    assert {postings[each]["screening_rules_version_id"] for each in ("p1", "p2")} == {
        version["id"]
    }
    assert postings["p3"]["screening_rules_version_id"] != version["id"]
    [entry] = [each for each in postings.values() if each["id"] == manual["id"]]
    assert entry["screened_in"] is None and entry["screening_scores"] is None


async def test_a_save_that_changes_nothing_screening_reads_rescreens_nothing(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_decisions: FakeDecisions
) -> None:
    await ingested(api, pulled("p1"))
    await run_queued_tasks()
    fake_decisions.calls.clear()
    current = (await api.get("/api/screening-rules")).json()
    titles, locations = as_saved(current)

    # Only what Discovery reads: the search words
    await saved(api, titles, [{**each, "search_words": ["United States"]} for each in locations])
    await run_queued_tasks()

    assert fake_decisions.calls == []
    assert (await screening(api))["waiting"] == 0


async def test_changing_how_often_a_title_is_searched_for_rescreens_nothing(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_decisions: FakeDecisions
) -> None:
    await ingested(api, pulled("p1"))
    await run_queued_tasks()
    fake_decisions.calls.clear()
    before = (await api.get("/api/screening-rules")).json()

    for frequency in ("off", "weekly"):
        for each in before["target_titles"]:
            response = await set_frequency(api, each["id"], frequency)
            assert response.status_code == 200, response.text
    await run_queued_tasks()

    assert fake_decisions.calls == []
    assert (await screening(api))["waiting"] == 0
    assert (await api.get("/api/screening-rules")).json()["number"] == before["number"]


async def test_a_posting_whose_text_changed_is_screened_again_and_one_seen_again_is_not(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_decisions: FakeDecisions
) -> None:
    await ingested(api, pulled("p1"), pulled("p2"))
    await run_queued_tasks()
    fake_decisions.calls.clear()

    await ingested(api, pulled("p1", title="Senior Data Engineer"), pulled("p2"))
    await run_queued_tasks()

    [call] = fake_decisions.calls
    assert json.loads(call.input)["title"] == "Senior Data Engineer"


async def test_screening_rules_with_no_title_or_location_screen_nothing(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_decisions: FakeDecisions
) -> None:
    await saved(api, [title(DATA)], [])

    await ingested(api, pulled("p1"))
    await run_queued_tasks()

    assert fake_decisions.calls == []
    assert (await board_postings(api))["p1"]["screened_in"] is None
    status = await screening(api)
    assert (status["has_rules"], status["waiting"]) == (False, 1)


async def test_a_run_refused_while_the_rules_were_unusable_is_screened_once_they_are_again(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,
    settings: Settings,
) -> None:
    await ingested(api, pulled("p1"))
    await screen_now(settings)  # queued, not yet run
    await saved(api, [title(DATA)], [])  # no Acceptable Location: nothing to screen by
    await run_queued_tasks()
    assert fake_decisions.calls == []

    await rules(api)  # the same rules as before
    await run_queued_tasks()

    assert len(fake_decisions.calls) == 1
    assert (await board_postings(api))["p1"]["screened_in"] is True


# Without a Google key


async def test_without_a_google_key_postings_wait_unscreened_until_one_is_saved(
    client: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_decisions: FakeDecisions
) -> None:
    await report_adapters(client, *WAVE_1)
    await watched(client, "https://jobs.lever.co/acme")
    await rules(client)

    await ingested(client, pulled("p1"), pulled("p2"))
    await run_queued_tasks()

    # No keyword rule stands in
    assert fake_decisions.calls == []
    assert {each["screened_in"] for each in (await board_postings(client)).values()} == {None}
    status = await screening(client)
    assert (status["has_google_key"], status["has_rules"]) == (False, True)
    assert (status["waiting"], status["unscreened"]) == (2, 2)

    await add_google_key(client)
    await run_queued_tasks()

    assert len(fake_decisions.calls) == 2
    assert {each["screened_in"] for each in (await board_postings(client)).values()} == {True}
    status = await screening(client)
    assert (status["has_google_key"], status["waiting"], status["unscreened"]) == (True, 0, 0)


async def test_the_backlog_counts_postings_whose_screening_is_out_of_date(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks
) -> None:
    await ingested(api, pulled("p1"), pulled("p2"))
    await run_queued_tasks()

    await rules(api, [title(STAFF)])  # not yet screened again

    status = await screening(api)
    assert (status["waiting"], status["unscreened"]) == (2, 0)


# Usage, order and waiting


async def test_each_decisions_request_is_recorded_with_its_tokens_as_automatic_work(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,
    settings: Settings,
) -> None:
    await set_paid_tier(api)
    await rules(api, [title(STAFF, focuses=[BACKEND])])

    await ingested(api, pulled("p1", title=STAFF))
    await run_queued_tasks()

    posting = (await board_postings(api))["p1"]
    recorded = decisions_calls(settings)
    assert len(recorded) == 2  # both requests: title and location, then the Focus
    for call in recorded:
        assert (call["provider"], call["model"], call["effort"]) == (
            "google",
            "gemini-decision-2",
            None,
        )
        assert (call["outcome"], call["job_posting_id"]) == ("ok", posting["id"])
        assert (call["automatic"], call["first_run"]) == (True, False)
        assert (call["input_tokens"], call["output_tokens"]) == (400, 0)
        assert call["cache_write_tokens"] is None
    usage = (await api.get("/api/settings/llm-usage")).json()["tokens"]
    assert [row for row in usage if row["step"] == "screening"] == [
        {
            "provider": "google",
            "model": "gemini-decision-2",
            "step": "screening",
            "calls": 2,
            "input_tokens": 800,
            "cache_read_tokens": 0,
            "cache_write_tokens": None,
            "output_tokens": 0,
            "cost": 0.00008,  # 10 cents per million tokens in, and nothing for the answers
            "unknown_cost_calls": 0,
        }
    ]


async def test_each_of_the_two_requests_costs_its_models_price_when_it_was_sent(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,
    settings: Settings,
) -> None:
    async def the_price_changes(request: DecisionRequest) -> None:
        if not request.follow_up:
            saved = await api.put(
                "/api/settings/model-prices/google/gemini-decision-2",
                json={"input": 1, "cache_read": 1, "cache_write": 1, "output": 0},
            )
            assert saved.status_code == 204

    fake_decisions.while_answering(the_price_changes)
    await set_paid_tier(api)
    await rules(api, [title(STAFF, focuses=[BACKEND])])
    await ingested(api, pulled("p1", title=STAFF))
    await run_queued_tasks()

    # 400 tokens each: at the shipped 10 cents per million, then at the dollar saved meanwhile
    first, second = decisions_calls(settings)
    assert (first["cost"], second["cost"]) == (Decimal("0.00004"), Decimal("0.0004"))
    assert first["called_at"] < second["called_at"]


async def test_a_focus_request_that_fails_records_the_first_request_all_the_same(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,
    settings: Settings,
) -> None:
    await rules(api, [title(STAFF, focuses=[BACKEND])])
    fake_decisions.respond_with({}, Failure("rejected", "Google rejected the request"))

    await ingested(api, pulled("p1", title=STAFF))
    await run_queued_tasks()

    assert [call["outcome"] for call in decisions_calls(settings)] == ["ok"]
    found = (await board_postings(api))["p1"]
    assert (found["screened_in"], found["focus_check_due"]) == (False, True)


async def test_a_call_the_worker_puts_off_for_its_pacing_is_made_later_and_places_no_wait(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,
    settings: Settings,
) -> None:
    put_off = Failure("rate_limited", "Held back for the pacing", put_off_for=0.0)
    # More times than a run has attempts: none of them counts as one
    fake_decisions.respond_with(put_off, put_off, put_off, put_off, {})

    await ingested(api, pulled("p1"))
    await run_queued_tasks()

    assert (await board_postings(api))["p1"]["screened_in"] is True
    assert (await api.get("/api/waits")).json() == []
    # Only the call made is recorded
    assert len(decisions_calls(settings)) == 1


async def test_google_putting_calls_off_past_every_retry_places_a_wait(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_decisions: FakeDecisions
) -> None:
    fake_decisions.respond_with(Failure("rate_limited", "Google answered 429"))

    await ingested(api, pulled("p1"))
    await run_queued_tasks()

    [wait] = (await api.get("/api/waits")).json()
    assert (wait["provider"], wait["waiting_postings"]) == ("google", 1)


async def test_a_focus_request_put_off_goes_on_later_without_asking_the_first_again(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,
    settings: Settings,
) -> None:
    await rules(api, [title(STAFF, focuses=[BACKEND])])
    put_off = Failure("rate_limited", "Held back for the pacing", put_off_for=0.0)
    fake_decisions.respond_with({}, put_off, {"focus_1": noul(0.9)})

    await ingested(api, pulled("p1", title=STAFF))
    await run_queued_tasks()

    assert [set(call.questions) for call in fake_decisions.calls] == [
        {"title", "location", "target_title"},
        {"focus_1"},
        {"focus_1"},
    ]
    # Each request answered recorded once
    assert len(decisions_calls(settings)) == 2
    posting = (await board_postings(api))["p1"]
    assert posting["screened_in"] is True
    assert posting["screening_scores"]["focuses"] == [{**BACKEND, "score": 0.9}]


async def test_putting_calls_off_between_googles_refusals_keeps_counting_them_to_a_wait(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_decisions: FakeDecisions
) -> None:
    refused = Failure("rate_limited", "Google answered 429")
    put_off = Failure("rate_limited", "Held back for the pacing", put_off_for=0.0)
    fake_decisions.respond_with(refused, put_off, refused, put_off, refused, {})

    await ingested(api, pulled("p1"))
    await run_queued_tasks()

    # The third of Google's refusals is the run's last attempt
    [wait] = (await api.get("/api/waits")).json()
    assert (wait["provider"], wait["waiting_postings"]) == ("google", 1)
    assert len(fake_decisions.calls) == 5


async def test_answers_that_cannot_be_scored_record_the_request_of_every_attempt(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,
    settings: Settings,
) -> None:
    unscorable = ChoiceAnswer(choice="target_1", probabilities={"target_1": "bad"})  # type: ignore[dict-item]
    fake_decisions.respond_with({"target_title": unscorable})

    await ingested(api, pulled("p1"))
    await run_queued_tasks()

    assert len(decisions_calls(settings)) == 3
    assert (await board_postings(api))["p1"]["screened_in"] is None


async def test_a_focus_request_that_raises_is_tried_again_without_asking_the_first_again(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,
    settings: Settings,
) -> None:
    await rules(api, [title(STAFF, focuses=[BACKEND])])

    def decide(request: DecisionRequest) -> Any:
        if "focus_1" in request.questions:
            raise ValueError("an answer of no known shape")
        return {}

    fake_decisions.decide_with(decide)

    await ingested(api, pulled("p1", title=STAFF))
    await run_queued_tasks()

    # Three attempts, the first request answered and recorded once
    assert [len(call.questions) for call in fake_decisions.calls] == [3, 1, 1, 1]
    assert [call["outcome"] for call in decisions_calls(settings)] == ["ok"]
    found = (await board_postings(api))["p1"]
    assert (found["screened_in"], found["focus_check_due"]) == (False, True)


async def test_a_failed_screening_is_not_tried_again_until_the_google_key_is_saved(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,
) -> None:
    fake_decisions.respond_with(Failure("rejected", "Unknown model"))
    await ingested(api, pulled("p1"))
    await run_queued_tasks()
    assert len(fake_decisions.calls) == 1

    await ingested(api, pulled("p1"))  # seen again: the next look finds nothing new to try
    await run_queued_tasks()
    assert len(fake_decisions.calls) == 1

    fake_decisions.respond_with({})
    await add_google_key(api)
    await run_queued_tasks()

    assert len(fake_decisions.calls) == 2
    assert (await board_postings(api))["p1"]["screened_in"] is True


async def test_screening_waits_while_google_refuses_calls_for_the_account(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_decisions: FakeDecisions
) -> None:
    fake_decisions.respond_with(Failure("account", "Google refuses calls: billing"))

    await ingested(api, pulled("p1"), pulled("p2"))
    await run_queued_tasks()

    # The first refusal holds the posting it was for, and the other, never called
    assert len(fake_decisions.calls) == 1
    [wait] = (await api.get("/api/waits")).json()
    assert (wait["provider"], wait["reason"], wait["waiting_postings"]) == (
        "google",
        "account",
        2,
    )
    assert {each["screened_in"] for each in (await board_postings(api)).values()} == {None}


@pytest.mark.parametrize("in_first_run", [[], ["newest", "old"]])
async def test_screening_runs_the_newest_published_posting_first(
    api: httpx.AsyncClient,
    settings: Settings,
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,
    in_first_run: list[str],  # whichever of them a First Run brought in
) -> None:
    await ingested(
        api,
        pulled("old", title="Old", ats_published_at="2026-10-01T00:00:00Z"),
        pulled("newest", title="Newest", ats_published_at="2026-12-01T00:00:00Z"),
        pulled("new", title="New", ats_published_at="2026-11-01T00:00:00Z"),
    )
    with psycopg.connect(settings.database_url) as conn:
        conn.execute(
            "UPDATE job_postings SET in_first_run = ats_posting_id = ANY(%s)", (in_first_run,)
        )
    await run_queued_tasks()

    # As automatic work: behind the user's own, as `test_run_order` shows of every such run
    assert [json.loads(call.input)["title"] for call in fake_decisions.calls] == [
        "Newest",
        "New",
        "Old",
    ]


async def screen_now(settings: Settings) -> None:
    """The look for postings to screen, as the worker runs it, without running what it
    queues."""
    from job_scout.runtime import open_runtime
    from job_scout.screening import domain as screening_domain
    from job_scout.screening.tasks import SCREENING

    async with open_runtime(settings) as runtime:
        await screening_domain.queue_screening(runtime.sessions, runtime.task_queue, SCREENING)
