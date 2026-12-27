"""Discovery's rejection gate: the board of a company Discovery found is checked on its first
pull, before anything of it is stored, by rules and by Google's Gemini Decisions API; through
the webapp's HTTP API against a real Postgres, with the fake Decisions API answering."""

import asyncio
import json
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import psycopg
import pytest
from board_helpers import board_postings, ingested, many, pulled, report, snapshot
from board_helpers import submit as submit_snapshot
from psycopg.rows import dict_row
from sqlalchemy.ext.asyncio import AsyncSession
from test_costs import costs, spent
from test_discovery import a_search, filed, result
from test_etl_api import etl_watchlist, report_adapters
from test_evaluations import write_career_profile
from test_llm_usage import queue_automatic
from test_screening import GOOGLE_KEY, add_google_key, noul, set_paid_tier
from test_screening_rules import location, saved, title
from test_search_runs import LEVER
from test_waits import (
    fifteen_minutes_pass,
    the_look_every_minute,
    tries_come_due,
    waiting,
)
from test_watchlist import WAVE_1, paste, watched, watchlist

from job_scout.board_checks import domain as board_checks
from job_scout.board_checks.models import BoardCheckRun
from job_scout.config import Settings
from job_scout.llm.decisions import DecisionRequest
from job_scout.llm.fake import FakeDecisions, FakeLlm
from job_scout.llm.interface import Failure
from job_scout.llm_runs import domain as llm_runs
from job_scout.model_prices.shipped import SHIPPED
from job_scout.runtime import Runtime
from job_scout.waits.models import Wait

RunTasks = Callable[[], Awaitable[None]]
type Pull = Callable[..., Awaitable[dict[str, Any]]]

D1, D2 = "gemini-decision-1", "gemini-decision-2"
NO_CREDIT = Failure("account", "Google refuses calls for the account: Billing is off")
NOTHING_STORED = {"new": 0, "changed": 0, "unchanged": 0, "reopened": 0, "closed": 0}


@pytest.fixture
def fake_decisions(fake_llm: FakeLlm) -> FakeDecisions:
    """Google's Decisions API, which finds every board to be an employer's, unless told
    otherwise."""
    scoring(fake_llm.decisions, 0.1, 0.1)
    return fake_llm.decisions


@pytest.fixture
async def api(client: httpx.AsyncClient, fake_decisions: FakeDecisions) -> httpx.AsyncClient:
    """The API with a Google key, after the ETL reported its Wave 1 adapters."""
    await report_adapters(client, *WAVE_1)
    await add_google_key(client)
    return client


@pytest.fixture
def pull(api: httpx.AsyncClient, run_queued_tasks: RunTasks) -> Pull:
    """Pull a board of these postings while the worker runs; what its snapshot came to."""

    async def pull(
        *postings: dict[str, Any], ats_board: str = "acme", **fields: Any
    ) -> dict[str, Any]:
        body = snapshot(*(postings or [pulled("p1")]), ats_board=ats_board, **fields)
        submitted = asyncio.create_task(submit_snapshot(api, body))
        while not submitted.done():
            await run_queued_tasks()
            await asyncio.sleep(0.01)
        response = await submitted
        assert response.status_code == 200, response.text
        came_to: dict[str, Any] = response.json()
        return came_to

    return pull


def scoring(decisions: FakeDecisions, aggregator: float, it_services: float) -> None:
    decisions.respond_with({"aggregator": noul(aggregator), "it_services": noul(it_services)})


def board_calls(decisions: FakeDecisions) -> list[DecisionRequest]:
    """The requests about boards, leaving Screening's out."""
    return [call for call in decisions.calls if "aggregator" in call.questions]


async def found(api: httpx.AsyncClient, *boards: str, **run: Any) -> None:
    """Discovery finds these Lever boards."""
    results = [result(f"https://jobs.lever.co/{board}") for board in boards or ("acme",)]
    await filed(api, await a_search(api), *results, **{"host": LEVER, **run})


async def entry(api: httpx.AsyncClient, ats_board: str = "acme") -> dict[str, Any]:
    (one,) = [each for each in await watchlist(api) if each["ats_board"] == ats_board]
    return one


async def add_anyway(api: httpx.AsyncClient, entry_id: int) -> httpx.Response:
    return await api.post(f"/api/watchlist/{entry_id}/add-anyway")


async def set_thresholds(
    api: httpx.AsyncClient, aggregator: float, it_services: float, model: str = D2
) -> None:
    response = await api.put(
        "/api/screening/discovery-thresholds",
        json={"aggregator": aggregator, "it_services": it_services, "model": model},
    )
    assert response.status_code == 204, response.text


async def switch_model(api: httpx.AsyncClient, model: str) -> None:
    response = await api.put("/api/screening/model", json={"model": model})
    assert response.status_code == 204, response.text


def rows(settings: Settings, query: str) -> list[dict[str, Any]]:
    """What no API shows."""
    with psycopg.connect(settings.database_url, row_factory=dict_row) as conn:
        return conn.execute(query).fetchall()


def runs(settings: Settings) -> list[dict[str, Any]]:
    return rows(settings, "SELECT * FROM board_check_runs ORDER BY id")


async def check_queued(settings: Settings) -> None:
    """Wait until a snapshot being submitted has queued its board's check."""
    async with asyncio.timeout(10):
        while not rows(
            settings,
            "SELECT id FROM procrastinate_jobs WHERE task_name = 'check_board' AND status = 'todo'",
        ):
            await asyncio.sleep(0.01)


async def given_up_on(api: httpx.AsyncClient, settings: Settings) -> None:
    """Submit a snapshot whose request ends once its board's check is queued, as when the webapp
    restarts."""
    submitted = asyncio.create_task(submit_snapshot(api, snapshot(pulled("p1"))))
    await check_queued(settings)
    submitted.cancel()
    with pytest.raises(asyncio.CancelledError):
        await submitted


def undecided(checked: dict[str, Any]) -> tuple[bool, bool, str]:
    """That an entry is still to be checked: nothing decided, not verified, active."""
    return checked["board_decision"] is None, not checked["verified"], checked["status"]


UNDECIDED = (True, True, "active")


# An accepted board


async def test_an_accepted_board_is_ingested_and_keeps_its_scores_model_and_thresholds(
    api: httpx.AsyncClient, pull: Pull, fake_decisions: FakeDecisions
) -> None:
    await found(api)
    scoring(fake_decisions, 0.39, 0.69)

    came_to = await pull(pulled("p1"), pulled("p2"), board_name="Acme Inc")

    assert came_to == {"board": "ingested", **NOTHING_STORED, "new": 2}
    assert set(await board_postings(api)) == {"p1", "p2"}
    acme = await entry(api)
    assert (acme["status"], acme["verified"], acme["last_pull_status"]) == ("active", True, "ok")
    assert acme["company_name"] == "Acme Inc"
    made = acme["board_decision"]
    assert made.pop("decided_at") is not None
    assert made == {
        "outcome": "accepted",
        "reason": None,
        "rule": None,
        "scores": {
            "model": D2,
            "aggregator_score": 0.39,
            "aggregator_threshold": 0.4,
            "it_services_score": 0.69,
            "it_services_threshold": 0.7,
        },
    }
    assert len(board_calls(fake_decisions)) == 1


async def test_both_questions_are_asked_in_one_request_over_a_json_summary_of_the_board(
    api: httpx.AsyncClient, pull: Pull, fake_decisions: FakeDecisions
) -> None:
    await found(api)
    raw = {"categories": {"department": "Engineering", "team": "Data"}}

    await pull(
        pulled("p1", title="Data Engineer - Austin, TX", raw_payload=raw, location_text="Austin"),
        pulled("p2", title="Data Engineer - Boston, MA", raw_payload=raw, location_text="Boston"),
        pulled("p3", title="Recruiter", description="x" * 5000, location_text=None),
        board_name="Acme Inc",
    )

    (call,) = board_calls(fake_decisions)
    assert set(call.questions) == {"aggregator", "it_services"}
    read = json.loads(call.input)
    openings = read.pop("description_openings")
    assert read == {
        "board_name": "Acme Inc",
        "posting_count": 3,
        "distinct_title_share": 0.667,
        "most_copied_title_count": 2,
        "department_count": 1,
        "top_titles": [
            "Data Engineer - Austin, TX (x1)",
            "Data Engineer - Boston, MA (x1)",
            "Recruiter (x1)",
        ],
        "sample_locations": ["Austin", "Boston"],
    }
    assert len(openings) == 3
    assert max(len(opening) for opening in openings) < 5000


async def test_a_board_that_gives_no_descriptions_is_still_checked(
    api: httpx.AsyncClient, pull: Pull, fake_decisions: FakeDecisions
) -> None:
    await found(api)

    came_to = await pull(pulled("p1", description=""))

    assert came_to["board"] == "ingested"
    (call,) = board_calls(fake_decisions)
    assert "description_openings" not in json.loads(call.input)


# A rejected board


@pytest.mark.parametrize(
    ("aggregator", "it_services", "reason"),
    [
        (0.4, 0.1, "Aggregator: scored 0.40, and 0.4 or more is rejected."),
        (0.1, 0.7, "IT Services Firm: scored 0.70, and 0.7 or more is rejected."),
        (
            0.95,
            0.8,
            "Aggregator: scored 0.95, and 0.4 or more is rejected."
            " IT Services Firm: scored 0.80, and 0.7 or more is rejected.",
        ),
    ],
)
async def test_a_board_with_a_score_at_its_threshold_is_rejected_and_nothing_of_it_is_stored(
    api: httpx.AsyncClient,
    pull: Pull,
    fake_decisions: FakeDecisions,
    aggregator: float,
    it_services: float,
    reason: str,
) -> None:
    await found(api)
    scoring(fake_decisions, aggregator, it_services)

    came_to = await pull(pulled("p1"), board_name="Acme Inc")

    assert came_to == {"board": "rejected", **NOTHING_STORED}
    assert await board_postings(api) == {}
    acme = await entry(api)
    assert (acme["status"], acme["company_name"]) == ("rejected_by_discovery", "Acme Inc")
    assert (acme["last_pull_status"], acme["last_pull_error"]) == ("ok", None)
    made = acme["board_decision"]
    assert (made["outcome"], made["reason"], made["rule"]) == ("rejected", reason, None)
    assert made["scores"] == {
        "model": D2,
        "aggregator_score": aggregator,
        "aggregator_threshold": 0.4,
        "it_services_score": it_services,
        "it_services_threshold": 0.7,
    }


async def test_a_rejected_company_is_never_pulled_checked_or_added_again(
    api: httpx.AsyncClient, pull: Pull, fake_decisions: FakeDecisions
) -> None:
    await found(api)
    scoring(fake_decisions, 0.9, 0.1)
    await pull()
    rejected = await entry(api)

    await found(api)  # its Search finds it again

    assert await watchlist(api) == [rejected]
    assert (await etl_watchlist(api)).json() == []
    assert (await submit_snapshot(api, snapshot(pulled("p1")))).status_code == 409
    assert (await report(api)).status_code == 409
    assert await watchlist(api) == [rejected]
    assert await board_postings(api) == {}
    assert len(board_calls(fake_decisions)) == 1


# The rules, which ask no model


@pytest.mark.parametrize("slug", ["acme-demo", "sandbox42", "AcmeTestOrg"])
async def test_a_board_named_as_a_test_board_is_rejected_with_no_call(
    api: httpx.AsyncClient, fake_decisions: FakeDecisions, slug: str
) -> None:
    await found(api, slug)
    (added,) = await watchlist(api)

    response = await submit_snapshot(api, snapshot(pulled("p1"), ats_board=added["ats_board"]))

    assert response.json() == {"board": "rejected", **NOTHING_STORED}
    made = (await entry(api, added["ats_board"]))["board_decision"]
    assert (made["outcome"], made["rule"], made["scores"]) == ("rejected", "test_board", None)
    assert made["reason"].startswith("Test board: the board's name contains \"")
    assert board_calls(fake_decisions) == []
    assert await board_postings(api) == {}


async def test_a_board_whose_descriptions_speak_of_a_testing_environment_is_rejected(
    api: httpx.AsyncClient, fake_decisions: FakeDecisions
) -> None:
    await found(api)
    board = [pulled("p1"), pulled("p2", description="This is a Testing\n Environment.")]

    response = await submit_snapshot(api, snapshot(*board))

    assert response.json()["board"] == "rejected"
    assert (await entry(api))["board_decision"]["rule"] == "test_board"
    assert board_calls(fake_decisions) == []


def with_wording(agency: int, of: int, wording: str) -> list[dict[str, Any]]:
    """A board of that many postings, of which some are worded so."""
    return [
        pulled(f"p{n}", description=wording if n < agency else "Build our own product.")
        for n in range(of)
    ]


@pytest.mark.parametrize(
    "wording",
    [
        "Our client is a bank in New York.",
        "We hire on behalf of our\nclient. About our client: a bank.",
        "A role with a confidential client.",
        "Corp-to-corp only.",
        "A contract to hire role.",
    ],
)
async def test_a_board_worded_as_an_agencys_is_rejected_with_no_call(
    api: httpx.AsyncClient, fake_decisions: FakeDecisions, wording: str
) -> None:
    await found(api)

    response = await submit_snapshot(api, snapshot(*with_wording(3, 20, wording)))

    assert response.json()["board"] == "rejected"  # 3 of 20 are 15%
    made = (await entry(api))["board_decision"]
    assert (made["rule"], made["scores"]) == ("agency_wording", None)
    assert made["reason"].startswith("Agency wording: 3 of 20 descriptions speak as an agency")
    assert board_calls(fake_decisions) == []
    assert await board_postings(api) == {}


@pytest.mark.parametrize(
    ("agency", "of", "wording"),
    [
        (2, 2, "Our client is a bank."),  # fewer than 3
        (3, 21, "Our client is a bank."),  # less than 15%
        (5, 5, "If contacted by a recruiting agency, tell us. We take no agency's candidates."),
        (5, 5, "You will work with our clients on their projects."),
    ],
)
async def test_a_board_short_of_the_agency_rule_is_left_to_its_scores(
    api: httpx.AsyncClient,
    pull: Pull,
    fake_decisions: FakeDecisions,
    agency: int,
    of: int,
    wording: str,
) -> None:
    await found(api)

    assert (await pull(*with_wording(agency, of, wording)))["board"] == "ingested"

    assert len(board_calls(fake_decisions)) == 1


async def test_a_posting_the_ats_lists_more_than_once_counts_once(
    api: httpx.AsyncClient, pull: Pull, fake_decisions: FakeDecisions
) -> None:
    await found(api)
    same = pulled("p1", description="Our client is a bank.")

    assert (await pull(same, same, same))["board"] == "ingested"

    (call,) = board_calls(fake_decisions)
    read = json.loads(call.input)
    assert (read["posting_count"], read["top_titles"]) == (1, ["Data Engineer (x1)"])


@pytest.mark.parametrize("departments", [5, "Data", None, [None, {"name": 5}], {"name": "Data"}])
async def test_departments_of_an_unknown_shape_count_as_none(
    api: httpx.AsyncClient, pull: Pull, fake_decisions: FakeDecisions, departments: Any
) -> None:
    await filed(api, await a_search(api), result("https://job-boards.greenhouse.io/acme"))
    raw = {"departments": departments}

    came_to = await pull(pulled("p1", raw_payload=raw), ats="greenhouse")

    assert came_to["board"] == "ingested"
    (call,) = board_calls(fake_decisions)
    assert json.loads(call.input)["department_count"] == 0


# Which boards are checked


async def test_a_company_the_user_pasted_is_never_checked(
    api: httpx.AsyncClient, fake_decisions: FakeDecisions
) -> None:
    await watched(api, "https://jobs.lever.co/acme-demo")

    await ingested(api, *with_wording(5, 5, "Our client is a bank."), ats_board="acme-demo")

    pasted = await entry(api, "acme-demo")
    assert (pasted["board_decision"], pasted["status"]) == (None, "active")
    assert board_calls(fake_decisions) == []


async def test_only_the_first_pull_is_checked(
    api: httpx.AsyncClient, pull: Pull, fake_decisions: FakeDecisions
) -> None:
    await found(api)
    await pull()
    accepted = (await entry(api))["board_decision"]
    scoring(fake_decisions, 0.9, 0.9)

    await ingested(api, *with_wording(5, 5, "Our client is a bank."))

    assert (await entry(api))["board_decision"] == accepted
    assert len(board_calls(fake_decisions)) == 1


async def test_a_company_pulled_before_there_was_a_gate_is_not_checked(
    api: httpx.AsyncClient, settings: Settings, pull: Pull, fake_decisions: FakeDecisions
) -> None:
    await found(api)
    await pull()
    with psycopg.connect(settings.database_url) as conn:
        conn.execute("UPDATE watchlist_entries SET board_decision = NULL")
    fake_decisions.calls.clear()

    await ingested(api, *with_wording(5, 5, "Our client is a bank."))

    assert (await entry(api))["board_decision"] is None
    assert board_calls(fake_decisions) == []


# What Settings change


async def test_a_new_board_is_decided_by_the_model_and_thresholds_in_settings(
    api: httpx.AsyncClient, pull: Pull, fake_llm: FakeLlm, fake_decisions: FakeDecisions
) -> None:
    await switch_model(api, D1)
    await set_thresholds(api, 0.6, 0.3, model=D1)
    await found(api, "accepted", "rejected")

    scoring(fake_decisions, 0.59, 0.29)
    assert (await pull(ats_board="accepted"))["board"] == "ingested"
    scoring(fake_decisions, 0.59, 0.3)  # exactly at the new threshold
    assert (await pull(ats_board="rejected"))["board"] == "rejected"

    for ats_board, it_services in (("accepted", 0.29), ("rejected", 0.3)):
        assert (await entry(api, ats_board))["board_decision"]["scores"] == {
            "model": D1,
            "aggregator_score": 0.59,
            "aggregator_threshold": 0.6,
            "it_services_score": it_services,
            "it_services_threshold": 0.3,
        }
    google = [(choice, key) for choice, key in fake_llm.connections if choice.provider == "google"]
    assert {(choice.model, key) for choice, key in google} == {(D1, GOOGLE_KEY)}


async def test_decided_boards_keep_their_decisions_and_evidence_whatever_settings_change(
    api: httpx.AsyncClient, pull: Pull, fake_decisions: FakeDecisions, run_queued_tasks: RunTasks
) -> None:
    await found(api, "accepted", "rejected", "acme-demo", "overridden")
    await pull(ats_board="accepted")
    await submit_snapshot(api, snapshot(pulled("p1"), ats_board="acme-demo"))
    scoring(fake_decisions, 0.5, 0.1)
    await pull(ats_board="rejected")
    await pull(ats_board="overridden")
    overridden = await entry(api, "overridden")
    assert (await add_anyway(api, overridden["id"])).status_code == 200
    before = {each["ats_board"]: each for each in await watchlist(api)}
    postings = await board_postings(api)
    fake_decisions.calls.clear()

    # Thresholds that would decide each the other way, and then another model
    await set_thresholds(api, 0.05, 0.05)
    await set_thresholds(api, 0.99, 0.99)
    await run_queued_tasks()
    assert fake_decisions.calls == []
    assert await board_postings(api) == postings
    await saved(api, [title("Baker")], [location("on-site in Rome", search_words=["Rome"])])
    await switch_model(api, D1)
    await run_queued_tasks()

    assert {each["ats_board"]: each for each in await watchlist(api)} == before
    await pull(ats_board="accepted")
    await pull(ats_board="overridden")
    after = {each["ats_board"]: each for each in await watchlist(api)}
    assert {name: each["board_decision"] for name, each in after.items()} == {
        name: each["board_decision"] for name, each in before.items()
    }
    assert {name: each["status"] for name, each in after.items()} == {
        "accepted": "active",
        "rejected": "rejected_by_discovery",
        "acme-demo": "rejected_by_discovery",
        "overridden": "active",
    }
    assert board_calls(fake_decisions) == []


async def test_a_check_under_way_is_decided_by_the_settings_it_began_with(
    api: httpx.AsyncClient, pull: Pull, fake_decisions: FakeDecisions
) -> None:
    await found(api)
    scoring(fake_decisions, 0.5, 0.1)

    async def change(request: DecisionRequest) -> None:
        await set_thresholds(api, 0.9, 0.9)

    fake_decisions.while_answering(change)

    assert (await pull())["board"] == "rejected"
    assert (await entry(api))["board_decision"]["scores"]["aggregator_threshold"] == 0.4


# The user's word goes before the gate's


async def test_a_rejected_company_added_anyway_is_ingested_on_its_next_pull_unchecked(
    api: httpx.AsyncClient, pull: Pull, fake_decisions: FakeDecisions
) -> None:
    await found(api)
    scoring(fake_decisions, 0.9, 0.9)
    await pull()
    rejected = await entry(api)

    response = await add_anyway(api, rejected["id"])

    assert response.status_code == 200
    assert response.json() == {**rejected, "status": "active"}
    assert [each["ats_board"] for each in (await etl_watchlist(api)).json()] == ["acme"]
    await ingested(api, pulled("p1"))
    assert set(await board_postings(api)) == {"p1"}
    acme = await entry(api)
    assert (acme["status"], acme["board_decision"]) == ("active", rejected["board_decision"])
    assert len(board_calls(fake_decisions)) == 1


async def test_a_company_a_rule_rejected_can_be_added_anyway(api: httpx.AsyncClient) -> None:
    await found(api, "acme-demo")
    await submit_snapshot(api, snapshot(pulled("p1"), ats_board="acme-demo"))

    assert (await add_anyway(api, (await entry(api, "acme-demo"))["id"])).status_code == 200

    await ingested(api, pulled("p1"), ats_board="acme-demo")


async def test_a_company_added_anyway_starts_its_count_of_failures_over(
    api: httpx.AsyncClient,
    settings: Settings,
    fake_decisions: FakeDecisions,
    run_queued_tasks: RunTasks,
) -> None:
    await found(api)
    for _ in range(6):
        await report(api)
    scoring(fake_decisions, 0.9, 0.9)
    await given_up_on(api, settings)
    await run_queued_tasks()
    assert (await add_anyway(api, (await entry(api))["id"])).status_code == 200

    await report(api)

    assert (await entry(api))["status"] == "active"


async def test_pasting_a_rejected_company_adds_it_anyway_too(
    api: httpx.AsyncClient, pull: Pull, fake_decisions: FakeDecisions
) -> None:
    await found(api)
    scoring(fake_decisions, 0.9, 0.9)
    await pull()
    rejected = await entry(api)

    pasted = await watched(api, "https://jobs.lever.co/acme")

    assert pasted == {**rejected, "status": "active"}
    await ingested(api, pulled("p1"))
    assert len(board_calls(fake_decisions)) == 1


async def test_only_a_rejected_company_can_be_added_anyway(
    api: httpx.AsyncClient, pull: Pull, fake_decisions: FakeDecisions
) -> None:
    watched_one = await watched(api, "https://jobs.lever.co/pasted")
    assert (await add_anyway(api, watched_one["id"])).status_code == 409
    assert (await add_anyway(api, 9999)).status_code == 404
    await found(api)
    scoring(fake_decisions, 0.9, 0.9)
    await pull()
    removed = await entry(api)
    assert (await api.delete(f"/api/watchlist/{removed['id']}")).status_code == 204

    assert (await add_anyway(api, removed["id"])).status_code == 404


async def test_pasting_a_company_discovery_has_not_decided_on_spares_it_the_check(
    api: httpx.AsyncClient, fake_decisions: FakeDecisions
) -> None:
    await found(api)

    await watched(api, "https://jobs.lever.co/acme")
    assert (await paste(api, "https://jobs.lever.co/acme")).status_code == 409  # watched now

    await ingested(api, pulled("p1"))
    acme = await entry(api)
    assert (acme["origin"], acme["board_decision"]) == ("discovery", None)
    assert board_calls(fake_decisions) == []


async def test_pasting_a_company_while_its_board_is_checked_takes_it_in_whatever_it_scores(
    api: httpx.AsyncClient, pull: Pull, fake_decisions: FakeDecisions
) -> None:
    await found(api)
    scoring(fake_decisions, 0.9, 0.9)

    async def act(request: DecisionRequest) -> None:
        await watched(api, "https://jobs.lever.co/acme")

    fake_decisions.while_answering(act)

    assert (await pull(pulled("p1")))["board"] == "ingested"
    acme = await entry(api)
    assert (acme["status"], acme["board_decision"]) == ("active", None)


async def test_removing_a_company_while_its_board_is_checked_stores_nothing(
    api: httpx.AsyncClient,
    settings: Settings,
    fake_decisions: FakeDecisions,
    run_queued_tasks: RunTasks,
) -> None:
    await found(api)
    entry_id = (await entry(api))["id"]

    async def act(request: DecisionRequest) -> None:
        assert (await api.delete(f"/api/watchlist/{entry_id}")).status_code == 204

    fake_decisions.while_answering(act)
    submitted = asyncio.create_task(submit_snapshot(api, snapshot(pulled("p1"))))
    while not submitted.done():
        await run_queued_tasks()
        await asyncio.sleep(0.01)

    assert (await submitted).status_code == 409
    assert await board_postings(api) == {}
    (removed,) = rows(settings, "SELECT * FROM watchlist_entries")
    assert (removed["status"], removed["board_decision"]) == ("active", None)


# A board that cannot be checked yet


async def test_with_no_google_key_a_board_stays_undecided_until_its_next_pull(
    client: httpx.AsyncClient, fake_decisions: FakeDecisions, pull: Pull
) -> None:
    await client.delete("/api/settings/providers/google/key")
    await found(client)

    came_to = (await submit_snapshot(client, snapshot(pulled("p1")))).json()

    assert came_to == {"board": "undecided", **NOTHING_STORED}
    acme = await entry(client)
    assert undecided(acme) == UNDECIDED
    assert (acme["last_pull_status"], acme["last_pull_error"]) == (
        "unchecked",
        board_checks.NO_KEY,
    )
    assert await board_postings(client) == {}
    assert board_calls(fake_decisions) == []

    await add_google_key(client)
    assert (await pull())["board"] == "ingested"
    acme = await entry(client)
    assert (acme["last_pull_status"], acme["last_pull_error"]) == ("ok", None)


async def test_with_no_google_key_the_rules_still_reject(client: httpx.AsyncClient) -> None:
    await report_adapters(client, *WAVE_1)
    await found(client, "acme-demo")

    response = await submit_snapshot(client, snapshot(pulled("p1"), ats_board="acme-demo"))

    assert response.json()["board"] == "rejected"


async def test_a_board_with_no_postings_stays_undecided(
    api: httpx.AsyncClient, fake_decisions: FakeDecisions
) -> None:
    await found(api)

    response = await submit_snapshot(api, snapshot())

    assert response.json() == {"board": "undecided", **NOTHING_STORED}
    acme = await entry(api)
    assert undecided(acme) == UNDECIDED
    assert acme["last_pull_error"] == board_checks.NO_POSTINGS
    assert board_calls(fake_decisions) == []


async def test_while_google_refuses_the_account_a_board_stays_undecided_and_nothing_is_stored(
    api: httpx.AsyncClient,
    settings: Settings,
    runtime: Runtime,
    pull: Pull,
    fake_decisions: FakeDecisions,
) -> None:
    await found(api, "acme", "second")
    fake_decisions.respond_with(NO_CREDIT)

    assert await pull() == {"board": "undecided", **NOTHING_STORED}
    # The next board is held by the same wait, with no call
    assert await pull(ats_board="second") == {"board": "undecided", **NOTHING_STORED}

    assert len(board_calls(fake_decisions)) == 1
    for ats_board in ("acme", "second"):
        one = await entry(api, ats_board)
        assert undecided(one) == UNDECIDED
        assert one["last_pull_status"] == "unchecked"
        assert NO_CREDIT.reason in one["last_pull_error"]
    assert await board_postings(api) == {}
    assert [(run["status"], run["summary"]) for run in runs(settings)] == [("skipped", None)] * 2
    assert [wait["reason"] for wait in await waiting(api)] == ["account"]

    # Once a try is due, the next board's check is the call tried, and lifts the wait
    await fifteen_minutes_pass(settings, runtime)
    scoring(fake_decisions, 0.1, 0.1)
    assert (await pull())["board"] == "ingested"
    assert await waiting(api) == []
    assert len(board_calls(fake_decisions)) == 2


def try_as_it_is_seen_waiting(
    monkeypatch: pytest.MonkeyPatch, settings: Settings, runtime: Runtime, fake_llm: FakeLlm
) -> asyncio.Event:
    """Have the worker's look queue the next board's check as the call tried for its wait, just
    after the snapshot's request saw that wait holding it, and once the event is set."""
    ready = asyncio.Event()
    read_wait = board_checks._wait_of
    looked = False

    async def raced(session: AsyncSession, run: BoardCheckRun) -> Wait | None:
        nonlocal looked
        if run.status == "waiting" and not looked:
            looked = True
            await ready.wait()
            tries_come_due(settings)
            await the_look_every_minute(runtime, fake_llm)()
        return await read_wait(session, run)

    monkeypatch.setattr(board_checks, "_wait_of", raced)
    return ready


async def test_a_check_queued_as_the_call_tried_for_its_wait_is_not_given_up_on(
    api: httpx.AsyncClient,
    settings: Settings,
    runtime: Runtime,
    pull: Pull,
    fake_llm: FakeLlm,
    fake_decisions: FakeDecisions,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await found(api)
    fake_decisions.respond_with(NO_CREDIT)
    await pull()
    scoring(fake_decisions, 0.1, 0.1)
    try_as_it_is_seen_waiting(monkeypatch, settings, runtime, fake_llm).set()

    assert (await pull())["board"] == "ingested"

    assert await waiting(api) == []


@pytest.mark.parametrize("ended_by", ["its request", "the look for expired ones", "the worker"])
async def test_a_check_that_ends_before_its_try_was_made_leaves_the_try_to_other_work(
    api: httpx.AsyncClient,
    settings: Settings,
    runtime: Runtime,
    pull: Pull,
    fake_llm: FakeLlm,
    fake_decisions: FakeDecisions,
    run_queued_tasks: RunTasks,
    monkeypatch: pytest.MonkeyPatch,
    ended_by: str,
) -> None:
    await found(api)
    await watched(api, "https://jobs.lever.co/pasted")
    fake_decisions.respond_with(NO_CREDIT)
    await pull(pulled("held"), ats_board="pasted")  # its Screening waits
    scoring(fake_decisions, 0.1, 0.1)
    fake_decisions.calls.clear()
    worker_gone = try_as_it_is_seen_waiting(monkeypatch, settings, runtime, fake_llm)
    give_up = board_checks._give_up

    async def too_late(session: AsyncSession, run: BoardCheckRun) -> str | None:
        if datetime.now(UTC) >= run.wanted_until:
            if ended_by == "the look for expired ones":
                await board_checks.let_go_of_expired(runtime.sessions)
            elif ended_by == "the worker":
                await run_queued_tasks()
        return await give_up(session, run)

    monkeypatch.setattr(board_checks, "_give_up", too_late)
    monkeypatch.setattr(board_checks, "ANSWER_WITHIN", timedelta(seconds=2))
    submitted = asyncio.create_task(submit_snapshot(api, snapshot(pulled("p1"))))
    await check_queued(settings)
    await run_queued_tasks()  # held by the wait, then queued as the call tried for it
    worker_gone.set()
    assert (await submitted).json()["board"] == "undecided"
    assert fake_decisions.calls == []

    await the_look_every_minute(runtime, fake_llm)()
    await run_queued_tasks()

    assert board_calls(fake_decisions) == []
    assert len(fake_decisions.calls) == 1  # the Screening held
    assert rows(settings, "SELECT * FROM waits") == []


async def test_a_try_put_off_by_the_pacing_as_its_check_expires_goes_to_other_work(
    api: httpx.AsyncClient,
    settings: Settings,
    runtime: Runtime,
    pull: Pull,
    fake_llm: FakeLlm,
    fake_decisions: FakeDecisions,
    run_queued_tasks: RunTasks,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await found(api)
    await watched(api, "https://jobs.lever.co/pasted")
    fake_decisions.respond_with(NO_CREDIT)
    await pull(pulled("held"), ats_board="pasted")  # its Screening waits
    fake_decisions.respond_with(Failure("rate_limited", "Held back", put_off_for=0.0), {})
    fake_decisions.calls.clear()
    try_as_it_is_seen_waiting(monkeypatch, settings, runtime, fake_llm).set()
    monkeypatch.setattr(board_checks, "ANSWER_WITHIN", timedelta(seconds=2))
    submitted = asyncio.create_task(submit_snapshot(api, snapshot(pulled("p1"))))

    async def expire(request: DecisionRequest) -> None:
        if "aggregator" in request.questions:
            await submitted  # it gives up while the pacing is asked
            await board_checks.let_go_of_expired(runtime.sessions)

    fake_decisions.while_answering(expire)
    while not submitted.done():
        await run_queued_tasks()
        await asyncio.sleep(0.01)
    assert (await submitted).json()["board"] == "undecided"
    assert [(run["status"], run["summary"]) for run in runs(settings)] == [("skipped", None)]

    await the_look_every_minute(runtime, fake_llm)()
    await run_queued_tasks()

    assert len(board_calls(fake_decisions)) == 1  # the one put off, never sent
    assert len(fake_decisions.calls) == 2  # and the Screening held
    assert rows(settings, "SELECT * FROM waits") == []


@pytest.mark.parametrize(
    ("score", "status", "outcome"),
    [(0.1, "active", "accepted"), (0.9, "rejected_by_discovery", "rejected")],
)
async def test_an_answer_that_comes_too_late_for_its_pull_still_decides(
    api: httpx.AsyncClient,
    settings: Settings,
    pull: Pull,
    fake_decisions: FakeDecisions,
    run_queued_tasks: RunTasks,
    monkeypatch: pytest.MonkeyPatch,
    score: float,
    status: str,
    outcome: str,
) -> None:
    await found(api)
    scoring(fake_decisions, score, 0.1)
    body = snapshot(pulled("p1"))
    with monkeypatch.context() as patched:
        patched.setattr(board_checks, "ANSWER_WITHIN", timedelta(seconds=1))
        submitted = asyncio.create_task(submit_snapshot(api, body))
        await check_queued(settings)

        async def answer_late(request: DecisionRequest) -> None:
            await submitted
            (run,) = runs(settings)  # still at its worker, with nothing of the board kept
            assert (run["status"], run["summary"]) == ("running", None)

        fake_decisions.while_answering(answer_late)
        await run_queued_tasks()

    assert (await submitted).json() == {"board": "undecided", **NOTHING_STORED}
    decided = await entry(api)
    assert (decided["status"], decided["board_decision"]["outcome"]) == (status, outcome)
    assert await board_postings(api) == {}
    # Sent again, the pull comes to the same
    assert (await submit_snapshot(api, body)).json() == {"board": "undecided", **NOTHING_STORED}
    assert await entry(api) == decided
    if outcome == "accepted":
        await ingested(api, pulled("p1"))
    assert len(board_calls(fake_decisions)) == 1


# Two pulls of a company at once, as when a pull whose connection dropped is made again


def held_up(monkeypatch: pytest.MonkeyPatch, *pull_ids: str) -> asyncio.Event:
    """Have the first request of each pull, once its check ended, go on only when the event is
    set."""
    go_on = asyncio.Event()
    wait_for = board_checks._wait_for
    holding = set(pull_ids)

    async def held(session: AsyncSession, task_queue: Any, run: BoardCheckRun) -> str:
        reason = await wait_for(session, task_queue, run)
        if run.pull_id in holding:
            holding.remove(run.pull_id)
            await go_on.wait()
        return reason

    monkeypatch.setattr(board_checks, "_wait_for", held)
    return go_on


@pytest.mark.parametrize("moment", ["waiting its turn", "starting", "under way"])
@pytest.mark.parametrize(("score", "outcome"), [(0.1, "accepted"), (0.9, "rejected")])
async def test_a_pull_that_comes_while_an_earlier_ones_check_is_under_way_leaves_the_board_to_it(
    api: httpx.AsyncClient,
    settings: Settings,
    fake_decisions: FakeDecisions,
    run_queued_tasks: RunTasks,
    monkeypatch: pytest.MonkeyPatch,
    score: float,
    outcome: str,
    moment: str,
) -> None:
    await found(api)
    scoring(fake_decisions, score, 0.1)
    later = snapshot(pulled("later"))
    came_to: list[dict[str, Any]] = []

    async def submit_later(*_: Any) -> None:
        if not came_to:
            came_to.append((await submit_snapshot(api, later)).json())

    still_wanted = board_checks.still_wanted

    async def starting(session: AsyncSession, run: BoardCheckRun) -> bool:
        await submit_later()  # its worker has it locked, and still queued
        return await still_wanted(session, run)

    earlier = asyncio.create_task(submit_snapshot(api, snapshot(pulled("earlier"))))
    await check_queued(settings)
    if moment == "waiting its turn":
        await submit_later()
    elif moment == "starting":
        monkeypatch.setattr(board_checks, "still_wanted", starting)
    else:
        fake_decisions.while_answering(submit_later)
    await run_queued_tasks()

    assert came_to == [{"board": "undecided", **NOTHING_STORED}]
    # Overtaken, though its own check decided on the board
    assert (await earlier).json() == {"board": "undecided", **NOTHING_STORED}
    decided = await entry(api)
    assert decided["board_decision"]["outcome"] == outcome
    assert decided["last_pull_error"] == board_checks.UNDER_WAY
    # Sent again, the later one comes to the same, also once the user added the company anyway
    assert (await submit_snapshot(api, later)).json() == came_to[0]
    assert await entry(api) == decided
    if outcome == "rejected":
        await add_anyway(api, decided["id"])
        assert (await submit_snapshot(api, later)).json() == came_to[0]
    assert await board_postings(api) == {}
    await ingested(api, pulled("next"))
    assert len(runs(settings)) == len(board_calls(fake_decisions)) == 1


async def test_a_check_whose_request_ended_before_its_turn_gives_way_once_its_time_is_up(
    api: httpx.AsyncClient, settings: Settings, pull: Pull, fake_decisions: FakeDecisions
) -> None:
    await found(api)
    await given_up_on(api, settings)
    assert (await submit_snapshot(api, snapshot(pulled("p1")))).json()["board"] == "undecided"
    with psycopg.connect(settings.database_url) as conn:
        conn.execute("UPDATE board_check_runs SET wanted_until = now()")

    assert (await pull())["board"] == "ingested"

    assert [run["status"] for run in runs(settings)] == ["skipped", "done"]
    assert len(board_calls(fake_decisions)) == 1


@pytest.mark.parametrize("added_anyway", [True, False])
@pytest.mark.parametrize(
    "later", ["taken in", "taken in once pasted", "rejected by its own check", "rejected by a rule"]
)
async def test_a_pull_that_goes_on_only_after_a_later_one_changes_nothing(
    api: httpx.AsyncClient,
    settings: Settings,
    pull: Pull,
    fake_decisions: FakeDecisions,
    run_queued_tasks: RunTasks,
    monkeypatch: pytest.MonkeyPatch,
    later: str,
    added_anyway: bool,
) -> None:
    refused = later.startswith("rejected")
    await found(api)
    old, new = snapshot(pulled("old")), snapshot(pulled("new"))
    if later == "rejected by a rule":
        new = snapshot(pulled("new", description="Not a job: this is our testing environment."))
    go_on = held_up(monkeypatch, old["pull_id"])
    earlier = asyncio.create_task(submit_snapshot(api, old))
    await check_queued(settings)
    if later == "taken in once pasted":
        await watched(api, "https://jobs.lever.co/acme")
    else:
        if refused:  # the earlier one's check fails
            fake_decisions.respond_with(Failure("error", "The Gemini API call failed: 500"))
        await run_queued_tasks()
        scoring(fake_decisions, 0.9 if refused else 0.1, 0.1)
    came_to = await pull(*new["postings"], pull_id=new["pull_id"])
    assert came_to["board"] == ("rejected" if refused else "ingested")
    if refused and added_anyway:
        await add_anyway(api, (await entry(api))["id"])
    before = await entry(api), await board_postings(api)

    go_on.set()

    assert (await earlier).json() == {"board": "undecided", **NOTHING_STORED}
    assert (await entry(api), await board_postings(api)) == before
    assert set(before[1]) == (set() if refused else {"new"})


@pytest.mark.parametrize("failed_before", [0, 6])
@pytest.mark.parametrize(("later", "failures"), [("failed", 1), ("rate_limited", 0)])
async def test_a_later_pull_that_got_no_board_counts_from_the_one_still_waiting(
    api: httpx.AsyncClient,
    settings: Settings,
    fake_decisions: FakeDecisions,
    run_queued_tasks: RunTasks,
    failed_before: int,
    later: str,
    failures: int,
) -> None:
    await found(api)
    for _ in range(failed_before):
        assert (await report(api)).status_code == 204
    earlier = asyncio.create_task(submit_snapshot(api, snapshot(pulled("p1"))))
    await check_queued(settings)
    assert (await report(api, outcome=later)).status_code == 204
    before = await entry(api)
    assert (before["status"], before["last_pull_status"]) == ("active", later)

    await run_queued_tasks()

    assert (await earlier).json() == {"board": "undecided", **NOTHING_STORED}
    after = await entry(api)
    assert after["board_decision"]["outcome"] == "accepted"
    assert {**after, "board_decision": None} == before
    (kept,) = rows(settings, "SELECT consecutive_failures FROM watchlist_entries")
    assert kept["consecutive_failures"] == failures
    await ingested(api, pulled("p1"))
    assert len(board_calls(fake_decisions)) == 1


async def test_a_pull_sent_twice_changes_nothing_once_a_later_one_was_taken_in(
    api: httpx.AsyncClient,
    settings: Settings,
    fake_decisions: FakeDecisions,
    run_queued_tasks: RunTasks,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await found(api)
    old = snapshot(pulled("old"))
    go_on = held_up(monkeypatch, old["pull_id"])
    first = asyncio.create_task(submit_snapshot(api, old))
    await check_queued(settings)
    await run_queued_tasks()
    assert (await submit_snapshot(api, old)).json()["new"] == 1
    await ingested(api, pulled("new"))
    before = await entry(api), await board_postings(api)

    go_on.set()

    assert (await first).json() == {"board": "undecided", **NOTHING_STORED}
    assert (await entry(api), await board_postings(api)) == before
    assert len(board_calls(fake_decisions)) == 1


async def test_a_wait_is_tried_with_a_boards_check_before_the_postings_it_holds(
    api: httpx.AsyncClient, settings: Settings, pull: Pull, fake_decisions: FakeDecisions
) -> None:
    await found(api)
    await watched(api, "https://jobs.lever.co/pasted")
    fake_decisions.respond_with(NO_CREDIT)
    await pull(pulled("held"), ats_board="pasted")  # its Screening is refused
    assert [wait["reason"] for wait in await waiting(api)] == ["account"]
    tries_come_due(settings)
    scoring(fake_decisions, 0.1, 0.1)
    fake_decisions.calls.clear()

    assert (await pull())["board"] == "ingested"

    assert "aggregator" in fake_decisions.calls[0].questions


async def test_with_no_price_for_the_model_a_board_stays_undecided(
    api: httpx.AsyncClient,
    pull: Pull,
    fake_decisions: FakeDecisions,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await found(api)
    monkeypatch.delitem(SHIPPED, ("google", D2))

    assert (await pull())["board"] == "undecided"

    acme = await entry(api)
    assert undecided(acme) == UNDECIDED
    assert acme["last_pull_error"] == f"{D2} has no price yet: add one in Settings"
    assert board_calls(fake_decisions) == []


async def test_a_board_whose_check_fails_stays_undecided_until_its_next_pull(
    api: httpx.AsyncClient, settings: Settings, pull: Pull, fake_decisions: FakeDecisions
) -> None:
    await found(api)
    fake_decisions.respond_with(Failure("error", "The Gemini API call failed: 500"))

    assert await pull() == {"board": "undecided", **NOTHING_STORED}

    assert len(board_calls(fake_decisions)) == llm_runs.ATTEMPTS
    acme = await entry(api)
    assert undecided(acme) == UNDECIDED
    assert acme["last_pull_error"] == "The Gemini API call failed: 500"
    assert await board_postings(api) == {}
    assert [(run["status"], run["summary"]) for run in runs(settings)] == [("failed", None)]

    scoring(fake_decisions, 0.1, 0.1)
    assert (await pull())["board"] == "ingested"


async def test_a_board_whose_check_is_not_answered_in_time_stays_undecided_and_is_not_asked_about(
    api: httpx.AsyncClient,
    settings: Settings,
    pull: Pull,
    fake_decisions: FakeDecisions,
    run_queued_tasks: RunTasks,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await found(api)
    with monkeypatch.context() as patched:
        patched.setattr(board_checks, "ANSWER_WITHIN", timedelta(seconds=0.1))
        response = await submit_snapshot(api, snapshot(pulled("p1")))  # with no worker

    assert response.json() == {"board": "undecided", **NOTHING_STORED}
    acme = await entry(api)
    assert undecided(acme) == UNDECIDED
    assert acme["last_pull_error"] == board_checks.NO_ANSWER
    assert [(run["status"], run["summary"]) for run in runs(settings)] == [("skipped", None)]
    await run_queued_tasks()  # the worker comes back
    assert board_calls(fake_decisions) == []
    assert undecided(await entry(api)) == UNDECIDED

    assert (await pull())["board"] == "ingested"
    assert len(board_calls(fake_decisions)) == 1


async def test_boards_left_unchecked_never_count_toward_a_broken_one(
    api: httpx.AsyncClient,
) -> None:
    await found(api)
    for _ in range(6):
        assert (await report(api)).status_code == 204
    await submit_snapshot(api, snapshot())

    assert (await report(api)).status_code == 204

    assert (await entry(api))["status"] == "active"


# A snapshot sent again


@pytest.mark.parametrize(
    ("score", "outcome", "stored"), [(0.1, "ingested", {"p1"}), (0.9, "rejected", set[str]())]
)
async def test_a_retried_pull_comes_to_the_same_with_no_other_call(
    api: httpx.AsyncClient,
    pull: Pull,
    fake_decisions: FakeDecisions,
    score: float,
    outcome: str,
    stored: set[str],
) -> None:
    await found(api)
    scoring(fake_decisions, score, 0.1)
    pull_id = str(uuid.uuid4())
    await pull(pulled("p1"), pull_id=pull_id)
    before = await entry(api)

    again = await pull(pulled("p1"), pull_id=pull_id)

    assert again == {"board": outcome, **NOTHING_STORED}
    assert await entry(api) == before
    assert set(await board_postings(api)) == stored
    assert len(board_calls(fake_decisions)) == 1


async def test_a_retried_pull_left_unchecked_changes_nothing(
    api: httpx.AsyncClient, pull: Pull, fake_decisions: FakeDecisions
) -> None:
    await found(api)
    fake_decisions.respond_with(Failure("error", "The Gemini API call failed: 500"))
    pull_id = str(uuid.uuid4())
    await pull(pull_id=pull_id)
    before = await entry(api)
    scoring(fake_decisions, 0.1, 0.1)
    fake_decisions.calls.clear()

    assert (await pull(pull_id=pull_id))["board"] == "undecided"

    assert await entry(api) == before
    assert board_calls(fake_decisions) == []


async def test_a_rejected_pull_sent_again_after_the_company_was_added_anyway_stores_nothing(
    api: httpx.AsyncClient, pull: Pull, fake_decisions: FakeDecisions
) -> None:
    await found(api)
    scoring(fake_decisions, 0.9, 0.1)
    pull_id = str(uuid.uuid4())
    await pull(pulled("p1"), pull_id=pull_id)  # its answer is lost
    await add_anyway(api, (await entry(api))["id"])
    before = await entry(api)

    assert await pull(pulled("p1"), pull_id=pull_id) == {"board": "rejected", **NOTHING_STORED}

    assert await entry(api) == before
    assert await board_postings(api) == {}
    await ingested(api, pulled("p1"))  # the next pull


async def test_an_unchecked_pull_sent_again_after_the_company_was_pasted_stores_nothing(
    api: httpx.AsyncClient,
) -> None:
    await found(api)
    empty = snapshot()
    await submit_snapshot(api, empty)  # its answer is lost
    await watched(api, "https://jobs.lever.co/acme")
    before = await entry(api)

    again = await submit_snapshot(api, empty)

    assert again.json() == {"board": "undecided", **NOTHING_STORED}
    assert await entry(api) == before
    await ingested(api, pulled("p1"))


async def test_a_snapshot_sent_again_while_its_check_is_under_way_waits_for_the_same_one(
    api: httpx.AsyncClient, settings: Settings, pull: Pull, fake_decisions: FakeDecisions
) -> None:
    await found(api)
    scoring(fake_decisions, 0.1, 0.1)
    pull_id = str(uuid.uuid4())
    first = asyncio.create_task(submit_snapshot(api, snapshot(pulled("p1"), pull_id=pull_id)))
    await check_queued(settings)

    second = await pull(pulled("p1"), pull_id=pull_id)

    came_to = [(await first).json(), second]
    assert [each["board"] for each in came_to] == ["ingested", "ingested"]
    assert sorted(each["new"] for each in came_to) == [0, 1]  # stored once
    assert len(board_calls(fake_decisions)) == 1


async def test_an_answer_whose_snapshot_was_given_up_on_still_decides(
    api: httpx.AsyncClient,
    settings: Settings,
    pull: Pull,
    fake_decisions: FakeDecisions,
    run_queued_tasks: RunTasks,
) -> None:
    await found(api)
    await given_up_on(api, settings)
    await run_queued_tasks()
    assert (await entry(api))["board_decision"]["outcome"] == "accepted"
    assert await board_postings(api) == {}

    assert (await pull(*many(2)))["new"] == 2

    assert len(board_calls(fake_decisions)) == 1


async def test_a_check_that_fails_with_no_request_waiting_keeps_nothing_of_the_board(
    api: httpx.AsyncClient,
    settings: Settings,
    fake_decisions: FakeDecisions,
    run_queued_tasks: RunTasks,
) -> None:
    await found(api)
    fake_decisions.respond_with(Failure("error", "The Gemini API call failed: 500"))
    await given_up_on(api, settings)
    assert runs(settings)[0]["summary"] is not None

    await run_queued_tasks()

    assert [(run["status"], run["summary"]) for run in runs(settings)] == [("failed", None)]


@pytest.mark.parametrize("held", [True, False])
async def test_a_check_left_with_no_request_waiting_is_ended_once_its_time_is_up(
    api: httpx.AsyncClient,
    settings: Settings,
    runtime: Runtime,
    fake_decisions: FakeDecisions,
    run_queued_tasks: RunTasks,
    held: bool,
) -> None:
    await found(api)
    fake_decisions.respond_with(NO_CREDIT)
    await given_up_on(api, settings)
    if held:
        await run_queued_tasks()
    await board_checks.let_go_of_expired(runtime.sessions)
    (run,) = runs(settings)
    assert (run["status"], run["summary"] is None) == ("waiting" if held else "queued", False)

    with psycopg.connect(settings.database_url) as conn:
        conn.execute("UPDATE board_check_runs SET wanted_until = now()")
    await board_checks.let_go_of_expired(runtime.sessions)

    assert [(run["status"], run["summary"]) for run in runs(settings)] == [("skipped", None)]


async def test_a_check_whose_worker_died_is_ended_once_it_is_stuck(
    api: httpx.AsyncClient,
    settings: Settings,
    runtime: Runtime,
    fake_decisions: FakeDecisions,
    make_stuck: Callable[[str, int], None],
) -> None:
    await found(api)
    await given_up_on(api, settings)
    with psycopg.connect(settings.database_url) as conn:
        conn.execute(
            "UPDATE board_check_runs"
            " SET wanted_until = now(), status = 'running', started_at = now()"
        )
    await board_checks.let_go_of_expired(runtime.sessions)
    (run,) = runs(settings)
    # Its worker may be at it, and has what it asks about already
    assert (run["status"], run["summary"]) == ("running", None)

    make_stuck("board_check_runs", run["id"])
    await board_checks.let_go_of_expired(runtime.sessions)

    (run,) = runs(settings)
    assert (run["status"], run["failure_kind"], run["summary"]) == ("failed", "stuck", None)


# Its place among other work, and the record of its use


async def test_a_board_a_pull_waits_for_is_checked_before_the_automatic_work_queued_earlier(
    api: httpx.AsyncClient, settings: Settings, runtime: Runtime, run_queued_tasks: RunTasks
) -> None:
    await write_career_profile(api)
    await watched(api, "https://jobs.lever.co/pasted")
    await ingested(api, pulled("p1"), ats_board="pasted")
    await queue_automatic(runtime, (await board_postings(api))["p1"]["id"])
    await found(api)
    submitted = asyncio.create_task(submit_snapshot(api, snapshot(pulled("p2"))))
    await check_queued(settings)

    await run_queued_tasks()

    assert (await submitted).json()["board"] == "ingested"
    steps = [call["step"] for call in rows(settings, "SELECT step FROM llm_calls ORDER BY id")]
    assert steps[0] == "board_check"
    assert "evaluation" in steps


async def test_the_call_is_recorded_as_a_board_checks_on_the_entry_and_its_first_run(
    api: httpx.AsyncClient, settings: Settings, pull: Pull
) -> None:
    await set_paid_tier(api)
    await found(api)
    entry_id = (await entry(api))["id"]
    await pull()

    (call,) = rows(settings, "SELECT * FROM llm_calls WHERE step = 'board_check'")

    recorded = {
        name: call[name]
        for name in ("provider", "model", "outcome", "automatic", "first_run", "job_posting_id")
    }
    assert recorded == {
        "provider": "google",
        "model": D2,
        "outcome": "ok",
        "automatic": True,
        "first_run": True,
        "job_posting_id": None,
    }
    assert call["watchlist_entry_id"] == entry_id
    assert call["cost"] == Decimal("0.00004")  # 400 tokens at $0.10 per million
    (first_run,) = (await costs(api))["first_runs"]
    assert first_run["ats"] == "lever"
    # The posting it let in may have been screened since, in the First Run too
    assert first_run["in_all"]["calls"] >= 1


async def test_a_check_outside_a_first_run_is_not_recorded_as_one(
    api: httpx.AsyncClient, settings: Settings, pull: Pull, fake_decisions: FakeDecisions
) -> None:
    await set_paid_tier(api)
    await found(api, "first")  # Lever's First Run
    with psycopg.connect(settings.database_url) as conn:
        conn.execute("UPDATE watchlist_entries SET in_first_run = false")
    scoring(fake_decisions, 0.9, 0.1)

    await pull(ats_board="first")

    (call,) = rows(settings, "SELECT * FROM llm_calls WHERE step = 'board_check'")
    assert call["first_run"] is False
    found_costs = await costs(api)
    assert found_costs["first_runs"] == []
    assert found_costs["steps"] == [
        {"step": "board_check", "automatic": spent(1, 0.00004), "user_started": spent(0, 0)}
    ]
