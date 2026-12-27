"""Switching Screening, extraction and Evaluation on and off, each on its own: a stage that is off
is paused, so its automatic work waits, makes no call and is never lost, while whatever the user
starts goes ahead. `test_activity` covers how that shows."""

import asyncio
import json
import uuid
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime
from typing import Any

import httpx
import psycopg
import pytest
from board_helpers import ingested, pulled
from clipping_helpers import save_manual_entry
from sqlalchemy import text
from test_applications import start
from test_cover_letters import a_letter, cover_letter, generate
from test_pipeline_extraction import (
    FACTS,
    NEWER,
    NEWEST,
    NO_CREDIT,
    OLD,
    api,  # noqa: F401  # a fixture
    evaluated,
    extracted,
    listed,
    posting,
    try_again,
)
from test_provider_caps import set_cap, spend
from test_screening import DATA
from test_watchlist_view import sql

from job_scout.config import Settings
from job_scout.job_postings.models import JobPosting
from job_scout.llm.fake import NO_DEAL_BREAKERS_JUDGED, FakeLlm, FakeModelLister
from job_scout.llm.interface import Failure
from job_scout.llm_runs import domain as llm_runs
from job_scout.llm_runs.models import LlmRun
from job_scout.owners import LOCAL_USER_ID
from job_scout.pipeline_extraction import domain as pipeline_extraction
from job_scout.pipeline_extraction.tasks import PIPELINE_EXTRACTION, WORKER_EVALUATION
from job_scout.runtime import Runtime
from job_scout.screening import domain as screening
from job_scout.screening.tasks import SCREENING
from job_scout.settings import switches
from job_scout.settings.switches import SwitchedStage

RunTasks = Callable[[], Awaitable[None]]

STAGES: list[SwitchedStage] = ["screening", "extraction", "evaluation"]
RUN_TABLES = {
    "screening": "screening_runs",
    "extraction": "pipeline_extractions",
    "evaluation": "evaluations",
}


async def switch(client: httpx.AsyncClient, on: bool, *stages: SwitchedStage) -> dict[str, bool]:
    for stage in stages:
        response = await client.put(f"/api/settings/stage-switches/{stage}", json={"on": on})
        assert response.status_code == 200, response.text
    read: dict[str, bool] = response.json()
    return read


def screened(fake_llm: FakeLlm) -> list[str]:
    """The titles of the postings screened, in the order Google was called."""
    return [json.loads(call.input)["title"] for call in fake_llm.decisions.calls]


def called(fake_llm: FakeLlm) -> dict[str, list[str]]:
    """The titles each stage called its model for, in order."""
    return {
        "screening": screened(fake_llm),
        "extraction": extracted(fake_llm),
        "evaluation": evaluated(fake_llm),
    }


async def look(runtime: Runtime) -> None:
    """Both looks run, as they do every minute; what they queue has still to run."""
    await screening.queue_screening(runtime.sessions, runtime.task_queue, SCREENING)
    await pipeline_extraction.queue_work(
        runtime.sessions,
        runtime.task_queue,
        FakeModelLister(),
        PIPELINE_EXTRACTION,
        WORKER_EVALUATION,
    )


async def a_minute_passes(runtime: Runtime, run_queued_tasks: RunTasks) -> None:
    await look(runtime)
    await run_queued_tasks()


async def due(client: httpx.AsyncClient, stage: str) -> int:
    stages = (await client.get("/api/activity")).json()["stages"]
    [found] = [each for each in stages if each["step"] == stage]
    count: int = found["ongoing"]["due"]
    return count


def statuses(settings: Settings, stage: str) -> list[str]:
    """What became of each run of the stage, in order."""
    with psycopg.connect(settings.database_url) as conn:
        rows = conn.execute(f"SELECT status FROM {RUN_TABLES[stage]} ORDER BY id").fetchall()
    return [status for (status,) in rows]


def two(**fields: Any) -> list[dict[str, Any]]:
    return [
        pulled("old", title="Old", ats_published_at=OLD, **fields),
        pulled("new", title="New", ats_published_at=NEWEST, **fields),
    ]


# The switches


async def test_every_stage_is_on_until_switched_off_each_on_its_own(
    client: httpx.AsyncClient,
) -> None:
    everything_on = dict.fromkeys(STAGES, True)
    assert (await client.get("/api/settings/stage-switches")).json() == everything_on

    for stage in STAGES:
        assert await switch(client, False, stage) == {**everything_on, stage: False}
        assert (await client.get("/api/settings/stage-switches")).json()[stage] is False
        assert await switch(client, True, stage) == everything_on


async def test_only_the_automatic_stages_have_a_switch(client: httpx.AsyncClient) -> None:
    for stage in ("board_check", "cover_letter", "nothing"):
        response = await client.put(f"/api/settings/stage-switches/{stage}", json={"on": False})
        assert response.status_code == 422


async def test_an_owners_switch_is_theirs_alone(runtime: Runtime) -> None:
    another = uuid.uuid4()
    async with runtime.sessions() as session:
        await switches.save(
            session, runtime.task_queue, owner_id=another, stage="screening", on=False
        )
        assert await switches.switched_off(session, owner_id=another) == {"screening"}
        assert await switches.switched_off(session, owner_id=LOCAL_USER_ID) == frozenset()


# Each stage off


async def test_with_screening_off_new_postings_wait_unscreened_until_it_is_on_again(
    api: httpx.AsyncClient,  # noqa: F811
    runtime: Runtime,
    run_queued_tasks: RunTasks,
    fake_llm: FakeLlm,
    settings: Settings,
) -> None:
    await switch(api, False, "screening")
    await ingested(api, *two())
    await run_queued_tasks()
    await a_minute_passes(runtime, run_queued_tasks)

    assert called(fake_llm) == {"screening": [], "extraction": [], "evaluation": []}
    assert statuses(settings, "screening") == []  # none was even queued
    assert (await posting(api, "new"))["screened_in"] is None
    assert await due(api, "screening") == 2

    # No look of the minute's is needed: switching it on asks for one
    await switch(api, True, "screening")
    await run_queued_tasks()

    newest_first = ["New", "Old"]
    assert called(fake_llm) == dict.fromkeys(STAGES, newest_first)


async def test_postings_pulled_while_screening_was_off_go_ahead_of_older_ones_still_in_line(
    api: httpx.AsyncClient,  # noqa: F811
    runtime: Runtime,
    run_queued_tasks: RunTasks,
    fake_llm: FakeLlm,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Though the older ones fill all the room there is under way."""
    monkeypatch.setattr(screening, "QUEUED_AT_MOST", 2)
    await ingested(api, *two())
    await look(runtime)
    assert statuses(settings, "screening") == ["queued"] * 2
    await switch(api, False, "screening")
    newest = pulled("newest", title="Newest", ats_published_at="2027-01-01T00:00:00Z")
    await ingested(api, newest, ats_board="globex")

    await switch(api, True, "screening")
    await run_queued_tasks()

    assert screened(fake_llm)[:2] == ["Newest", "New"]
    await a_minute_passes(runtime, run_queued_tasks)
    assert screened(fake_llm) == ["Newest", "New", "Old"]


async def one_in_line_and_a_newer_one_due(
    api: httpx.AsyncClient,  # noqa: F811
    runtime: Runtime,
    run_queued_tasks: RunTasks,
    settings: Settings,
    stage: SwitchedStage,
    *,
    newer: Sequence[dict[str, Any]] = (),
) -> None:
    """The stage switched off with a run of the older posting in line, and none of the newer."""
    await switch(api, False, stage)
    old, new = two()
    newer = newer or [new]
    await ingested(api, old, *newer)
    await run_queued_tasks()
    sql(settings, "UPDATE job_postings SET closed_at = now() WHERE title <> 'Old'")
    sql(settings, "UPDATE stage_switches SET switched_on = true")
    await look(runtime)
    await switch(api, False, stage)
    sql(settings, "UPDATE job_postings SET closed_at = NULL")
    assert statuses(settings, stage) == ["queued"]
    assert await due(api, stage) == len(newer)


@pytest.mark.parametrize("stage", STAGES)
async def test_a_run_in_line_since_before_the_pause_never_starts_ahead_of_the_look(
    api: httpx.AsyncClient,  # noqa: F811
    runtime: Runtime,
    run_queued_tasks: RunTasks,
    fake_llm: FakeLlm,
    settings: Settings,
    stage: SwitchedStage,
) -> None:
    """Another slot of the worker may get to it first."""
    await one_in_line_and_a_newer_one_due(api, runtime, run_queued_tasks, settings, stage)
    await switch(api, True, stage)
    looks = ("queue_screening", "queue_pipeline_work")
    sql(settings, "DELETE FROM procrastinate_jobs WHERE task_name = ANY(%s)", list(looks))
    await run_queued_tasks()
    # A posting's extraction skipped asks for a look itself; the others wait for the next one
    assert statuses(settings, stage)[0] == "skipped"

    await a_minute_passes(runtime, run_queued_tasks)
    assert called(fake_llm)[stage] == ["New", "Old"]


@pytest.mark.parametrize("stage", STAGES)
async def test_with_every_slot_at_work_the_newest_still_go_first_once_the_stage_is_back_on(
    api: httpx.AsyncClient,  # noqa: F811
    runtime: Runtime,
    run_queued_tasks: RunTasks,
    fake_llm: FakeLlm,
    settings: Settings,
    stage: SwitchedStage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    newer = [
        pulled(f"p{day}", title=f"Day {day}", ats_published_at=f"2026-12-{day:02}T09:30:00Z")
        for day in range(1, 13)
    ]
    await one_in_line_and_a_newer_one_due(
        api, runtime, run_queued_tasks, settings, stage, newer=newer
    )

    async def a_while(_: Any) -> None:
        await asyncio.sleep(0.05)

    on_call(fake_llm, stage, a_while)
    monkeypatch.setattr(settings, "worker_concurrency", 4)
    await switch(api, True, stage)
    await run_queued_tasks()
    await a_minute_passes(runtime, run_queued_tasks)

    order = called(fake_llm)[stage]
    assert sorted(order) == sorted(["Old", *(each["title"] for each in newer)])
    assert "Old" in order[-4:]  # the last ones overlap


@pytest.mark.parametrize("stage", STAGES)
async def test_the_look_waits_for_a_run_from_before_the_pause_that_is_being_started(
    api: httpx.AsyncClient,  # noqa: F811
    runtime: Runtime,
    run_queued_tasks: RunTasks,
    fake_llm: FakeLlm,
    settings: Settings,
    stage: SwitchedStage,
) -> None:
    """So that its posting is queued afresh by that look, and not a minute later."""
    await one_in_line_and_a_newer_one_due(api, runtime, run_queued_tasks, settings, stage)
    await switch(api, True, stage)
    async with runtime.sessions() as starting:
        table = RUN_TABLES[stage]
        await starting.execute(text(f"SELECT 1 FROM {table} FOR UPDATE"))
        looking = asyncio.create_task(look(runtime))
        await asyncio.sleep(0.3)
        assert not looking.done()
        await starting.rollback()
    await asyncio.wait_for(looking, timeout=10)

    assert statuses(settings, stage) == ["skipped", "queued", "queued"]
    await run_queued_tasks()
    assert called(fake_llm)[stage] == ["New", "Old"]


async def test_switching_on_a_stage_that_is_on_leaves_its_runs_in_line(
    api: httpx.AsyncClient,  # noqa: F811
    runtime: Runtime,
    settings: Settings,
) -> None:
    await ingested(api, *two())
    await look(runtime)
    await switch(api, True, "screening")
    await look(runtime)
    assert statuses(settings, "screening") == ["queued"] * 2


async def test_with_screening_off_only_postings_screened_in_on_their_current_text_go_on(
    api: httpx.AsyncClient,  # noqa: F811
    runtime: Runtime,
    run_queued_tasks: RunTasks,
    fake_llm: FakeLlm,
) -> None:
    await switch(api, False, "extraction")
    await ingested(api, *two())
    await run_queued_tasks()  # both screen in, and wait for their extraction
    await switch(api, False, "screening")
    fake_llm.decisions.calls.clear()
    edited = pulled("old", title="Edited", ats_published_at=OLD)
    unscreened = pulled("unscreened", title="Unscreened", ats_published_at=NEWER)
    await ingested(api, edited, unscreened, pulled("new", title="New", ats_published_at=NEWEST))

    await switch(api, True, "extraction")
    await run_queued_tasks()
    await a_minute_passes(runtime, run_queued_tasks)

    assert called(fake_llm) == {"screening": [], "extraction": ["New"], "evaluation": ["New"]}

    await switch(api, True, "screening")
    await run_queued_tasks()

    waited = ["Unscreened", "Edited"]
    assert called(fake_llm) == {
        "screening": waited,
        "extraction": ["New", *waited],
        "evaluation": ["New", *waited],
    }


async def test_with_extraction_off_evaluation_waits_too_and_both_follow_once_it_is_on(
    api: httpx.AsyncClient,  # noqa: F811
    runtime: Runtime,
    run_queued_tasks: RunTasks,
    fake_llm: FakeLlm,
) -> None:
    await switch(api, False, "extraction")
    await ingested(api, *two())
    await run_queued_tasks()
    await a_minute_passes(runtime, run_queued_tasks)

    assert called(fake_llm) == {"screening": ["New", "Old"], "extraction": [], "evaluation": []}

    await switch(api, True, "extraction")
    await run_queued_tasks()

    assert called(fake_llm) == dict.fromkeys(STAGES, ["New", "Old"])
    assert await listed(api, "inbox") == ["New", "Old"]


async def test_with_evaluation_off_extraction_goes_on_and_all_due_is_evaluated_once_it_is_on(
    api: httpx.AsyncClient,  # noqa: F811
    runtime: Runtime,
    run_queued_tasks: RunTasks,
    fake_llm: FakeLlm,
) -> None:
    await switch(api, False, "evaluation")
    await ingested(api, *two())
    await run_queued_tasks()
    await a_minute_passes(runtime, run_queued_tasks)

    in_order = ["New", "Old"]
    assert called(fake_llm) == {"screening": in_order, "extraction": in_order, "evaluation": []}
    assert await due(api, "evaluation") == 2

    await switch(api, True, "evaluation")
    await run_queued_tasks()

    assert evaluated(fake_llm) == in_order


@pytest.mark.parametrize("queued", [True, False])
async def test_with_extraction_off_what_was_extracted_already_waits_for_its_evaluation(
    api: httpx.AsyncClient,  # noqa: F811
    runtime: Runtime,
    run_queued_tasks: RunTasks,
    fake_llm: FakeLlm,
    settings: Settings,
    queued: bool,
) -> None:
    await switch(api, False, "evaluation")
    await ingested(api, *two())
    await run_queued_tasks()
    if queued:  # its Evaluations are in line as extraction is switched off
        await switch(api, True, "evaluation")
        await look(runtime)
    await switch(api, False, "extraction")
    await switch(api, True, "evaluation")
    await run_queued_tasks()
    await a_minute_passes(runtime, run_queued_tasks)

    assert evaluated(fake_llm) == []
    assert statuses(settings, "evaluation") == (["skipped"] * 2 if queued else [])
    assert await due(api, "evaluation") == 2

    await switch(api, True, "extraction")
    await run_queued_tasks()
    in_order = ["New", "Old"]
    assert (extracted(fake_llm), evaluated(fake_llm)) == (in_order, in_order)


@pytest.mark.parametrize("queued", [True, False])
async def test_with_screening_off_a_later_text_of_a_posting_evaluated_anyway_waits_for_it(
    api: httpx.AsyncClient,  # noqa: F811
    runtime: Runtime,
    run_queued_tasks: RunTasks,
    fake_llm: FakeLlm,
    settings: Settings,
    queued: bool,
) -> None:
    """The user asked for the text it had: a later one is automatic work, on a text that is not
    screened."""
    await ingested(api, pulled("p1", title="First"))
    await run_queued_tasks()
    posting_id = (await posting(api, "p1"))["id"]
    await api.post(f"/api/job-postings/{posting_id}/evaluate-anyway")
    await run_queued_tasks()
    if not queued:
        await switch(api, False, "screening")
    await ingested(api, pulled("p1", title="Second"))
    if queued:  # its extraction is in line as Screening is switched off
        async with runtime.sessions() as session:
            [run] = await pipeline_extraction.due_extraction(session, owner_id=LOCAL_USER_ID)
            await llm_runs.commit_and_enqueue(
                session, runtime.task_queue, FakeModelLister(), PIPELINE_EXTRACTION, run
            )
        await switch(api, False, "screening")
    await run_queued_tasks()
    await a_minute_passes(runtime, run_queued_tasks)
    assert called(fake_llm) == dict.fromkeys(STAGES, ["First"])
    assert statuses(settings, "extraction") == ["done", *(["skipped"] if queued else [])]

    await switch(api, True, "screening")
    await run_queued_tasks()
    assert called(fake_llm) == dict.fromkeys(STAGES, ["First", "Second"])


@pytest.mark.parametrize("queued", [True, False])
@pytest.mark.parametrize("focus_check_due", [True, False])
async def test_with_screening_off_a_later_text_that_did_not_screen_in_waits_though_asked_anyway(
    api: httpx.AsyncClient,  # noqa: F811
    runtime: Runtime,
    run_queued_tasks: RunTasks,
    fake_llm: FakeLlm,
    settings: Settings,
    focus_check_due: bool,
    queued: bool,
) -> None:
    """Screened, but out, or due a Focus check still."""
    await ingested(api, pulled("p1", title="First"))
    await run_queued_tasks()
    posting_id = (await posting(api, "p1"))["id"]
    await api.post(f"/api/job-postings/{posting_id}/evaluate-anyway")
    await run_queued_tasks()
    await switch(api, False, "extraction")
    await ingested(api, pulled("p1", title="Second"))
    await run_queued_tasks()
    sql(
        settings,
        "UPDATE job_postings SET screened_in = false, focus_check_due = %s",
        focus_check_due,
    )
    if queued:  # its extraction is in line as Screening is switched off
        sql(settings, "UPDATE stage_switches SET switched_on = true")
        await pipeline_extraction.queue_work(
            runtime.sessions,
            runtime.task_queue,
            FakeModelLister(),
            PIPELINE_EXTRACTION,
            WORKER_EVALUATION,
        )
    await switch(api, False, "screening")
    await switch(api, True, "extraction")
    await run_queued_tasks()
    await a_minute_passes(runtime, run_queued_tasks)
    assert (extracted(fake_llm), evaluated(fake_llm)) == (["First"], ["First"])
    assert statuses(settings, "extraction") == ["done", *(["skipped"] if queued else [])]

    # Asked again, it is work the user started
    await api.post(f"/api/job-postings/{posting_id}/evaluate-anyway")
    await run_queued_tasks()
    assert (extracted(fake_llm), evaluated(fake_llm)) == (["First", "Second"],) * 2


async def test_first_runs_work_is_held_as_the_rest_is(
    api: httpx.AsyncClient,  # noqa: F811
    runtime: Runtime,
    run_queued_tasks: RunTasks,
    fake_llm: FakeLlm,
    settings: Settings,
) -> None:
    await switch(api, False, *STAGES)
    await ingested(api, *two())
    sql(settings, "UPDATE job_postings SET in_first_run = true WHERE title = 'Old'")
    for stage in STAGES:
        await a_minute_passes(runtime, run_queued_tasks)
        assert called(fake_llm)[stage] == []
        await switch(api, True, stage)
        await run_queued_tasks()
        assert sorted(called(fake_llm)[stage]) == ["New", "Old"]


# Runs there already as the stage is switched off


async def queued_runs(
    client: httpx.AsyncClient, runtime: Runtime, run_queued_tasks: RunTasks, stage: SwitchedStage
) -> None:
    """Two postings whose run of the stage is on the queue, not started."""
    await switch(client, False, stage)
    await ingested(client, *two())
    await run_queued_tasks()
    await switch(client, True, stage)
    await look(runtime)


@pytest.mark.parametrize("stage", STAGES)
async def test_runs_queued_as_their_stage_is_switched_off_make_no_call_and_stay_due(
    api: httpx.AsyncClient,  # noqa: F811
    runtime: Runtime,
    run_queued_tasks: RunTasks,
    fake_llm: FakeLlm,
    settings: Settings,
    stage: SwitchedStage,
) -> None:
    await queued_runs(api, runtime, run_queued_tasks, stage)
    assert statuses(settings, stage) == ["queued", "queued"]

    await switch(api, False, stage)
    await run_queued_tasks()

    assert called(fake_llm)[stage] == []
    assert statuses(settings, stage) == ["skipped", "skipped"]
    assert await due(api, stage) == 2

    await switch(api, True, stage)
    await run_queued_tasks()

    assert called(fake_llm)[stage] == ["New", "Old"]
    assert evaluated(fake_llm) == ["New", "Old"]


@pytest.mark.parametrize("stage", STAGES)
async def test_a_run_under_way_finishes_and_the_next_does_not_start(
    api: httpx.AsyncClient,  # noqa: F811
    runtime: Runtime,
    run_queued_tasks: RunTasks,
    fake_llm: FakeLlm,
    settings: Settings,
    stage: SwitchedStage,
) -> None:
    async def switched_off_meanwhile(_: Any) -> None:
        await switch(api, False, stage)

    await queued_runs(api, runtime, run_queued_tasks, stage)
    on_call(fake_llm, stage, switched_off_meanwhile)
    await run_queued_tasks()

    assert called(fake_llm)[stage] == ["New"]
    assert statuses(settings, stage) == ["done", "skipped"]
    assert await due(api, stage) == 1


@pytest.mark.parametrize("stage", STAGES)
async def test_a_failed_call_is_not_tried_again_while_the_stage_is_off(
    api: httpx.AsyncClient,  # noqa: F811
    run_queued_tasks: RunTasks,
    fake_llm: FakeLlm,
    settings: Settings,
    stage: SwitchedStage,
) -> None:
    async def switched_off_meanwhile(_: Any) -> None:
        await switch(api, False, stage)

    async def nothing(_: Any) -> None:
        return None

    failure = Failure("error", "Overloaded")
    fake_llm.decisions.respond_with(failure if stage == "screening" else {})
    fake_llm.pipeline_extraction.respond_with(failure if stage == "extraction" else FACTS)
    fake_llm.evaluation.respond_with(failure if stage == "evaluation" else NO_DEAL_BREAKERS_JUDGED)
    on_call(fake_llm, stage, switched_off_meanwhile)
    await ingested(api, pulled("p1"))
    await run_queued_tasks()

    assert called(fake_llm)[stage] == [DATA]
    assert statuses(settings, stage) == ["skipped"]
    assert await due(api, stage) == 1

    on_call(fake_llm, stage, nothing)
    fake_llm.decisions.respond_with({})
    fake_llm.pipeline_extraction.respond_with(FACTS)
    fake_llm.evaluation.respond_with(NO_DEAL_BREAKERS_JUDGED)
    await switch(api, True, stage)
    await run_queued_tasks()
    assert await listed(api, "inbox") == [DATA]


def on_call(fake_llm: FakeLlm, stage: str, hook: Callable[[Any], Awaitable[None]]) -> None:
    """Run the hook during each call of the stage."""
    match stage:
        case "screening":
            fake_llm.decisions.while_answering(hook)
        case "extraction":
            fake_llm.pipeline_extraction.while_answering(hook)
        case _:
            fake_llm.evaluation.while_answering(hook)


async def save_off(runtime: Runtime, stage: SwitchedStage) -> None:
    async with runtime.sessions() as session:
        await switches.save(
            session, runtime.task_queue, owner_id=LOCAL_USER_ID, stage=stage, on=False
        )


async def test_a_run_may_start_on_a_switch_only_until_it_is_saved_as_off(
    runtime: Runtime,
) -> None:
    """A start under way as the user switches the stage off is seen through first, so once the
    switch is saved no run that had not started does."""
    async with runtime.sessions() as starting:
        read = await switches.switched_off(starting, owner_id=LOCAL_USER_ID, lock=True)
        assert read == frozenset()
        saving = asyncio.create_task(save_off(runtime, "extraction"))
        await asyncio.sleep(0.3)
        assert not saving.done()

        # Others start meanwhile: none waits behind the save, which waits for them
        async with asyncio.timeout(5), runtime.sessions() as another:
            await switches.switched_off(another, owner_id=LOCAL_USER_ID, lock=True)

        await starting.commit()
        await asyncio.wait_for(saving, timeout=5)
        read = await switches.switched_off(starting, owner_id=LOCAL_USER_ID, lock=True)
        assert read == {"extraction"}


@pytest.mark.parametrize("stage", STAGES)
async def test_a_look_under_way_is_seen_through_before_its_stage_is_saved_as_off(
    api: httpx.AsyncClient,  # noqa: F811
    runtime: Runtime,
    run_queued_tasks: RunTasks,
    fake_llm: FakeLlm,
    settings: Settings,
    stage: SwitchedStage,
) -> None:
    """So no run is queued once the switch is saved, to fail for want of a key removed since,
    say, and count as having read its posting."""
    await switch(api, False, stage)
    await ingested(api, pulled("p1"))
    await run_queued_tasks()
    sql(settings, "UPDATE stage_switches SET switched_on = true")  # with no look asked for

    async with runtime.sessions() as looking:
        runs: Sequence[LlmRun]
        match stage:
            case "screening":
                now = datetime.now(UTC)
                runs = await screening.to_screen(looking, owner_id=LOCAL_USER_ID, now=now)
            case "extraction":
                runs = await pipeline_extraction.due_extraction(looking, owner_id=LOCAL_USER_ID)
            case "evaluation":
                runs = await pipeline_extraction.due_evaluation(looking, owner_id=LOCAL_USER_ID)
        assert len(runs) == 1
        saving = asyncio.create_task(save_off(runtime, stage))
        await asyncio.sleep(0.3)
        assert not saving.done()
        await looking.rollback()
        await asyncio.wait_for(saving, timeout=5)

    assert (await api.delete("/api/settings/providers/anthropic/key")).is_success
    await a_minute_passes(runtime, run_queued_tasks)
    assert statuses(settings, stage) == []
    assert called(fake_llm)[stage] == []


# With waits in place


@pytest.mark.parametrize("stage", ["extraction", "evaluation"])
async def test_runs_a_cap_holds_stay_uncalled_and_due_when_it_lifts_with_their_stage_off(
    api: httpx.AsyncClient,  # noqa: F811
    run_queued_tasks: RunTasks,
    fake_llm: FakeLlm,
    settings: Settings,
    stage: SwitchedStage,
) -> None:
    async def cap_reached(_: Any) -> None:
        spend(settings, 25)

    if stage == "extraction":
        spend(settings, 25)
    else:
        fake_llm.pipeline_extraction.while_answering(cap_reached)
    await ingested(api, pulled("p1"))
    await run_queued_tasks()
    assert statuses(settings, stage) == ["waiting"]

    await switch(api, False, stage)
    await set_cap(api, None)  # lifts the wait
    await run_queued_tasks()

    assert called(fake_llm)[stage] == []
    assert (await api.get("/api/waits")).json() == []
    assert await due(api, stage) == 1

    await switch(api, True, stage)
    await run_queued_tasks()
    assert evaluated(fake_llm) == [DATA]


async def test_the_call_tried_for_a_refused_account_is_never_one_of_a_stage_switched_off(
    api: httpx.AsyncClient,  # noqa: F811
    run_queued_tasks: RunTasks,
    fake_llm: FakeLlm,
) -> None:
    fake_llm.evaluation.respond_with(NO_CREDIT, NO_DEAL_BREAKERS_JUDGED)
    await ingested(api, pulled("read", title="Read", ats_published_at=NEWEST))
    await run_queued_tasks()  # extracted, and its Evaluation refused
    await ingested(api, pulled("unread", title="Unread", ats_published_at=OLD), ats_board="globex")
    await run_queued_tasks()  # its extraction is held by the same refusal
    assert (extracted(fake_llm), evaluated(fake_llm)) == (["Read"], ["Read"])

    await switch(api, False, "evaluation")
    await try_again(api)
    await run_queued_tasks()

    # The newest is passed over for the one whose stage is on, whose call lifts the wait
    assert (extracted(fake_llm), evaluated(fake_llm)) == (["Read", "Unread"], ["Read"])
    assert (await api.get("/api/waits")).json() == []

    await switch(api, True, "evaluation")
    await run_queued_tasks()
    assert evaluated(fake_llm) == ["Read", "Read", "Unread"]


async def test_a_wait_does_not_claim_the_screenings_its_switch_holds(
    api: httpx.AsyncClient,  # noqa: F811
    run_queued_tasks: RunTasks,
    fake_llm: FakeLlm,
) -> None:
    fake_llm.decisions.respond_with(NO_CREDIT)
    await ingested(api, pulled("held"))
    await run_queued_tasks()
    await switch(api, False, "screening")
    await ingested(api, pulled("switched-off"), ats_board="globex")
    await run_queued_tasks()

    [wait] = (await api.get("/api/waits")).json()
    assert (wait["provider"], wait["waiting_postings"]) == ("google", 0)
    assert await due(api, "screening") == 2


# What the user starts


async def test_what_the_user_starts_runs_with_every_stage_off(
    api: httpx.AsyncClient,  # noqa: F811
    runtime: Runtime,
    run_queued_tasks: RunTasks,
    fake_llm: FakeLlm,
) -> None:
    await switch(api, False, *STAGES)
    await ingested(api, pulled("p1", title="Asked for"))
    await a_minute_passes(runtime, run_queued_tasks)
    posting_id = (await posting(api, "p1"))["id"]

    # A posting evaluated anyway: extracted and evaluated, though not even screened
    response = await api.post(f"/api/job-postings/{posting_id}/evaluate-anyway")
    assert response.status_code == 200, response.text
    await run_queued_tasks()
    asked_for = ["Asked for"]
    assert called(fake_llm) == {
        "screening": [],
        "extraction": asked_for,
        "evaluation": asked_for,
    }

    # Its Evaluation run again, by itself and with every unacted posting's
    assert (await api.post(f"/api/job-postings/{posting_id}/evaluations")).status_code == 201
    await run_queued_tasks()
    assert evaluated(fake_llm) == asked_for * 2
    assert (await api.post("/api/evaluations/rerun-unacted")).is_success
    await run_queued_tasks()
    assert evaluated(fake_llm) == asked_for * 3

    # A Manual Entry: its Clipping is read, and the posting evaluated
    entry = await save_manual_entry(api, run_queued_tasks)
    await run_queued_tasks()
    assert len(fake_llm.manual_entry_extraction.calls) == 1
    assert evaluated(fake_llm) == [*asked_for * 3, "Senior Data Engineer"]

    # A Cover Letter
    application = (await start(api, entry["id"])).json()
    fake_llm.cover_letter.respond_with(a_letter())
    assert (await generate(api, application["id"])).status_code == 201
    await run_queued_tasks()
    assert (await cover_letter(api, application["id"]))["generation"]["status"] == "done"


async def test_evaluate_now_goes_past_a_stage_switched_off(
    api: httpx.AsyncClient,  # noqa: F811
    runtime: Runtime,
    run_queued_tasks: RunTasks,
    fake_llm: FakeLlm,
) -> None:
    await switch(api, False, "extraction", "evaluation")
    await ingested(api, pulled("p1"))
    await run_queued_tasks()
    posting_id = (await posting(api, "p1"))["id"]

    assert (await api.post(f"/api/job-postings/{posting_id}/evaluate-now")).status_code == 200
    await run_queued_tasks()
    await switch(api, True, "extraction", "evaluation")
    await a_minute_passes(runtime, run_queued_tasks)

    # Once: nothing is left for the automatic work to do
    assert (extracted(fake_llm), evaluated(fake_llm)) == ([DATA], [DATA])


async def test_a_text_changed_after_evaluate_anyway_waits_for_the_stages_switched_off(
    api: httpx.AsyncClient,  # noqa: F811
    runtime: Runtime,
    run_queued_tasks: RunTasks,
    fake_llm: FakeLlm,
) -> None:
    """The user asked for the first text; its later ones are automatic work."""
    await ingested(api, pulled("p1", title="First"))
    await run_queued_tasks()
    posting_id = (await posting(api, "p1"))["id"]
    await api.post(f"/api/job-postings/{posting_id}/evaluate-anyway")
    await run_queued_tasks()
    await switch(api, False, "extraction")
    await ingested(api, pulled("p1", title="Second"))
    await run_queued_tasks()
    await a_minute_passes(runtime, run_queued_tasks)
    assert (extracted(fake_llm), evaluated(fake_llm)) == (["First"], ["First"])

    await switch(api, True, "extraction")
    await run_queued_tasks()
    assert (extracted(fake_llm), evaluated(fake_llm)) == (["First", "Second"],) * 2
    async with runtime.sessions() as session:
        assert (await session.get_one(JobPosting, posting_id)).evaluate_anyway
