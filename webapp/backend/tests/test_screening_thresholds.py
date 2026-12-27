"""Tuning Screening: previewing new thresholds for free from the scores stored, saving them,
the Focus checks they call for once confirmed, the Discovery thresholds, and switching the
screening model; through the webapp's HTTP API against a real Postgres, with the fake LLM and
the fake Decisions API answering."""

import asyncio
import json
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import pytest
from board_helpers import board_postings, ingested, pulled
from test_discovery import run_sql
from test_etl_api import report_adapters
from test_evaluations import write_career_profile
from test_pipeline_extraction import calls, evaluated, extracted, listed, posting, try_again
from test_screened_out import evaluated_anyway, screened_out
from test_screening import (
    BACKEND,
    DATA,
    PLATFORM,
    STAFF,
    add_google_key,
    by_title,
    decisions_calls,
    noul,
    other,
    rules,
    screen_now,
    screening,
    set_paid_tier,
)
from test_screening_rules import title
from test_watchlist import WAVE_1, watched, watchlist

from job_scout import migrations
from job_scout.config import Settings
from job_scout.llm.decisions import ChoiceAnswer, DecisionRequest
from job_scout.llm.fake import FakeDecisions, FakeLlm
from job_scout.llm.interface import Failure
from job_scout.owners import LOCAL_USER_ID
from job_scout.runtime import Runtime
from job_scout.settings import screening as screening_settings

RunTasks = Callable[[], Awaitable[None]]
QueuedTasks = Callable[[], Awaitable[list[str]]]

DEFAULTS = {"title": 0.5, "location": 0.4, "focus": 0.2}
DISCOVERY_DEFAULTS = {"aggregator": 0.4, "it_services": 0.7}
D1, D2 = "gemini-decision-1", "gemini-decision-2"

NEAR = "Near miss"
FITS = "Fits its Focus"
UNFOCUSED = "Matches a title with no Focus"
ON_STAFF = ChoiceAnswer(choice="target_2", probabilities={"target_2": 1.0})


@pytest.fixture
def fake_decisions(fake_llm: FakeLlm) -> FakeDecisions:
    return fake_llm.decisions


@pytest.fixture
async def api(client: httpx.AsyncClient) -> httpx.AsyncClient:
    """The API with a Career Profile written, Acme watched on Lever, a Google key, and
    Screening Rules: Data Engineer with a Focus, Staff Software Engineer without one."""
    await write_career_profile(client)
    await report_adapters(client, *WAVE_1)
    await watched(client, "https://jobs.lever.co/acme")
    await add_google_key(client)
    await rules(client, [title(DATA, focuses=[BACKEND]), title(STAFF)])
    return client


async def preview(api: httpx.AsyncClient, **changes: float) -> dict[str, Any]:
    """What saving the default thresholds with these changes would do."""
    response = await api.post("/api/screening/thresholds-preview", json={**DEFAULTS, **changes})
    assert response.status_code == 200, response.text
    found: dict[str, Any] = response.json()
    return found


async def save(
    api: httpx.AsyncClient, *, confirmed: list[int] | None = None, model: str = D2, **changes: float
) -> httpx.Response:
    return await api.put(
        "/api/screening/posting-thresholds",
        json={
            **DEFAULTS,
            **changes,
            "model": model,
            "confirmed_focus_checks": confirmed or [],
        },
    )


async def confirm(api: httpx.AsyncClient, *, model: str = D2, **changes: float) -> list[int]:
    """Preview the thresholds, then save them with the Focus checks previewed confirmed."""
    checks: list[int] = (await preview(api, **changes))["focus_checks"]
    response = await save(api, confirmed=checks, model=model, **changes)
    assert response.status_code == 204, response.text
    return checks


async def switch(api: httpx.AsyncClient, model: str) -> None:
    response = await api.put("/api/screening/model", json={"model": model})
    assert response.status_code == 204, response.text


async def screened(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,
    answers: dict[str, dict[str, Any]],
) -> dict[str, int]:
    """Pull a posting of each title, screened with these answers, and forget the calls so far;
    each posting's id, by its title. More answers can be added for later calls."""
    fake_decisions.decide_with(by_title(answers))
    await ingested(api, *(pulled(name, title=name) for name in answers))
    await run_queued_tasks()
    fake_decisions.calls.clear()
    return {name: entry["id"] for name, entry in (await board_postings(api)).items()}


def asked(decisions: FakeDecisions) -> list[tuple[str, set[str]]]:
    """The title of the posting each request was about, and the questions it asked."""
    return [(json.loads(call.input)["title"], set(call.questions)) for call in decisions.calls]


FOCUS_ONLY = {"focus_1"}
FIRST = {"title", "location", "target_title"}


# What Settings holds


async def test_screening_has_its_models_shipped_thresholds_until_the_user_changes_them(
    api: httpx.AsyncClient,
) -> None:
    status = await screening(api)

    assert status["model"] == D2
    assert status["posting_thresholds"] == DEFAULTS
    assert status["discovery_thresholds"] == DISCOVERY_DEFAULTS
    assert [each["model"] for each in status["models"]] == [D2, D1]


@pytest.mark.parametrize("value", [-0.01, 1.01, None, "high"])
async def test_a_threshold_outside_0_to_1_is_refused(api: httpx.AsyncClient, value: Any) -> None:
    body = {**DEFAULTS, "title": value}
    assert (await api.post("/api/screening/thresholds-preview", json=body)).status_code == 422
    assert (
        await api.put("/api/screening/posting-thresholds", json={**body, "model": D2})
    ).status_code == 422


# The preview


async def test_the_preview_counts_what_would_move_and_calls_changes_and_queues_nothing(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    queued_tasks: QueuedTasks,
    fake_decisions: FakeDecisions,
) -> None:
    ids = await screened(
        api,
        run_queued_tasks,
        fake_decisions,
        {
            # Title fails at 0.5, so its Focus was never asked
            NEAR: {"title": noul(0.45)},
            "Near location": {"title": noul(0.45), "location": noul(0.39)},
            UNFOCUSED: {"title": noul(0.45), "target_title": ON_STAFF},
            "Other": {"title": noul(0.45), "target_title": other()},
            "Failed its Focus": {"focus_1": noul(0.15)},
            "In": {},
            "Far": {"title": noul(0.1)},
        },
    )
    before = await board_postings(api)

    looser = await preview(api, title=0.4)
    assert looser["focus_checks"] == [ids[NEAR]]
    assert (looser["newly_pass"], looser["screen_in"], looser["screen_out"]) == (3, 2, 0)
    # Location counts too, and a Focus score stored is judged as it is
    both = await preview(api, title=0.4, location=0.3, focus=0.15)
    assert sorted(both["focus_checks"]) == sorted([ids[NEAR], ids["Near location"]])
    assert (both["newly_pass"], both["screen_in"]) == (4, 3)
    # Only a Focus check: none would screen in at once
    alone = await preview(api, title=0.5, location=0.4, focus=0.1)
    assert (alone["screen_in"], alone["focus_checks"]) == (1, [])
    tighter = await preview(api, title=0.95)
    assert (tighter["screen_in"], tighter["screen_out"], tighter["focus_checks"]) == (0, 1, [])

    assert await board_postings(api) == before
    assert (await screening(api))["posting_thresholds"] == DEFAULTS
    assert await queued_tasks() == []
    await run_queued_tasks()
    assert fake_decisions.calls == []


async def test_the_preview_leaves_out_what_is_to_be_screened_anyway_closed_or_a_manual_entry(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_decisions: FakeDecisions
) -> None:
    near = {"title": noul(0.45)}
    await screened(api, run_queued_tasks, fake_decisions, {"Closes": near, "Changes": near})
    # One closes, one's text changes, and a new one arrives, neither screened yet
    await ingested(api, pulled("Changes", title="Changes", description="New."), pulled("New"))

    found = await preview(api, title=0.4)

    assert (found["focus_checks"], found["newly_pass"], found["to_screen"]) == ([], 0, 2)


async def test_the_preview_estimates_what_the_focus_checks_would_cost(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_decisions: FakeDecisions
) -> None:
    await screened(api, run_queued_tasks, fake_decisions, {NEAR: {"title": noul(0.45)}})
    # Nothing on Google's free tier, though there is a check to make
    free = await preview(api, title=0.4)
    assert (len(free["focus_checks"]), free["focus_checks_cost"]) == (1, 0)
    assert free["google_paid_tier"] is False

    await set_paid_tier(api)
    assert (await preview(api, title=0.45, focus=0.3))["focus_checks_cost"] > 0
    assert (await preview(api, title=0.6))["focus_checks_cost"] == 0

    paid = await preview(api, title=0.4)
    assert paid["google_paid_tier"] is True
    estimate = paid["focus_checks_cost"]
    await confirm(api, title=0.4)
    await run_queued_tasks()

    # What was then sent, at 4 characters a token and 10 cents per million tokens, to a token
    [request] = fake_decisions.calls
    sent = len(request.input) + len(request.questions["focus_1"].instructions)
    assert estimate == pytest.approx(sent / 4 * 0.10 / 1_000_000, abs=0.10 / 1_000_000)


# Saving with the scores there are


async def test_a_save_the_stored_scores_suffice_for_moves_postings_without_a_decisions_call(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,
    fake_llm: FakeLlm,
) -> None:
    await screened(
        api,
        run_queued_tasks,
        fake_decisions,
        {
            UNFOCUSED: {"title": noul(0.45), "target_title": ON_STAFF},
            "In": {},
            "Barely in": {"focus_1": noul(0.25)},
        },
    )
    assert sorted(extracted(fake_llm)) == ["Barely in", "In"]
    fake_llm.pipeline_extraction.calls.clear()
    fake_llm.evaluation.calls.clear()

    assert (await save(api, title=0.4, focus=0.3)).status_code == 204
    await run_queued_tasks()

    assert fake_decisions.calls == []
    assert (await screening(api))["posting_thresholds"] == {
        "title": 0.4,
        "location": 0.4,
        "focus": 0.3,
    }
    assert (await posting(api, UNFOCUSED))["screened_in"] is True
    # The newly screened-in one alone goes on, and once
    assert extracted(fake_llm) == evaluated(fake_llm) == [UNFOCUSED]
    # The failing question and the threshold it needed are the saved ones
    [out] = await screened_out(api, failing="focus")
    assert out["title"] == "Barely in"
    assert out["screening_failed"] == [{"question": "focus", "score": 0.25, "threshold": 0.3}]
    # Back in with nothing run again: its Evaluation is of the same text
    assert (await save(api, title=0.4)).status_code == 204
    await run_queued_tasks()
    assert extracted(fake_llm) == [UNFOCUSED]
    assert "Barely in" in await listed(api, "inbox")


async def test_near_misses_are_ordered_and_later_postings_screened_by_the_saved_thresholds(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_decisions: FakeDecisions
) -> None:
    answers: dict[str, dict[str, Any]] = {
        "By title": {"title": noul(0.45)},
        "By location": {"location": noul(0.3)},
    }
    await screened(api, run_queued_tasks, fake_decisions, answers)
    assert [each["title"] for each in await screened_out(api)] == ["By title", "By location"]

    assert (await save(api, title=0.9, location=0.35)).status_code == 204
    answers["Later"] = {"title": noul(0.85)}
    await ingested(api, *(pulled(name, title=name) for name in answers))
    await run_queued_tasks()

    assert [each["title"] for each in await screened_out(api)] == [
        "By location",
        "Later",
        "By title",
    ]
    assert asked(fake_decisions) == [("Later", FIRST)]


async def test_extraction_waiting_its_turn_is_skipped_once_its_posting_screens_out(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,
    fake_llm: FakeLlm,
) -> None:
    async def tighten(_: str) -> None:
        if len(fake_llm.pipeline_extraction.calls) == 1:
            assert (await save(api, title=0.8)).status_code == 204

    fake_llm.pipeline_extraction.while_answering(tighten)
    answers = {"First": {}, "Second": {"title": noul(0.6)}}
    fake_decisions.decide_with(by_title(answers))
    await ingested(
        api,
        pulled("First", title="First", ats_published_at="2026-12-01T00:00:00Z"),
        pulled("Second", title="Second", ats_published_at="2026-10-01T00:00:00Z"),
    )
    await run_queued_tasks()

    assert evaluated(fake_llm) == ["First"]
    assert extracted(fake_llm) == ["First"]


# Focus checks


async def test_a_save_that_needs_focus_checks_is_refused_until_each_is_confirmed(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    queued_tasks: QueuedTasks,
    fake_decisions: FakeDecisions,
) -> None:
    near = {"title": noul(0.45)}
    answers: dict[str, dict[str, Any]] = {NEAR: near}
    ids = await screened(api, run_queued_tasks, fake_decisions, answers)
    previewed = (await preview(api, title=0.4))["focus_checks"]
    # Another is screened between the preview and the save
    answers["Later"] = near
    await ingested(api, pulled(NEAR, title=NEAR), pulled("Later", title="Later"))
    await run_queued_tasks()
    fake_decisions.calls.clear()
    before = await board_postings(api)

    refused = await save(api, title=0.4, confirmed=previewed)

    assert refused.status_code == 409
    assert "1 Focus check you have not confirmed" in refused.json()["detail"]
    assert (await save(api, title=0.4)).status_code == 409
    assert (await screening(api))["posting_thresholds"] == DEFAULTS
    assert await board_postings(api) == before
    assert await queued_tasks() == []
    # Previewed again, both are confirmed, along with one that needs none any more
    again = (await preview(api, title=0.4))["focus_checks"]
    assert sorted(again) == sorted([ids[NEAR], before["Later"]["id"]])
    assert (await save(api, title=0.4, confirmed=[*again, 999_999])).status_code == 204


async def test_a_confirmed_focus_check_asks_the_focuses_alone_and_one_that_passes_goes_on(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,
    fake_llm: FakeLlm,
    settings: Settings,
) -> None:
    await rules(api, [title(DATA, focuses=[BACKEND, PLATFORM]), title(STAFF)])
    ids = await screened(
        api,
        run_queued_tasks,
        fake_decisions,
        {
            FITS: {"title": noul(0.45), "focus_1": noul(0.1), "focus_2": noul(0.6)},
            NEAR: {"title": noul(0.41), "focus_1": noul(0.1), "focus_2": noul(0.05)},
            "In": {},
        },
    )
    screening_calls = len(calls(settings, "screening"))
    fake_llm.pipeline_extraction.calls.clear()
    fake_llm.evaluation.calls.clear()

    assert sorted(await confirm(api, title=0.4)) == sorted([ids[FITS], ids[NEAR]])

    # Until its check passes, it is no pass
    waiting = await posting(api, FITS)
    assert (waiting["screened_in"], waiting["focus_check_due"]) == (False, True)
    assert (await screening(api))["waiting"] == 2
    assert (await preview(api, title=0.4))["focus_checks"] == []
    assert (await preview(api, title=0.4))["focus_checks_waiting"] == 2

    await run_queued_tasks()

    # The first request is never asked again
    questions = {"focus_1", "focus_2"}
    assert sorted(asked(fake_decisions)) == [(FITS, questions), (NEAR, questions)]
    fits, near = await posting(api, FITS), await posting(api, NEAR)
    assert (fits["screened_in"], fits["focus_check_due"]) == (True, False)
    assert (near["screened_in"], near["focus_check_due"]) == (False, False)
    # Its other scores and its Target Title are those it had
    assert fits["matched_target_title"] == DATA
    assert (fits["screening_scores"]["title"], fits["screening_scores"]["location"]) == (0.45, 0.9)
    assert [focus["score"] for focus in fits["screening_scores"]["focuses"]] == [0.1, 0.6]
    assert near["screening_failed"] == [{"question": "focus", "score": 0.1, "threshold": 0.2}]
    assert extracted(fake_llm) == evaluated(fake_llm) == [FITS]
    # Each a call of its own, recorded as automatic work
    recorded = calls(settings, "screening")[screening_calls:]
    assert [(call["automatic"], call["outcome"]) for call in recorded] == [(True, "ok")] * 2
    assert (await screening(api))["waiting"] == 0
    # The scores are kept: loosening the Focus needs no more checks
    assert (await preview(api, title=0.4, focus=0.1))["screen_in"] == 1
    assert (await save(api, title=0.4, focus=0.1)).status_code == 204
    await run_queued_tasks()
    assert len(fake_decisions.calls) == 2
    assert (await posting(api, NEAR))["screened_in"] is True


async def test_a_posting_with_no_description_is_counted_apart_and_never_passes_or_is_checked(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,
    fake_llm: FakeLlm,
) -> None:
    fake_decisions.decide_with(by_title({"Thin": {"title": noul(0.45)}}))
    await ingested(
        api,
        pulled("Thin", title="Thin", description=""),
        pulled("Thin and in", title="Thin and in", description=""),
    )
    await run_queued_tasks()
    fake_decisions.calls.clear()
    # Passing title and location alone is no pass where a Focus applies
    assert (await posting(api, "Thin and in"))["screened_in"] is False

    found = await preview(api, title=0.4)
    assert (found["newly_pass"], found["need_description"]) == (1, 1)
    assert (found["screen_in"], found["focus_checks"]) == (0, [])
    assert (await save(api, title=0.4)).status_code == 204
    await run_queued_tasks()

    assert fake_decisions.calls == []
    assert (await posting(api, "Thin"))["screened_in"] is False
    assert extracted(fake_llm) == []
    # Once its description comes, its text is a new one, screened whole
    await ingested(api, pulled("Thin", title="Thin", description="Build APIs."))
    await run_queued_tasks()
    assert asked(fake_decisions) == [("Thin", FIRST), ("Thin", FOCUS_ONLY)]
    assert (await posting(api, "Thin"))["screened_in"] is True


async def test_a_focus_check_that_fails_is_retried_alone_and_clears_nothing_until_it_passes(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,
    fake_llm: FakeLlm,
) -> None:
    await screened(api, run_queued_tasks, fake_decisions, {NEAR: {"title": noul(0.45)}})
    put_off = Failure("rate_limited", "Held back for the pacing", put_off_for=0.0)
    fake_decisions.respond_with(put_off, Failure("error", "Google answered 500"), {})
    await confirm(api, title=0.4)
    await run_queued_tasks()

    assert asked(fake_decisions) == [(NEAR, FOCUS_ONLY)] * 3
    assert (await posting(api, NEAR))["screened_in"] is True
    assert extracted(fake_llm) == [NEAR]


async def test_a_focus_check_google_rejects_leaves_the_posting_screened_out(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,
    fake_llm: FakeLlm,
    settings: Settings,
) -> None:
    await screened(api, run_queued_tasks, fake_decisions, {NEAR: {"title": noul(0.45)}})
    fake_decisions.respond_with(Failure("rejected", "Google rejected the request"))
    await confirm(api, title=0.4)
    await run_queued_tasks()
    await screen_now(settings)  # the next look
    await run_queued_tasks()

    # Not asked again: the same request would fail the same way
    assert asked(fake_decisions) == [(NEAR, FOCUS_ONLY)]
    out = await posting(api, NEAR)
    assert (out["screened_in"], out["focus_check_due"]) == (False, True)
    assert extracted(fake_llm) == []
    [listed_out] = await screened_out(api)
    assert listed_out["title"] == NEAR

    fake_decisions.respond_with({})
    await add_google_key(api)
    await run_queued_tasks()
    assert asked(fake_decisions) == [(NEAR, FOCUS_ONLY)] * 2
    assert (await posting(api, NEAR))["screened_in"] is True


async def test_a_failure_from_before_the_posting_was_screened_holds_no_focus_check_back(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,
    settings: Settings,
) -> None:
    fake_decisions.respond_with(Failure("error", "Google answered 500"))
    await ingested(api, pulled(NEAR, title=NEAR))
    await run_queued_tasks()
    run_sql(settings, "UPDATE screening_runs SET finished_at = finished_at - interval '61 minutes'")
    fake_decisions.respond_with({"title": noul(0.45)})
    await screen_now(settings)
    await run_queued_tasks()
    # As if the failure was within the hour in which it is not tried again
    run_sql(settings, "UPDATE screening_runs SET finished_at = now() WHERE status = 'failed'")
    fake_decisions.calls.clear()

    await confirm(api, title=0.4)
    await run_queued_tasks()

    assert asked(fake_decisions) == [(NEAR, FOCUS_ONLY)]


async def test_a_focus_check_waits_for_googles_account_and_then_asks_the_focuses_alone(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_decisions: FakeDecisions
) -> None:
    await screened(api, run_queued_tasks, fake_decisions, {NEAR: {"title": noul(0.45)}})
    fake_decisions.respond_with(Failure("account", "Google refuses calls: billing"))
    await confirm(api, title=0.4)
    await run_queued_tasks()
    [wait] = (await api.get("/api/waits")).json()
    assert (wait["provider"], wait["waiting_postings"]) == ("google", 1)
    assert (await posting(api, NEAR))["screened_in"] is False

    fake_decisions.respond_with({})
    await try_again(api)
    await run_queued_tasks()

    assert asked(fake_decisions) == [(NEAR, FOCUS_ONLY)] * 2
    assert (await posting(api, NEAR))["screened_in"] is True


async def test_evaluate_anyway_goes_ahead_while_a_focus_check_waits(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,
    fake_llm: FakeLlm,
) -> None:
    await screened(
        api, run_queued_tasks, fake_decisions, {NEAR: {"title": noul(0.45), "focus_1": noul(0.0)}}
    )
    await confirm(api, title=0.4)
    await evaluated_anyway(api, NEAR)
    await run_queued_tasks()

    found = await posting(api, NEAR)
    assert (found["screened_in"], found["evaluate_anyway"]) == (False, True)
    assert evaluated(fake_llm) == [NEAR]
    assert await listed(api, "inbox") == [NEAR]


# Changes while a Focus check is queued, or being answered


async def test_a_focus_check_no_longer_needed_as_its_turn_comes_is_never_made(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,
    settings: Settings,
) -> None:
    ids = await screened(api, run_queued_tasks, fake_decisions, {NEAR: {"title": noul(0.45)}})
    await confirm(api, title=0.4)
    await screen_now(settings)  # queued, not yet run
    assert (await save(api)).status_code == 204  # back to the defaults
    await run_queued_tasks()

    assert fake_decisions.calls == []
    found = await posting(api, NEAR)
    assert (found["screened_in"], found["focus_check_due"]) == (False, False)
    # Loosened again, it is a new check to confirm
    assert (await preview(api, title=0.4))["focus_checks"] == [ids[NEAR]]
    assert (await save(api, title=0.4)).status_code == 409


async def test_a_posting_edited_while_its_focus_check_is_queued_is_screened_whole(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,
    settings: Settings,
) -> None:
    answers: dict[str, dict[str, Any]] = {NEAR: {"title": noul(0.45)}, "Chef": {"title": noul(0)}}
    await screened(api, run_queued_tasks, fake_decisions, answers)
    await confirm(api, title=0.4)
    await screen_now(settings)
    await ingested(api, pulled(NEAR, title="Chef"))
    await run_queued_tasks()

    assert asked(fake_decisions) == [("Chef", FIRST)]
    found = await posting(api, NEAR)
    assert (found["screened_in"], found["focus_check_due"]) == (False, False)


async def test_new_screening_rules_while_a_focus_check_is_queued_screen_the_posting_whole(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,
    settings: Settings,
) -> None:
    await screened(api, run_queued_tasks, fake_decisions, {NEAR: {"title": noul(0.45)}})
    await confirm(api, title=0.4)
    await screen_now(settings)
    await rules(api, [title(STAFF)])
    await run_queued_tasks()

    assert asked(fake_decisions) == [(NEAR, FIRST)]
    assert (await posting(api, NEAR))["screened_in"] is True


async def test_thresholds_tightened_while_google_answers_judge_the_answer(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,
    fake_llm: FakeLlm,
) -> None:
    await screened(api, run_queued_tasks, fake_decisions, {NEAR: {"title": noul(0.45)}})
    saved: list[int] = []

    async def tighten(_: DecisionRequest) -> None:
        saved.append((await save(api)).status_code)

    fake_decisions.while_answering(tighten)
    await confirm(api, title=0.4)
    await run_queued_tasks()

    assert saved == [204]
    found = await posting(api, NEAR)
    assert (found["screened_in"], found["focus_check_due"]) == (False, False)
    assert extracted(fake_llm) == []
    # What was paid for is kept: it screens in at once when loosened again
    again = await preview(api, title=0.4)
    assert (again["screen_in"], again["focus_checks"]) == (1, [])


@pytest.mark.parametrize("change", ["text", "rules", "model"])
async def test_an_answer_about_what_changed_since_never_clears_the_posting(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,
    fake_llm: FakeLlm,
    settings: Settings,
    change: str,
) -> None:
    await screened(api, run_queued_tasks, fake_decisions, {NEAR: {"title": noul(0.45)}})
    changed: list[bool] = []

    async def while_answering(_: DecisionRequest) -> None:
        if changed:
            return
        changed.append(True)
        if change == "text":
            await ingested(api, pulled(NEAR, title=NEAR, description="Bake bread."))
        elif change == "rules":
            await rules(api, [title(DATA, focuses=[PLATFORM])])
        else:
            await switch(api, D1)

    fake_decisions.while_answering(while_answering)
    await confirm(api, title=0.4)
    await screen_now(settings)

    def decide(request: DecisionRequest) -> dict[str, Any]:
        # A pass for the check under way; whatever is asked afterwards is a clear no
        return {} if set(request.questions) == FOCUS_ONLY else {"title": noul(0.0)}

    fake_decisions.decide_with(decide)
    await run_queued_tasks()
    assert changed == [True]
    assert (await posting(api, NEAR))["screened_in"] is not True
    await screen_now(settings)  # the next look
    await run_queued_tasks()

    assert asked(fake_decisions) == [(NEAR, FOCUS_ONLY), (NEAR, FIRST)]
    assert (await posting(api, NEAR))["screening_scores"]["title"] == 0.0
    assert extracted(fake_llm) == []


async def test_a_change_waits_for_a_result_being_stored_by_the_settings_before_it(
    api: httpx.AsyncClient, runtime: Runtime
) -> None:
    """A run that has read the settings to store its result holds back a save, which then
    judges that result too, rather than miss it."""
    async with runtime.sessions.begin() as storing:
        await screening_settings.read(storing, owner_id=LOCAL_USER_ID, lock=True)
        switching = asyncio.create_task(switch(api, D1))
        saving = asyncio.create_task(save(api, title=0.6))
        done, _ = await asyncio.wait({switching, saving}, timeout=0.3)
        assert not done
    await switching
    await saving
    assert (await screening(api))["model"] == D1


# Closed postings


async def test_a_posting_that_reopens_stands_by_the_thresholds_saved_while_it_was_closed(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,
    fake_llm: FakeLlm,
) -> None:
    answers: dict[str, dict[str, Any]] = {
        "Barely in": {"title": noul(0.6)},
        UNFOCUSED: {"title": noul(0.45), "target_title": ON_STAFF},
        "Stays": {},
    }
    await screened(api, run_queued_tasks, fake_decisions, answers)
    fake_llm.pipeline_extraction.calls.clear()
    await ingested(api, pulled("Stays", title="Stays"))  # the others close

    assert (await save(api, title=0.7)).status_code == 204
    assert (await posting(api, "Barely in"))["screened_in"] is False
    found = await preview(api, title=0.4)
    assert (found["screen_in"], found["newly_pass"]) == (0, 0)
    assert (await save(api, title=0.4)).status_code == 204
    await run_queued_tasks()
    assert extracted(fake_llm) == []  # still closed
    await ingested(api, *(pulled(name, title=name) for name in answers))
    assert (await posting(api, UNFOCUSED))["screened_in"] is True
    assert fake_decisions.calls == []


# The Discovery thresholds


async def test_the_discovery_thresholds_are_saved_and_change_nothing_else(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    queued_tasks: QueuedTasks,
    fake_decisions: FakeDecisions,
) -> None:
    await screened(api, run_queued_tasks, fake_decisions, {NEAR: {"title": noul(0.45)}, "In": {}})
    postings, entries = await board_postings(api), await watchlist(api)

    response = await api.put(
        "/api/screening/discovery-thresholds",
        json={"aggregator": 0.3, "it_services": 0.9, "model": D2},
    )

    assert response.status_code == 204
    status = await screening(api)
    assert status["discovery_thresholds"] == {"aggregator": 0.3, "it_services": 0.9}
    assert status["posting_thresholds"] == DEFAULTS
    assert await queued_tasks() == []
    await run_queued_tasks()
    assert fake_decisions.calls == []
    assert await board_postings(api) == postings
    assert await watchlist(api) == entries
    # And saving the posting ones keeps them
    assert (await save(api, title=0.6)).status_code == 204
    assert (await screening(api))["discovery_thresholds"]["aggregator"] == 0.3


# Switching the model


async def test_switching_the_model_resets_every_threshold_and_screens_open_postings_again(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,
    fake_llm: FakeLlm,
) -> None:
    answers: dict[str, dict[str, Any]] = {"In": {}, "Out": {"title": noul(0.1)}, "Closes": {}}
    await screened(api, run_queued_tasks, fake_decisions, answers)
    await ingested(api, pulled("In", title="In"), pulled("Out", title="Out"))
    assert (await save(api, title=0.6, focus=0.5)).status_code == 204
    await api.put(
        "/api/screening/discovery-thresholds",
        json={"aggregator": 0.3, "it_services": 0.9, "model": D2},
    )
    fake_llm.connections.clear()
    fake_llm.evaluation.calls.clear()

    await switch(api, D1)

    status = await screening(api)
    assert status["model"] == D1
    assert status["posting_thresholds"] == {"title": 0.3, "location": 0.4, "focus": 0.1}
    assert status["discovery_thresholds"] == DISCOVERY_DEFAULTS
    assert (status["waiting"], status["unscreened"]) == (2, 0)
    # The earlier model's scores are no ground for a preview
    assert (await preview(api, title=0.05))["to_screen"] == 2

    answers["Out"] = {"title": noul(0.35), "focus_1": noul(0.1)}  # a pass by this model's
    await run_queued_tasks()

    assert sorted(asked(fake_decisions)) == [
        ("In", FIRST),
        ("In", FOCUS_ONLY),
        ("Out", FIRST),
        ("Out", FOCUS_ONLY),
    ]
    assert {choice.model for choice, _ in fake_llm.connections if choice.provider == "google"} == {
        D1
    }
    assert (await posting(api, "Out"))["screened_in"] is True
    # Evaluated already on the same text, the other is not evaluated again
    assert evaluated(fake_llm) == ["Out"]
    assert (await screening(api))["waiting"] == 0


async def test_choosing_the_model_in_use_changes_nothing_and_an_unknown_one_is_refused(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_decisions: FakeDecisions
) -> None:
    await screened(api, run_queued_tasks, fake_decisions, {"In": {}})
    assert (await save(api, title=0.6)).status_code == 204

    await switch(api, D2)
    refused = await api.put("/api/screening/model", json={"model": "gemini-decision-9"})
    await run_queued_tasks()

    assert refused.status_code == 422
    assert (await screening(api))["posting_thresholds"]["title"] == 0.6
    assert fake_decisions.calls == []


async def test_thresholds_chosen_for_a_model_switched_away_from_are_refused(
    api: httpx.AsyncClient,
) -> None:
    await switch(api, D1)

    assert (await save(api, title=0.6)).status_code == 409
    discovery = await api.put(
        "/api/screening/discovery-thresholds", json={**DISCOVERY_DEFAULTS, "model": D2}
    )
    assert discovery.status_code == 409
    assert (await screening(api))["posting_thresholds"]["title"] == 0.3


async def test_work_an_earlier_models_scores_cleared_waits_for_the_new_screening(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,
    fake_llm: FakeLlm,
) -> None:
    """The model is switched while a posting that screened in is extracted: neither it nor
    the one waiting its turn is evaluated unless the new model screens it in."""
    answers: dict[str, dict[str, Any]] = {"First": {}, "Second": {}}

    async def switch_once(_: str) -> None:
        if len(fake_llm.pipeline_extraction.calls) > 1:
            return
        answers.update({"First": {"title": noul(0.0)}, "Second": {"title": noul(0.0)}})
        await switch(api, D1)

    fake_llm.pipeline_extraction.while_answering(switch_once)
    fake_decisions.decide_with(by_title(answers))
    await ingested(api, *(pulled(name, title=name) for name in answers))
    await run_queued_tasks()

    assert len(extracted(fake_llm)) == 1
    assert evaluated(fake_llm) == []
    assert {each["screened_in"] for each in (await board_postings(api)).values()} == {False}


async def test_screening_held_for_the_earlier_model_is_replaced_by_the_new_ones(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,
    fake_llm: FakeLlm,
    settings: Settings,
) -> None:
    fake_decisions.respond_with(Failure("account", "Google refuses calls: billing"))
    await ingested(api, pulled("p1"), pulled("p2"))
    await run_queued_tasks()
    [wait] = (await api.get("/api/waits")).json()
    assert wait["waiting_postings"] == 2

    await switch(api, D1)
    await run_queued_tasks()
    [wait] = (await api.get("/api/waits")).json()
    assert wait["waiting_postings"] == 2
    fake_llm.connections.clear()
    fake_decisions.respond_with({})
    await try_again(api)
    await run_queued_tasks()

    assert {choice.model for choice, _ in fake_llm.connections if choice.provider == "google"} == {
        D1
    }
    assert {each["screened_in"] for each in (await board_postings(api)).values()} == {True}
    assert (await api.get("/api/waits")).json() == []


# Upgrading


async def test_postings_screened_before_their_model_was_kept_are_not_screened_again(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,
    settings: Settings,
) -> None:
    ids = await screened(
        api, run_queued_tasks, fake_decisions, {NEAR: {"title": noul(0.45)}, "In": {}}
    )
    before = await board_postings(api)
    migrations.downgrade(settings.database_url, "0037")
    run_sql(
        settings,
        "INSERT INTO screening_models (owner_id, model) VALUES (%(owner)s, %(model)s)",
        model=D2,
    )

    migrations.upgrade(settings.database_url)

    status = await screening(api)
    assert (status["waiting"], status["posting_thresholds"]) == (0, DEFAULTS)
    assert await board_postings(api) == before
    assert (await preview(api, title=0.4))["focus_checks"] == [ids[NEAR]]


async def test_a_pass_that_skipped_its_focus_check_for_want_of_a_description_ends_on_upgrade(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,
    settings: Settings,
) -> None:
    fake_decisions.decide_with(by_title({UNFOCUSED: {"target_title": ON_STAFF}}))
    await ingested(
        api,
        pulled("focused", title=FITS, description=""),
        pulled("none to ask", title=UNFOCUSED, description=""),
        pulled("checked", title="Checked"),
    )
    await run_queued_tasks()
    fake_decisions.calls.clear()
    migrations.downgrade(settings.database_url, "0037")
    run_sql(settings, "UPDATE job_postings SET screened_in = true")  # as it was judged then

    migrations.upgrade(settings.database_url)
    await screen_now(settings)
    await run_queued_tasks()

    found = await board_postings(api)
    assert {name: each["screened_in"] for name, each in found.items()} == {
        "focused": False,
        "none to ask": True,
        "checked": True,
    }
    assert found["focused"]["screening_scores"] is not None
    assert fake_decisions.calls == []
    assert (await preview(api))["screen_out"] == 0


# Screening Rules changed around a threshold change


async def test_a_pass_by_rules_changed_since_clears_nothing_while_the_new_screening_waits(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,
    fake_llm: FakeLlm,
) -> None:
    await screened(
        api,
        run_queued_tasks,
        fake_decisions,
        {NEAR: {"title": noul(0.45), "target_title": other()}},
    )
    await confirm(api, title=0.4)  # screens in at once, its extraction queued
    fake_decisions.respond_with(Failure("rejected", "Google rejected the request"))

    await rules(api, [title(DATA, focuses=[PLATFORM])])
    await run_queued_tasks()

    assert extracted(fake_llm) == []
    assert evaluated(fake_llm) == []


async def test_rules_put_back_after_a_threshold_change_leave_no_earlier_verdict(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,
    settings: Settings,
) -> None:
    """The thresholds change while other rules are in force and nothing has been screened by
    them; then the first rules come back."""
    before = [title(DATA, focuses=[BACKEND]), title(STAFF)]
    await screened(
        api,
        run_queued_tasks,
        fake_decisions,
        {NEAR: {"title": noul(0.45)}, FITS: {"title": noul(0.6)}},
    )
    fake_decisions.respond_with(Failure("error", "Google answered 500"))
    await confirm(api, title=0.4)  # NEAR is due its Focus check
    await rules(api, [title(STAFF)])
    assert (await save(api, title=0.7)).status_code == 204
    await rules(api, before)

    waiting = await posting(api, NEAR)
    assert waiting["focus_check_due"] is False
    assert (await screening(api))["waiting"] == 2
    fake_decisions.decide_with(by_title({NEAR: {"title": noul(0.45)}, FITS: {"title": noul(0.6)}}))
    await run_queued_tasks()
    await screen_now(settings)
    await run_queued_tasks()

    found = await board_postings(api)
    assert {each["screened_in"] for each in found.values()} == {False}
    assert (await screening(api))["waiting"] == 0


# Between a run's two requests


@pytest.mark.parametrize("change", ["thresholds", "text", "rules", "model", "closed"])
async def test_the_focuses_are_not_asked_once_a_change_makes_the_request_needless(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,
    settings: Settings,
    change: str,
) -> None:
    changed: list[bool] = []

    async def while_answering(_: DecisionRequest) -> None:
        if changed:
            return
        changed.append(True)
        match change:
            case "thresholds":
                assert (await save(api, title=0.95)).status_code == 204
            case "text":
                await ingested(api, pulled(FITS, title=FITS, description="Bake bread."))
            case "rules":
                await rules(api, [title(DATA, focuses=[PLATFORM])])
            case "model":
                await switch(api, D1)
            case "closed":
                await ingested(api)

    fake_decisions.while_answering(while_answering)
    await ingested(api, pulled(FITS, title=FITS))
    await screen_now(settings)
    # The answer under way is a pass; whatever is asked after it, a clear no
    fake_decisions.decide_with(
        lambda _: {} if len(fake_decisions.calls) == 1 else {"title": noul(0.0)}
    )
    await run_queued_tasks()
    await screen_now(settings)
    await run_queued_tasks()

    again = [] if change in ("thresholds", "closed") else [(FITS, FIRST)]
    assert asked(fake_decisions) == [(FITS, FIRST), *again]
    found = (await board_postings(api))[FITS]
    # A closed posting's check is made if it reopens
    assert (found["screened_in"], found["focus_check_due"]) == (False, change == "closed")
    # Its first request was paid for, and counts
    assert len(decisions_calls(settings)) == 1 + len(again)


# Failures that no longer hold a posting back


async def test_a_failure_before_the_model_was_switched_and_back_holds_nothing_back(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,
) -> None:
    fake_decisions.respond_with(Failure("rejected", "Google rejected the request"))
    await ingested(api, pulled(FITS, title=FITS))
    await run_queued_tasks()
    assert (await posting(api, FITS))["screened_in"] is None

    await switch(api, D1)
    await switch(api, D2)
    fake_decisions.respond_with({})
    await run_queued_tasks()

    assert (await posting(api, FITS))["screened_in"] is True


async def test_a_posting_whose_focuses_failed_is_judged_on_the_scores_it_has(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,
    fake_llm: FakeLlm,
    settings: Settings,
) -> None:
    def decide(request: DecisionRequest) -> Any:
        if set(request.questions) == FOCUS_ONLY:
            return Failure("rejected", "Google rejected the request")
        return {"title": noul(0.6)}

    fake_decisions.decide_with(decide)
    await ingested(api, pulled(NEAR, title=NEAR))
    await run_queued_tasks()
    await screen_now(settings)
    await run_queued_tasks()
    first = [(NEAR, FIRST), (NEAR, FOCUS_ONLY)]
    assert asked(fake_decisions) == first
    found = await posting(api, NEAR)
    assert (found["screened_in"], found["focus_check_due"]) == (False, True)
    assert found["screening_scores"]["title"] == 0.6
    looked = await preview(api, title=0.7)
    assert (looked["to_screen"], looked["focus_checks_waiting"]) == (0, 0)
    assert (await preview(api, location=0.3))["focus_checks_waiting"] == 1

    assert (await save(api, title=0.7)).status_code == 204
    await screen_now(settings)
    await run_queued_tasks()

    assert asked(fake_decisions) == first  # the scores it has are enough
    found = await posting(api, NEAR)
    assert (found["screened_in"], found["focus_check_due"]) == (False, False)
    assert (await screening(api))["waiting"] == 0
    assert extracted(fake_llm) == []


async def test_a_target_title_called_other_has_its_focuses_asked(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_decisions: FakeDecisions
) -> None:
    await rules(api, [title("other", focuses=[BACKEND])])
    fake_decisions.respond_with(
        {
            "title": noul(0.45),
            "target_title": ChoiceAnswer(
                choice="target_1", probabilities={"target_1": 0.9, "other": 0.1}
            ),
        }
    )
    await ingested(api, pulled("p1", title=NEAR))
    await run_queued_tasks()
    [check] = (await preview(api, title=0.4))["focus_checks"]
    found = await posting(api, "p1")
    assert (check, found["matched_target_title"]) == (found["id"], "other")
    assert found["screening_scores"]["target_title_probabilities"] == {"other": 0.9}

    await confirm(api, title=0.4)
    await run_queued_tasks()

    assert [questions for _, questions in asked(fake_decisions)] == [FIRST, FOCUS_ONLY]


# Changes undone while a call is under way


@pytest.mark.parametrize("change", ["text", "rules", "model"])
async def test_an_answer_never_revives_a_screening_withdrawn_by_a_change_undone_since(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,
    fake_llm: FakeLlm,
    settings: Settings,
    change: str,
) -> None:
    before = [title(DATA, focuses=[BACKEND]), title(STAFF)]
    await screened(api, run_queued_tasks, fake_decisions, {NEAR: {"title": noul(0.45)}})
    undone: list[bool] = []

    async def while_answering(_: DecisionRequest) -> None:
        if undone:
            return
        undone.append(True)
        match change:
            case "text":
                await ingested(api, pulled(NEAR, title=NEAR, description="Bake bread."))
                await ingested(api, pulled(NEAR, title=NEAR))
            case "rules":
                await rules(api, [title(STAFF)])
                await rules(api, before)
            case "model":
                await switch(api, D1)
                await switch(api, D2)

    fake_decisions.while_answering(while_answering)
    await confirm(api, title=0.4)
    await screen_now(settings)
    fake_decisions.decide_with(
        lambda request: {} if set(request.questions) == FOCUS_ONLY else {"title": noul(0.0)}
    )
    await run_queued_tasks()
    await screen_now(settings)
    await run_queued_tasks()

    assert asked(fake_decisions) == [(NEAR, FOCUS_ONLY), (NEAR, FIRST)]
    found = await posting(api, NEAR)
    assert (found["screened_in"], found["screening_scores"]["title"]) == (False, 0.0)
    assert extracted(fake_llm) == []


# Upgrading what was screened before


async def test_a_posting_cleared_by_rules_changed_before_the_upgrade_is_screened_before_it_goes_on(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,
    fake_llm: FakeLlm,
    settings: Settings,
) -> None:
    await ingested(api, pulled(FITS, title=FITS))
    await screen_now(settings)
    migrations.downgrade(settings.database_url, "0037")
    # As the app was: screened in by rules other than those of now, its extraction to come
    run_sql(
        settings,
        "UPDATE job_postings SET screened_in = true, screened_content_hash = content_hash,"
        " screened_rules_hash = 'earlier', screening_rules_version_id ="
        " (SELECT max(id) FROM screening_rules_versions), screening_scores = %(scores)s",
        scores=json.dumps(
            {
                "title": 0.9,
                "location": 0.9,
                "target_title": "other",
                "target_title_probabilities": {},
                "focuses": None,
            }
        ),
    )
    migrations.upgrade(settings.database_url)
    fake_decisions.respond_with(Failure("rejected", "Google rejected the request"))

    await screen_now(settings)
    await run_queued_tasks()

    assert asked(fake_decisions) == [(FITS, FIRST)]
    assert (extracted(fake_llm), evaluated(fake_llm)) == ([], [])
    assert (await posting(api, FITS))["screening_scores"]["title"] == 0.9


async def test_scores_that_may_be_of_a_target_title_called_other_are_asked_for_again_on_upgrade(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,
    settings: Settings,
) -> None:
    await rules(api, [title("other", focuses=[BACKEND])])
    await screened(api, run_queued_tasks, fake_decisions, {NEAR: {"title": noul(0.45)}})
    migrations.downgrade(settings.database_url, "0037")
    # As both were stored then
    run_sql(
        settings,
        "UPDATE job_postings SET matched_target_title = NULL,"
        " screening_scores = screening_scores - 'target_title_matched'",
    )
    migrations.upgrade(settings.database_url)

    found = await preview(api, title=0.4)
    assert (found["screen_in"], found["to_screen"]) == (0, 1)
    await screen_now(settings)
    await run_queued_tasks()
    assert asked(fake_decisions) == [(NEAR, FIRST)]
    assert len((await preview(api, title=0.4))["focus_checks"]) == 1


async def test_a_posting_never_goes_on_from_the_first_answer_of_another_like_it(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_decisions: FakeDecisions
) -> None:
    put_off = [Failure("rate_limited", "Held back for the pacing", put_off_for=0.0)]

    def decide(request: DecisionRequest) -> Any:
        return put_off.pop() if put_off and set(request.questions) == FOCUS_ONLY else {}

    fake_decisions.decide_with(decide)
    await ingested(api, pulled("p1", title=FITS), pulled("p2", title=FITS))  # the same but for ids
    await run_queued_tasks()

    # One is put off after its first answer; the other asks its own before that one goes on
    assert [questions for _, questions in asked(fake_decisions)] == [
        FIRST,
        FOCUS_ONLY,
        FIRST,
        FOCUS_ONLY,
        FOCUS_ONLY,
    ]
    assert {each["screened_in"] for each in (await board_postings(api)).values()} == {True}


@pytest.mark.parametrize("change", ["closed", "text"])
async def test_a_posting_changed_while_its_run_waits_for_a_save_is_read_again(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,
    settings: Settings,
    runtime: Runtime,
    change: str,
) -> None:
    await screened(api, run_queued_tasks, fake_decisions, {NEAR: {"title": noul(0.45)}})
    await confirm(api, title=0.4)
    await screen_now(settings)
    async with runtime.sessions.begin() as saving:
        await screening_settings.lock_for_change(saving, owner_id=LOCAL_USER_ID)
        running = asyncio.ensure_future(run_queued_tasks())
        done, _ = await asyncio.wait({running}, timeout=0.5)
        assert not done
        if change == "closed":
            await ingested(api)
        else:
            await ingested(api, pulled(NEAR, title=NEAR, description="Bake bread."))
    await running

    if change == "closed":
        assert asked(fake_decisions) == []
    else:
        assert asked(fake_decisions) == [(NEAR, FIRST), (NEAR, FOCUS_ONLY)]
        assert "Bake bread." in fake_decisions.calls[1].input


async def test_a_screening_that_failed_before_the_upgrade_is_tried_once_more(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,
    settings: Settings,
) -> None:
    fake_decisions.respond_with(Failure("rejected", "Google rejected the request"))
    await ingested(api, pulled(FITS, title=FITS))
    await run_queued_tasks()
    migrations.downgrade(settings.database_url, "0037")
    migrations.upgrade(settings.database_url)

    for _ in range(2):
        await screen_now(settings)
        await run_queued_tasks()

    assert asked(fake_decisions) == [(FITS, FIRST)] * 2


async def test_a_focus_check_confirmed_again_is_made_though_an_earlier_one_was_rejected(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,
    settings: Settings,
) -> None:
    await screened(api, run_queued_tasks, fake_decisions, {NEAR: {"title": noul(0.45)}})
    fake_decisions.respond_with(Failure("rejected", "Google rejected the request"))
    await confirm(api, title=0.4)
    await run_queued_tasks()
    assert (await save(api)).status_code == 204
    fake_decisions.respond_with({})

    checks = await confirm(api, title=0.4)
    await run_queued_tasks()

    assert len(checks) == 1
    assert asked(fake_decisions) == [(NEAR, FOCUS_ONLY)] * 2
    assert (await posting(api, NEAR))["screened_in"] is True
