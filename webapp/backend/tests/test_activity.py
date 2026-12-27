"""The Activity page's data: how the background work stands, what is to do at each stage and what
holds it, what runs, what is next, what ended, and what the ETL last reported."""

import json
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import psycopg
import pytest
from board_helpers import ingested, pulled, report
from clipping_helpers import PASTED_TEXT
from sqlalchemy import select, text
from sqlalchemy.exc import InternalError
from test_board_checks import entry, found, pull, scoring  # noqa: F401  # a fixture
from test_costs import called
from test_discovery import a_search, filed, result
from test_etl_api import report_adapters
from test_evaluations import write_career_profile
from test_first_run_budget import first_runs_spend
from test_model_prices import UNPRICED, queue_automatic_on
from test_provider_caps import in_a_first_run, spend
from test_run_order import (
    NEWER,
    NEWEST,
    OLD,
    api,  # noqa: F401  # a fixture
    board,
    evaluate,
    queue_automatic,
    queue_automatic_together,
)
from test_screening import add_google_key, noul, rules
from test_searches import report_failure
from test_waits import refused
from test_watchlist import WAVE_1, watched
from test_watchlist_view import evaluated_as, screened, sql

from job_scout import queue
from job_scout.activity import domain as activity
from job_scout.board_checks import domain as board_checks
from job_scout.config import Settings
from job_scout.evaluations.tasks import EVALUATION
from job_scout.llm import Failure
from job_scout.llm.decisions import Answer, DecisionRequest
from job_scout.llm.fake import NO_DEAL_BREAKERS_JUDGED, FakeLlm, FakeModelLister
from job_scout.owners import LOCAL_USER_ID
from job_scout.pipeline_extraction import domain as pipeline_extraction
from job_scout.pipeline_extraction.tasks import PIPELINE_EXTRACTION
from job_scout.runtime import Runtime
from job_scout.screening import domain as screening
from job_scout.screening.tasks import SCREENING
from job_scout.watchlist import gate
from job_scout.watchlist.models import WatchlistEntry

RunTasks = Callable[[], Awaitable[None]]

STAGES = ["board_check", "screening", "extraction", "evaluation"]
NOTHING = {
    "due": 0,
    "queued": 0,
    "running": 0,
    "waiting": 0,
    "done": 0,
    "failed": 0,
    "skipped": 0,
    "held_by": [],
    "switched_off": [],
}
REJECTED = Failure("rejected", "Anthropic rejected the request: too long")


async def shown(client: httpx.AsyncClient) -> dict[str, Any]:
    response = await client.get("/api/activity")
    assert response.status_code == 200, response.text
    read: dict[str, Any] = response.json()
    return read


async def ended(client: httpx.AsyncClient, **params: str | int) -> dict[str, Any]:
    response = await client.get("/api/activity/ended", params=params)
    assert response.status_code == 200, response.text
    read: dict[str, Any] = response.json()
    return read


async def titles(client: httpx.AsyncClient, **params: str | int) -> list[str]:
    return [run["title"] for run in (await ended(client, **params))["items"]]


async def stage(client: httpx.AsyncClient, step: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """The stage's counts: First Runs', then the ongoing."""
    [found] = [each for each in (await shown(client))["stages"] if each["step"] == step]
    return found["first_runs"], found["ongoing"]


async def line(client: httpx.AsyncClient, step: str | None = None) -> dict[str, Any]:
    [found] = [each for each in (await shown(client))["lines"] if each["step"] == step]
    line: dict[str, Any] = found
    return line


def in_order(runs: list[dict[str, Any]]) -> list[str]:
    return [run["title"] for run in runs]


def a_worker(settings: Settings, *, seconds_ago: int = 0) -> None:
    """A worker that sent its last heartbeat then."""
    sql(
        settings,
        "INSERT INTO procrastinate_workers (last_heartbeat) VALUES (now() - %s)",
        timedelta(seconds=seconds_ago),
    )


async def the_looks_run(runtime: Runtime, run_queued_tasks: RunTasks) -> None:
    """Both looks run, asked for in between their minutes, by a worker that then stops cleanly."""
    for look in (queue.SCREENING_TASK, queue.PIPELINE_WORK_TASK):
        await queue.look_soon(runtime.task_queue, look)
    await run_queued_tasks()


def looks_ran(settings: Settings, look: str, *, seconds_ago: int) -> None:
    sql(
        settings,
        "UPDATE procrastinate_events SET at = now() - %s WHERE job_id IN"
        " (SELECT id FROM procrastinate_jobs WHERE task_name = %s)",
        timedelta(seconds=seconds_ago),
        look,
    )


# How it all stands


async def test_before_the_worker_and_the_etl_ever_ran_there_is_nothing_but_that_to_say(
    client_without_provider: httpx.AsyncClient,
) -> None:
    read = await shown(client_without_provider)

    assert read["state"] == "worker_not_running"
    assert read["worker"] == {"last_heartbeat": None, "running": False, "busy": 0, "slots": 1}
    assert read["looks"] == [
        {"look": look, "last_ran_at": None, "late": True}
        for look in ("queue_screening", "queue_pipeline_work")
    ]
    assert (read["waits"], read["running"]) == ([], [])
    assert read["stages"] == [
        {"step": step, "first_runs": NOTHING, "ongoing": NOTHING} for step in STAGES
    ]
    nothing = {"next": [], "next_total": 0, "later": [], "later_total": 0}
    assert read["lines"] == [{"step": step, **nothing} for step in (None, *STAGES)]
    assert read["etl"] == {
        "checked_in_at": None,
        "overdue": False,
        "discovery": None,
        "pulls": None,
    }
    assert await ended(client_without_provider) == {"items": [], "more": False}


async def test_a_worker_stopped_cleanly_or_dead_is_not_running(
    client: httpx.AsyncClient, settings: Settings, runtime: Runtime, run_queued_tasks: RunTasks
) -> None:
    await the_looks_run(runtime, run_queued_tasks)
    stopped = await shown(client)
    a_worker(settings, seconds_ago=40)
    dead = await shown(client)
    a_worker(settings, seconds_ago=20)
    alive = await shown(client)

    assert (stopped["state"], stopped["worker"]["last_heartbeat"]) == ("worker_not_running", None)
    assert (dead["state"], dead["worker"]["running"]) == ("worker_not_running", False)
    assert dead["worker"]["last_heartbeat"] is not None
    assert (alive["state"], alive["worker"]["running"]) == ("idle", True)


async def test_a_look_that_never_ran_or_is_late_means_new_work_is_not_looked_for(
    client: httpx.AsyncClient, settings: Settings, runtime: Runtime, run_queued_tasks: RunTasks
) -> None:
    a_worker(settings)
    assert (await shown(client))["state"] == "not_looking_for_work"

    await the_looks_run(runtime, run_queued_tasks)
    assert [look["late"] for look in (await shown(client))["looks"]] == [False, False]
    # The minute's own waits behind the runs: the one before it still counts
    await queue.look_soon(runtime.task_queue, queue.SCREENING_TASK)
    assert (await shown(client))["state"] == "idle"

    looks_ran(settings, queue.PIPELINE_WORK_TASK, seconds_ago=110)
    assert (await shown(client))["state"] == "idle"
    looks_ran(settings, queue.PIPELINE_WORK_TASK, seconds_ago=130)
    late = await shown(client)
    assert late["state"] == "not_looking_for_work"
    assert [look["late"] for look in late["looks"]] == [False, True]


async def test_a_look_last_ran_when_the_last_one_to_end_did_whatever_their_order(
    client: httpx.AsyncClient, settings: Settings, runtime: Runtime, run_queued_tasks: RunTasks
) -> None:
    # One begins and goes on for long, while many queued after it begin and end
    sql(
        settings,
        "INSERT INTO procrastinate_jobs (queue_name, task_name, status)"
        " VALUES ('default', %s, 'doing')",
        queue.PIPELINE_WORK_TASK,
    )
    for _ in range(12):
        await the_looks_run(runtime, run_queued_tasks)
    a_worker(settings)
    looks_ran(settings, queue.PIPELINE_WORK_TASK, seconds_ago=130)
    assert (await shown(client))["state"] == "not_looking_for_work"

    sql(
        settings,
        "UPDATE procrastinate_jobs SET status = 'succeeded'"
        " WHERE id = (SELECT min(id) FROM procrastinate_jobs WHERE task_name = %s)",
        queue.PIPELINE_WORK_TASK,
    )

    read = await shown(client)
    assert ([look["late"] for look in read["looks"]], read["state"]) == ([False, False], "idle")


async def test_it_works_while_a_run_is_in_line_or_running_or_between_two_tries(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    runtime: Runtime,
    run_queued_tasks: RunTasks,
) -> None:
    ids = await board(api, posting=OLD)
    await the_looks_run(runtime, run_queued_tasks)
    a_worker(settings)
    assert (await shown(api))["state"] == "idle"

    await evaluate(api, ids["posting"])
    assert (await shown(api))["state"] == "working"
    put_off(settings, ids["posting"], minutes=15)
    assert (await shown(api))["state"] == "working"
    being_run(settings, ids["posting"])
    read = await shown(api)
    assert (read["state"], read["worker"]["busy"]) == ("working", 1)


async def test_held_work_is_said_whether_other_work_goes_on_or_not(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    runtime: Runtime,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
) -> None:
    ids = await refused(api, runtime, fake_llm, run_queued_tasks, other=OLD)
    await the_looks_run(runtime, run_queued_tasks)
    a_worker(settings)
    read = await shown(api)

    assert read["state"] == "idle_some_held"
    [wait] = read["waits"]
    assert (wait["reason"], wait["provider"], wait["waiting_postings"]) == (
        "account",
        "anthropic",
        3,
    )
    await evaluate(api, ids["other"])
    assert (await shown(api))["state"] == "working_some_held"

    # The page's only action: the wait's own call, tried at once
    fake_llm.evaluation.respond_with(NO_DEAL_BREAKERS_JUDGED)
    assert (await api.post(f"/api/waits/{wait['id']}/try-again")).status_code == 200
    await run_queued_tasks()
    assert ((await shown(api))["waits"], (await stage(api, "evaluation"))[1]["done"]) == ([], 4)


# What is to do


def extracted(settings: Settings, *posting_titles: str) -> None:
    """The postings' current text was read."""
    sql(
        settings,
        "INSERT INTO pipeline_extractions"
        " (owner_id, job_posting_id, status, automatic, content_hash, content_version)"
        " SELECT owner_id, id, 'done', true, content_hash, content_version"
        " FROM job_postings WHERE title = ANY(%s)",
        list(posting_titles),
    )


async def test_due_is_what_the_looks_would_queue(
    client: httpx.AsyncClient,
    settings: Settings,
    runtime: Runtime,
    run_queued_tasks: RunTasks,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await write_career_profile(client)
    await report_adapters(client, *WAVE_1)
    await watched(client, "https://jobs.lever.co/acme")
    await add_google_key(client)
    await rules(client)
    await board(client, worked=OLD)
    await run_queued_tasks()  # through every stage, so that nothing of it is due
    # One of a First Run and two others at each stage; and some with nothing due but a Screening
    stages = {
        "screen": ["s0", "s1", "s2"],
        "extract": ["x0", "x1", "x2"],
        "evaluate": ["e0", "e1", "e2"],
        "none": ["out", "evaluated", "triaged", "failed"],
    }
    names = [name for each in stages.values() for name in each]
    ids = await board(client, worked=OLD, **dict.fromkeys(names, OLD))
    in_a_first_run(settings, ids["s0"], ids["x0"], ids["e0"])
    for name in (*stages["extract"], *stages["evaluate"], "evaluated", "triaged", "failed"):
        screened(settings, name)
    screened(settings, "out", passed=False)
    extracted(settings, *stages["evaluate"], "evaluated", "failed")
    evaluated_as(settings, "evaluated", "done", "maybe")
    evaluated_as(settings, "failed", "failed")
    await client.put(f"/api/job-postings/{ids['triaged']}/triage", json={"value": "ignored"})
    # Due is what is due, not only as many as a look queues at once
    monkeypatch.setattr(screening, "QUEUED_AT_MOST", 1)

    due = {
        step: tuple(counts["due"] for counts in await stage(client, step)) for step in STAGES[1:]
    }

    monkeypatch.setattr(screening, "QUEUED_AT_MOST", 200)
    async with runtime.sessions() as session:
        to_screen = await screening.to_screen(
            session, owner_id=LOCAL_USER_ID, now=datetime.now(UTC)
        )
        to_extract = await pipeline_extraction.due_extraction(session, owner_id=LOCAL_USER_ID)
        to_evaluate = await pipeline_extraction.due_evaluation(session, owner_id=LOCAL_USER_ID)
        would_queue = {
            "screening": {run.job_posting_id for run in to_screen},
            "extraction": {run.job_posting_id for run in to_extract},
            "evaluation": {run.job_posting_id for run in to_evaluate},
        }
        await session.rollback()
    firsts = {ids["s0"], ids["x0"], ids["e0"]}
    assert due == {
        step: (len(queued & firsts), len(queued - firsts)) for step, queued in would_queue.items()
    }
    # All but the one that went through still need the Screening they are taken to have had
    assert due == {"screening": (3, 10), "extraction": (1, 2), "evaluation": (1, 2)}


async def test_a_board_check_is_due_for_each_company_discovery_found_until_it_is_checked(
    client: httpx.AsyncClient,
    settings: Settings,
    runtime: Runtime,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
    pull: Any,  # noqa: F811
) -> None:
    await report_adapters(client, *WAVE_1)
    await add_google_key(client)
    await found(client, "first-run", "ongoing", "checked", "waived", "removed", "broken")
    await watched(client, "https://jobs.lever.co/pasted")
    sql(settings, "UPDATE watchlist_entries SET in_first_run = false WHERE ats_board = 'ongoing'")
    sql(settings, "UPDATE watchlist_entries SET gate_waived = true WHERE ats_board = 'waived'")
    sql(settings, "UPDATE watchlist_entries SET deleted_at = now() WHERE ats_board = 'removed'")
    sql(settings, "UPDATE watchlist_entries SET status = 'broken' WHERE ats_board = 'broken'")
    scoring(fake_llm.decisions, 0.1, 0.1)
    await pull(ats_board="checked")

    first_runs, ongoing = await stage(client, "board_check")
    assert (first_runs["due"], ongoing["due"]) == (1, 1)
    assert (first_runs["done"], first_runs["held_by"]) == (1, [])
    async with runtime.sessions() as session:
        entries = (await session.scalars(select(WatchlistEntry))).all()
        still = set(await session.scalars(select(WatchlistEntry.id).where(gate.still_to_check())))
        assert still == {each.id for each in entries if gate.applies(each)}
        assert await board_checks.due(session, owner_id=uuid.uuid4()) == {}


async def test_what_ended_counts_for_24_hours_each_try_of_a_posting_by_itself(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
) -> None:
    ids = await board(api, posting=OLD, earlier=OLD)
    fake_llm.evaluation.respond_with(REJECTED, NO_DEAL_BREAKERS_JUDGED)
    for posting_id in (ids["posting"], ids["posting"], ids["earlier"]):
        await evaluate(api, posting_id)
        await run_queued_tasks()
    sql(
        settings,
        "UPDATE evaluations SET finished_at = now() - interval '25 hours'"
        " WHERE job_posting_id = %s",
        ids["earlier"],
    )

    _, ongoing = await stage(api, "evaluation")
    assert (ongoing["done"], ongoing["failed"], ongoing["skipped"]) == (1, 1, 0)


# What holds it


async def test_a_refused_account_holds_the_stages_that_call_it_first_runs_or_not(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    runtime: Runtime,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
) -> None:
    ids = await refused(api, runtime, fake_llm, run_queued_tasks)
    in_a_first_run(settings, ids["newer"])

    read = await shown(api)

    [wait] = read["waits"]
    held = {each["step"]: held_by(each) for each in read["stages"]}
    # The same postings are still due an Extraction, by the same Provider
    assert held == {
        "board_check": ([], []),
        "screening": ([], []),
        "extraction": ([wait["id"]], [wait["id"]]),
        "evaluation": ([wait["id"]], [wait["id"]]),
    }


def held_by(read: dict[str, Any]) -> tuple[list[int], list[int]]:
    return read["first_runs"]["held_by"], read["ongoing"]["held_by"]


async def test_a_monthly_cap_never_holds_first_runs_nor_their_budget_anything_else(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    runtime: Runtime,
    run_queued_tasks: RunTasks,
) -> None:
    ids = await board(api, ongoing=OLD, first=OLD, unread=OLD, first_unread=OLD)
    in_a_first_run(settings, ids["first"], ids["first_unread"])
    spend(settings, 25)
    first_runs_spend(settings, 75, provider="google")
    await queue_automatic(runtime, ids["ongoing"], ids["first"])
    await run_queued_tasks()
    screened(settings, "unread")
    screened(settings, "first_unread")

    read = await shown(api)

    of = {wait["reason"]: wait["id"] for wait in read["waits"]}
    assert set(of) == {"monthly_cap", "first_run_budget"}
    for each in read["stages"][2:]:
        assert held_by(each) == ([of["first_run_budget"]], [of["monthly_cap"]])
    assert [held_by(each) for each in read["stages"][:2]] == [([], [])] * 2


async def test_a_model_with_no_price_holds_only_the_work_that_calls_that_model(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    runtime: Runtime,
    fake_lister: FakeModelLister,
    run_queued_tasks: RunTasks,
) -> None:
    fake_lister.listings["openai"] = [UNPRICED]
    await api.put("/api/settings/providers/openai/key", json={"api_key": "sk-openai"})
    ids = await board(api, posting=NEWEST, unread=OLD)
    await queue_automatic_on(runtime, UNPRICED, ids["posting"])
    await run_queued_tasks()
    screened(settings, "unread")  # due an Extraction by the default model, which has a price

    read = await shown(api)

    [wait] = read["waits"]
    assert (wait["reason"], wait["model"]) == ("no_price", "gpt-5")
    assert [held_by(each) for each in read["stages"]] == [
        ([], []),
        ([], []),
        ([], []),
        ([], [wait["id"]]),
    ]


async def switch_off(client: httpx.AsyncClient, *stages: str) -> None:
    for each in stages:
        response = await client.put(f"/api/settings/stage-switches/{each}", json={"on": False})
        assert response.status_code == 200, response.text


async def switched_off(client: httpx.AsyncClient) -> dict[str, tuple[list[str], list[str]]]:
    """The switched-off stages holding each stage: First Runs' work, then the ongoing."""
    return {
        each["step"]: (each["first_runs"]["switched_off"], each["ongoing"]["switched_off"])
        for each in (await shown(client))["stages"]
    }


@pytest.mark.parametrize("off", STAGES[1:])
async def test_a_stage_switched_off_is_held_whether_it_has_work_or_not(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    runtime: Runtime,
    run_queued_tasks: RunTasks,
    off: str,
) -> None:
    ids = await board(api, asked_for=OLD)
    await the_looks_run(runtime, run_queued_tasks)
    a_worker(settings)
    assert (await shown(api))["state"] == "idle"

    await switch_off(api, off)

    # It is no wait: nothing else is held, and no banner says so on every page
    read = await shown(api)
    assert (read["state"], read["waits"]) == ("idle_some_held", [])
    held: dict[str, tuple[list[str], list[str]]] = {step: ([], []) for step in STAGES}
    held[off] = ([off], [off])
    if off == "extraction":  # which holds every Evaluation too
        held["evaluation"] = held[off]
    assert await switched_off(api) == held
    assert read["switched_off"] == [{"stage": off, "postings": 0}]

    await evaluate(api, ids["asked_for"])
    assert (await shown(api))["state"] == "working_some_held"


async def test_a_stage_whose_work_waits_at_an_earlier_one_switched_off_is_held_by_that(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
) -> None:
    ids = await board(api, unread=OLD, first_unread=OLD, extracted=OLD)
    in_a_first_run(settings, ids["first_unread"])
    for name in ids:
        screened(settings, name)
    extracted(settings, "extracted")
    await switch_off(api, "extraction")

    nothing: tuple[list[str], list[str]] = ([], [])
    by_extraction = (["extraction"], ["extraction"])
    assert await switched_off(api) == {
        "board_check": nothing,
        "screening": nothing,
        "extraction": by_extraction,
        "evaluation": by_extraction,
    }
    # What is extracted already is due its Evaluation, which extraction holds too
    assert (await stage(api, "evaluation"))[1]["due"] == 1
    assert (await shown(api))["switched_off"] == [{"stage": "extraction", "postings": 3}]

    await switch_off(api, "evaluation")
    both = ["extraction", "evaluation"]
    assert (await switched_off(api))["evaluation"] == (both, both)
    assert (await shown(api))["switched_off"] == [
        {"stage": "extraction", "postings": 2},
        {"stage": "evaluation", "postings": 1},
    ]


async def test_a_stage_switched_off_holds_what_is_in_line_but_not_what_the_user_started(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    runtime: Runtime,
) -> None:
    ids = await board(api, mine=OLD, queued=NEWEST, first=OLD)
    in_a_first_run(settings, ids["first"])
    await queue_automatic(runtime, ids["queued"], ids["first"])
    await evaluate(api, ids["mine"])
    await switch_off(api, "evaluation")

    # Until the worker gets to them, which skips them and leaves them due
    first_runs, ongoing = await stage(api, "evaluation")
    assert (first_runs["queued"], ongoing["queued"]) == (1, 2)
    assert (await shown(api))["switched_off"] == [{"stage": "evaluation", "postings": 2}]


async def test_screenings_in_line_as_screening_is_switched_off_hold_every_later_stage(
    client: httpx.AsyncClient, settings: Settings, runtime: Runtime
) -> None:
    await write_career_profile(client)
    await report_adapters(client, *WAVE_1)
    await watched(client, "https://jobs.lever.co/acme")
    await add_google_key(client)
    await rules(client)
    await board(client, unscreened=OLD)
    await screening.queue_screening(runtime.sessions, runtime.task_queue, SCREENING)
    await switch_off(client, "screening")

    assert (await stage(client, "screening"))[1]["queued"] == 1
    for later in ("extraction", "evaluation"):
        assert (await switched_off(client))[later] == ([], ["screening"])
    assert (await shown(client))["switched_off"] == [{"stage": "screening", "postings": 1}]


async def test_postings_waiting_for_screening_switched_off_hold_every_later_stage(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    await write_career_profile(client)
    await report_adapters(client, *WAVE_1)
    await watched(client, "https://jobs.lever.co/acme")
    await add_google_key(client)
    await rules(client)
    await switch_off(client, "screening")
    await board(client, unscreened=OLD)

    ongoing = ["screening"]
    assert await switched_off(client) == {
        "board_check": ([], []),
        "screening": (["screening"], ongoing),
        "extraction": ([], ongoing),
        "evaluation": ([], ongoing),
    }
    assert (await stage(client, "screening"))[1]["due"] == 1


async def test_what_the_user_asked_to_evaluate_anyway_is_held_by_screening_until_it_screens_in(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
) -> None:
    ids = await board(api, asked=OLD, screened_in=OLD)
    screened(settings, "screened_in")
    screened(settings, "asked", passed=False)
    sql(settings, "UPDATE job_postings SET evaluate_anyway = true WHERE id = %s", ids["asked"])
    await switch_off(api, "screening")

    # Both are due their extraction, and only the one that screened in goes on to it
    assert (await stage(api, "extraction"))[1]["due"] == 2
    assert (await shown(api))["switched_off"] == [{"stage": "screening", "postings": 1}]
    held = await switched_off(api)
    assert (held["extraction"], held["evaluation"]) == (([], ["screening"]),) * 2

    # Its text edited once it screened in, with no Screening due that would say so
    sql(settings, "UPDATE job_postings SET screened_in = true, screened_content_hash = NULL")
    assert (await shown(api))["switched_off"] == [{"stage": "screening", "postings": 1}]
    assert (await switched_off(api))["extraction"] == ([], ["screening"])

    sql(settings, "UPDATE job_postings SET screened_content_hash = content_hash")
    assert (await shown(api))["switched_off"] == [{"stage": "screening", "postings": 0}]
    assert (await switched_off(api))["extraction"] == ([], [])


async def test_a_posting_held_at_two_stages_counts_once(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    runtime: Runtime,
) -> None:
    ids = await board(api, edited=OLD)
    await queue_automatic(runtime, ids["edited"])  # an Evaluation of its earlier text
    screened(settings, "edited")  # and due the extraction of the one it has now
    await switch_off(api, "extraction")

    assert (await stage(api, "extraction"))[1]["due"] == 1
    assert (await stage(api, "evaluation"))[1]["queued"] == 1
    assert (await shown(api))["switched_off"] == [{"stage": "extraction", "postings": 1}]


# What runs and what is next


def of_evaluation(settings: Settings, posting_id: int, change: str, *params: Any) -> None:
    """Change the queued task of the posting's last Evaluation."""
    sql(
        settings,
        f"UPDATE procrastinate_jobs SET {change} WHERE task_name = 'evaluate'"  # noqa: S608
        " AND args->>'run_id' ="
        " (SELECT max(id)::text FROM evaluations WHERE job_posting_id = %s)",
        *params,
        posting_id,
    )


def put_off(settings: Settings, posting_id: int, *, minutes: int) -> None:
    of_evaluation(settings, posting_id, "scheduled_at = now() + %s", timedelta(minutes=minutes))


def being_run(settings: Settings, posting_id: int) -> None:
    sql(
        settings,
        "UPDATE evaluations SET status = 'running', started_at = now() WHERE job_posting_id = %s",
        posting_id,
    )
    of_evaluation(
        settings,
        posting_id,
        "status = 'doing', worker_id = (SELECT max(id) FROM procrastinate_workers)",
    )


async def test_what_is_in_line_is_in_the_queues_order_with_what_starts_later_apart(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    runtime: Runtime,
) -> None:
    ids = await board(api, old=OLD, newest=NEWEST, mine=OLD, retried=NEWER, put_off=OLD, on=OLD)
    await queue_automatic_together(
        runtime, *(ids[name] for name in ("old", "newest", "retried", "put_off", "on"))
    )
    await evaluate(api, ids["mine"])
    a_worker(settings)
    of_evaluation(settings, ids["retried"], "attempts = 1, scheduled_at = now() - interval '1 s'")
    of_evaluation(settings, ids["old"], "attempts = 1, args = args || '{\"earlier_attempts\": 1}'")
    put_off(settings, ids["put_off"], minutes=15)
    being_run(settings, ids["on"])

    read = await shown(api)
    all_work = read["lines"][0]

    assert (all_work["next_total"], all_work["later_total"]) == (4, 1)
    assert [(run["title"], run["attempt"]) for run in all_work["next"]] == [
        ("mine", 1),
        ("newest", 1),
        ("retried", 2),
        ("old", 3),
    ]
    assert [run["automatic"] for run in all_work["next"]] == [False, True, True, True]
    assert all(run["starts_at"] is None for run in all_work["next"])
    [later] = all_work["later"]
    assert (later["title"], later["attempt"]) == ("put_off", 1)
    assert datetime.fromisoformat(later["starts_at"]) > datetime.now(UTC) + timedelta(minutes=14)
    [running] = read["running"]
    assert (running["title"], running["company"], running["attempt"]) == ("on", "Acme", 1)
    assert running["job_posting_id"] == ids["on"]
    assert read["max_attempts"] == 3


async def test_a_stages_line_is_its_own_first_ten_however_much_other_work_is_ahead(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    runtime: Runtime,
) -> None:
    names = [f"p{n:02}" for n in range(12)]
    ids = await board(api, **dict.fromkeys(names, OLD), read=OLD)
    await queue_automatic(runtime, *(ids[name] for name in names))
    extracted(settings, *names)
    screened(settings, "read")
    await pipeline_extraction.queue_work(
        runtime.sessions, runtime.task_queue, FakeModelLister(), PIPELINE_EXTRACTION, EVALUATION
    )

    read = await shown(api)
    by_step = {each["step"]: each for each in read["lines"]}

    first_ten = names[:10]
    assert in_order(by_step[None]["next"]) == first_ten
    assert by_step[None]["next_total"] == 13
    assert in_order(by_step["evaluation"]["next"]) == first_ten
    assert by_step["evaluation"]["next_total"] == 12
    assert in_order(by_step["extraction"]["next"]) == ["read"]
    assert (await stage(api, "evaluation"))[1]["queued"] == 12


async def test_a_run_that_ended_while_in_line_leaves_it(
    api: httpx.AsyncClient,  # noqa: F811
    runtime: Runtime,
) -> None:
    ids = await board(api, posting=OLD)
    await queue_automatic(runtime, ids["posting"])
    # The user's own replaces the automatic one, whose task still waits its turn
    assert (await evaluate(api, ids["posting"])).status_code == 201

    waiting = await line(api)

    assert [(run["title"], run["automatic"]) for run in waiting["next"]] == [("posting", False)]
    assert waiting["next_total"] == 1
    assert (await stage(api, "evaluation"))[1]["skipped"] == 1


# What ended


async def test_a_failed_run_shows_as_failed_with_its_reason_though_its_task_succeeded(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
) -> None:
    ids = await board(api, posting=OLD)
    fake_llm.evaluation.respond_with(REJECTED)
    await evaluate(api, ids["posting"])
    await run_queued_tasks()
    with psycopg.connect(settings.database_url) as conn:
        [job] = conn.execute("SELECT status FROM procrastinate_jobs WHERE task_name = 'evaluate'")
    assert job == ("succeeded",)

    [run] = (await ended(api))["items"]

    assert (run["status"], run["outcome"]) == ("failed", None)
    assert run["failure"] == {"kind": "rejected", "reason": REJECTED.reason}
    assert (run["step"], run["title"], run["company"]) == ("evaluation", "posting", "Acme")
    assert (run["automatic"], run["model"]) == (False, "claude-opus-5-5")
    assert run["seconds"] >= 0
    assert (await stage(api, "evaluation"))[1]["failed"] == 1


async def test_a_done_run_says_what_it_came_to_and_what_its_own_calls_cost(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
) -> None:
    ids = await board(api, posting=OLD)
    apply = NO_DEAL_BREAKERS_JUDGED.model_copy(update={"score": 8, "recommendation": "apply"})
    fake_llm.evaluation.respond_with(apply)
    await evaluate(api, ids["posting"])
    await run_queued_tasks()
    # None of these is the run's: of another step, about another posting, or before it
    now = datetime.now(UTC)
    called(settings, now, 1, job_posting_id=ids["posting"], step="extraction")
    called(settings, now, 1)
    called(settings, now - timedelta(hours=1), 1, job_posting_id=ids["posting"])

    [run] = (await ended(api))["items"]

    assert run["outcome"] == {"text": "Score 8, apply", "good": True}
    assert run["cost"] == pytest.approx(0.0174)


async def test_every_step_shows_what_it_was_about(
    client: httpx.AsyncClient,
    settings: Settings,
    runtime: Runtime,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
    pull: Any,  # noqa: F811
) -> None:
    await report_adapters(client, *WAVE_1)
    await add_google_key(client)
    await rules(client)
    await found(client, "a-company")

    def decide(request: DecisionRequest) -> dict[str, Answer]:
        if "aggregator" in request.questions:
            return {"aggregator": noul(0.1), "it_services": noul(0.1)}
        out = json.loads(request.input)["title"] == "out"
        return {"title": noul(0.01), "location": noul(0.01)} if out else {}

    fake_llm.decisions.decide_with(decide)
    await pull(pulled("in", title="in"), pulled("out", title="out"), ats_board="a-company")
    await the_looks_run(runtime, run_queued_tasks)
    clipping = await client.post("/api/clippings", json={"pasted_text": PASTED_TEXT})
    await run_queued_tasks()

    by_subject = {
        (run["step"], run["title"]): run for run in (await ended(client, limit=50))["items"]
    }

    company = await entry(client, "a-company")
    checked = by_subject["board_check", company["company_name"]]
    assert checked["outcome"] == {"text": "Accepted", "good": False}
    assert checked["watchlist_entry_id"] == company["id"]
    assert checked["cost"] is not None
    assert by_subject["screening", "in"]["outcome"] == {"text": "Screened in", "good": True}
    assert by_subject["screening", "out"]["outcome"] == {
        "text": "Screened out: title, location",
        "good": False,
    }
    assert by_subject["extraction", "in"]["outcome"] == {"text": "Facts read", "good": False}
    assert by_subject["evaluation", "in"]["outcome"] == {"text": "Score 5, maybe", "good": False}
    pasted = by_subject["clipping", None]
    assert (pasted["id"], pasted["job_posting_id"]) == (clipping.json()["id"], None)
    assert (pasted["automatic"], pasted["cost"]) == (False, pytest.approx(0.0174))

    async def screening_of(posting_title: str, screened_in: bool | None) -> str:
        sql(settings, "UPDATE screening_runs SET screened_in = %s", screened_in)
        read = (await ended(client, step="screening"))["items"]
        [text] = [run["outcome"]["text"] for run in read if run["title"] == posting_title]
        return str(text)

    # Which thresholds it was judged by is not kept, so no score is blamed that passes now
    assert await screening_of("in", False) == (
        "Screened out: no score fails the thresholds of today"
    )
    assert await screening_of("in", None) == (
        "Not used: the posting or the rules changed meanwhile"
    )
    # Settled by the user since, or by another pull's check
    sql(settings, "UPDATE watchlist_entries SET board_decision = NULL")
    [check] = (await ended(client, step="board_check"))["items"]
    assert check["outcome"] == {"text": "Not used", "good": False}


async def test_an_abandoned_clippings_run_stays_done_or_failed_as_it_ended(
    client: httpx.AsyncClient, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    async def abandoned() -> int:
        clipping = await client.post("/api/clippings", json={"pasted_text": PASTED_TEXT})
        await run_queued_tasks()
        clipping_id: int = clipping.json()["id"]
        assert (await client.post(f"/api/clippings/{clipping_id}/abandon")).is_success
        return clipping_id

    done = await abandoned()
    fake_llm.manual_entry_extraction.respond_with(REJECTED)
    failed = await abandoned()

    [ended_well] = (await ended(client, status="done"))["items"]
    [ended_badly] = (await ended(client, status="failed"))["items"]
    assert (ended_well["id"], ended_well["failure"]) == (done, None)
    assert (ended_badly["id"], ended_badly["outcome"]) == (failed, None)
    assert ended_badly["failure"] == {"kind": "rejected", "reason": REJECTED.reason}


async def test_filters_search_every_ended_run_and_the_list_grows_by_its_limit(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
) -> None:
    names = [f"p{n:02}" for n in range(30)]
    ids = await board(api, **dict.fromkeys([*names, "mine", "broken", "unwanted"], OLD))
    for name in names:
        evaluated_as(settings, name, "done", "maybe")
    evaluated_as(settings, "mine", "done", "apply", automatic=False)
    evaluated_as(settings, "broken", "failed", automatic=False)
    evaluated_as(settings, "unwanted", "skipped")
    sql(settings, "UPDATE evaluations SET finished_at = now() - id * interval '1 minute'")

    first = await ended(api)
    assert (in_order(first["items"]), first["more"]) == (names[:20], True)
    assert await titles(api, limit=40) == [*names, "mine", "broken"]
    assert not (await ended(api, limit=32))["more"]
    # However far back
    assert await titles(api, started_by="user") == ["mine", "broken"]
    assert await titles(api, started_by="user", status="failed") == ["broken"]
    assert await titles(api, status="skipped") == ["unwanted"]
    assert await titles(api, status="done", started_by="app", limit=2) == names[:2]
    assert await titles(api, step="screening") == []
    assert await titles(api, step="evaluation", limit=1) == names[:1]
    assert (await api.get("/api/activity/ended", params={"limit": 0})).status_code == 422
    assert ids["mine"] == (await ended(api, started_by="user"))["items"][0]["job_posting_id"]


# What the ETL last reported


async def test_the_last_discovery_run_and_the_last_days_pulls_with_the_failing_companies(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    await report_adapters(client, *WAVE_1)
    search = await a_search(client)
    await filed(client, search, result("https://jobs.lever.co/acme"), host="jobs.lever.co")
    for board_name in ("well", "ill", "earlier"):
        await watched(client, f"https://jobs.lever.co/{board_name}")
    await ingested(client, pulled("p1"), ats_board="well")
    await report(client, error="Lever answered 500", ats_board="ill")
    await report(client, error="Lever answered 404", ats_board="earlier")
    sql(
        settings,
        "UPDATE watchlist_entries SET last_pull_at = last_pull_at - interval '2 days'"
        " WHERE ats_board = 'earlier'",
    )

    etl = (await shown(client))["etl"]

    assert (etl["checked_in_at"] is not None, etl["overdue"]) == (True, False)
    discovery = etl["discovery"]
    assert (discovery["search_runs"], discovery["failed"], discovery["error"]) == (1, 0, None)
    assert discovery["companies_added"] == 1
    pulls = etl["pulls"]
    assert {name: pulls[name] for name in ("ok", "failed", "not_pulled", "broken")} == {
        "ok": 1,
        "failed": 1,
        "not_pulled": 2,  # Discovery's, and the one pulled two days before
        "broken": 0,
    }
    [failing] = pulls["failing"]
    assert (failing["error"], failing["consecutive_failures"]) == ("Lever answered 500", 1)


async def test_the_etl_is_overdue_once_silent_for_more_than_25_hours(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    await report_adapters(client, *WAVE_1)
    for hours, overdue in ((24, False), (26, True)):
        sql(settings, "UPDATE adapter_reports SET reported_at = now() - %s", timedelta(hours=hours))
        assert (await shown(client))["etl"]["overdue"] is overdue


async def test_a_failed_search_run_shows_in_the_run_it_was_handed_out_in(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    await report_adapters(client, *WAVE_1)
    search = await a_search(client)
    await filed(client, search, result("https://jobs.lever.co/a"), host="jobs.lever.co")
    sql(settings, "UPDATE search_runs SET ran_at = ran_at - interval '2 days'")
    assert (await report_failure(client, search, "Timed out")).is_success

    discovery = (await shown(client))["etl"]["discovery"]

    assert (discovery["search_runs"], discovery["failed"]) == (1, 1)
    assert (discovery["companies_added"], discovery["error"]) == (0, "Timed out")


# Whose, and that nothing changes


async def test_only_the_owners_work_shows(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    runtime: Runtime,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
) -> None:
    ids = await refused(api, runtime, fake_llm, run_queued_tasks, other=OLD, done=OLD, queued=OLD)
    evaluated_as(settings, "done", "done", "maybe")
    sql(settings, "UPDATE evaluations SET finished_at = now() WHERE status = 'done'")
    screened(settings, "other")
    await evaluate(api, ids["queued"])
    await report(api)
    before = await shown(api)
    assert before["waits"] and before["lines"][0]["next"] and before["etl"]["pulls"]
    assert (await ended(api))["items"]

    another = uuid.uuid4()
    with psycopg.connect(settings.database_url) as conn:
        conn.execute("SET session_replication_role = 'replica'")
        owned = conn.execute(
            "SELECT table_name FROM information_schema.columns"
            " WHERE table_schema = 'public' AND column_name = 'owner_id'"
        ).fetchall()
        for (table,) in owned:
            conn.execute(f"UPDATE {table} SET owner_id = %s", (another,))  # noqa: S608

    read = await shown(api)
    assert (read["waits"], read["running"]) == ([], [])
    assert all(
        each["first_runs"] == NOTHING and each["ongoing"] == NOTHING for each in read["stages"]
    )
    assert all(each["next_total"] + each["later_total"] == 0 for each in read["lines"])
    assert (read["etl"]["discovery"], read["etl"]["pulls"]) == (None, None)
    assert read["etl"]["checked_in_at"] is not None
    assert await ended(api) == {"items": [], "more": False}


async def test_what_the_page_reads_cannot_change_anything(runtime: Runtime) -> None:
    async with runtime.sessions() as session:
        await activity.reading(session)
        with pytest.raises(InternalError, match="read-only transaction"):
            await session.execute(text("DELETE FROM waits"))
    # And only that: the connection goes back to the pool as it was
    for _ in range(3):
        async with runtime.sessions() as session:
            await session.execute(text("DELETE FROM waits"))
