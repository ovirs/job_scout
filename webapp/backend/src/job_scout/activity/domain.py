"""The Activity page: what the app is working on, what is held and why, and what failed.

Nothing here changes anything, which the database makes sure of (see `reading`). The run tables say
what became of each piece of work (see `runs`), and each rule is its own package's: what is due is
found by the conditions the looks queue it by, what a wait holds by `waits.covers`, and which
stages are switched off by `settings.switches`.
"""

import uuid
from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from job_scout.activity import runs
from job_scout.activity import worker as workers
from job_scout.activity.etl import etl
from job_scout.activity.runs import STAGES, Counted, EndedStatus
from job_scout.activity.schemas import (
    ActivityRead,
    ActivityState,
    EndedRunsRead,
    LineRead,
    LookRead,
    RunningRunRead,
    RunStep,
    StageCountsRead,
    StageRead,
    StageStep,
    SwitchedOffRead,
    WorkerRead,
)
from job_scout.board_checks import domain as board_checks
from job_scout.evaluations.models import Evaluation
from job_scout.llm.interface import ModelChoice, ModelLister
from job_scout.llm_runs import domain as llm_runs
from job_scout.llm_runs.schemas import WaitRead
from job_scout.pipeline_extraction import domain as pipeline_extraction
from job_scout.pipeline_extraction.models import PipelineExtraction
from job_scout.screening import domain as screening
from job_scout.settings import domain as provider_settings
from job_scout.settings import screening as screening_settings
from job_scout.settings import switches
from job_scout.settings.switches import SwitchedStage
from job_scout.waits import domain as waits
from job_scout.waits.models import Wait

# How far back what ended is counted
ENDED_WITHIN = timedelta(hours=24)

# The postings that need each stage, First Runs' (True) apart
type Due = dict[SwitchedStage, dict[bool, set[int]]]

# The postings whose automatic work a stage switched off holds: by that stage, then by the stage
# the work is of and whether it is a First Run's
type Held = dict[SwitchedStage, dict[tuple[SwitchedStage, bool], set[int]]]


async def reading(session: AsyncSession) -> None:
    """Read everything that follows as it is now, so that the numbers agree though the worker
    changes them meanwhile, and refuse any change. The session must not have read anything yet."""
    await session.connection(
        execution_options={"isolation_level": "REPEATABLE READ", "postgresql_readonly": True}
    )


async def activity(
    session: AsyncSession,
    lister: ModelLister,
    tasks: Sequence[llm_runs.AnyTask],
    *,
    owner_id: uuid.UUID,
    slots: int,
    now: datetime,
) -> ActivityRead:
    worker = await workers.worker(session, slots=slots, now=now)
    looks = await workers.looks(session, now=now)
    held = await llm_runs.shown(session, tasks, owner_id=owner_id, now=now)
    running = await runs.running(session, owner_id=owner_id)
    lines = await runs.lines(session, owner_id=owner_id, now=now)
    off = await switches.switched_off(session, owner_id=owner_id)
    counted = await runs.counted(session, owner_id=owner_id, ended_since=now - ENDED_WITHIN)
    due = await _due(session, owner_id)
    held_off = await _held_by_switches(session, due, off, owner_id=owner_id)
    return ActivityRead(
        as_of=now,
        state=_state(
            worker,
            looks,
            some_held=bool(off) or any(postings for _, postings in held),
            running=running,
            all_work=lines[0],
        ),
        worker=worker,
        looks=looks,
        waits=[WaitRead.of(wait, postings) for wait, postings in held],
        switched_off=[
            SwitchedOffRead(stage=stage, postings=len(set().union(*held_off[stage].values())))
            for stage in switches.STAGES
            if stage in off
        ],
        stages=await _stages(
            session,
            lister,
            owner_id=owner_id,
            in_place=[wait for wait, _ in held],
            off=off,
            held_off=held_off,
            counted=counted,
            due=due,
            boards_due=await board_checks.due(session, owner_id=owner_id),
        ),
        running=running,
        lines=lines,
        max_attempts=llm_runs.ATTEMPTS,
        etl=await etl(session, owner_id=owner_id, now=now),
    )


def _state(
    worker: WorkerRead,
    looks: Iterable[LookRead],
    *,
    some_held: bool,
    running: Sequence[RunningRunRead],
    all_work: LineRead,
) -> ActivityState:
    """The worst news first. A run between two tries, or put off, is in line too: there is work
    left to do."""
    if not worker.running:
        return "worker_not_running"
    if any(look.late for look in looks):
        return "not_looking_for_work"
    if running or all_work.next_total or all_work.later_total:
        return "working_some_held" if some_held else "working"
    return "idle_some_held" if some_held else "idle"


async def _stages(
    session: AsyncSession,
    lister: ModelLister,
    *,
    owner_id: uuid.UUID,
    in_place: Sequence[Wait],
    off: frozenset[SwitchedStage],
    held_off: Held,
    counted: Sequence[Counted],
    due: Due,
    boards_due: dict[bool, int],
) -> list[StageRead]:
    """Each stage's work, and which of these waits and of the stages switched off hold it."""
    choices = await _choices_of_due_work(session, lister, owner_id)

    def switched_off(step: StageStep, first_run: bool) -> list[SwitchedStage]:
        """Its own switch, and extraction's for Evaluation, whatever is to do; Screening's only
        for what may still come, since what screened in already goes on."""
        always = {step} | (
            pipeline_extraction.HELD_BY[Evaluation] if step == "evaluation" else set()
        )
        up_to_it = STAGES[: STAGES.index(step) + 1]
        return [
            stage
            for stage in switches.STAGES
            if stage in off
            and stage in up_to_it
            and (
                stage in always
                or any(
                    postings
                    for (of, of_first_run), postings in held_off[stage].items()
                    if of in up_to_it and of_first_run == first_run
                )
            )
        ]

    def counts(step: StageStep, first_run: bool) -> StageCountsRead:
        mine = [each for each in counted if (each.step, each.first_run) == (step, first_run)]
        if step == "board_check":
            due_now = boards_due.get(first_run, 0)
        else:
            due_now = len(due[step][first_run])
        calls = {
            (each.provider, each.model)
            for each in mine
            if each.status == "waiting" and each.provider is not None and each.model is not None
        }
        choice = choices.get(step)
        if due_now and choice is not None:
            calls.add((choice.provider, choice.model))
        return StageCountsRead(
            due=due_now,
            queued=_total(mine, "queued"),
            running=_total(mine, "running"),
            waiting=_total(mine, "waiting"),
            done=_total(mine, "done"),
            failed=_total(mine, "failed"),
            skipped=_total(mine, "skipped"),
            held_by=[
                wait.id
                for wait in in_place
                if any(
                    waits.covers(wait, provider=provider, model=model, first_run=first_run)
                    for provider, model in calls
                    if provider is not None and model is not None
                )
            ],
            switched_off=switched_off(step, first_run),
        )

    return [
        StageRead(step=step, first_runs=counts(step, True), ongoing=counts(step, False))
        for step in STAGES
    ]


async def _held_by_switches(
    session: AsyncSession,
    due: Due,
    off: frozenset[SwitchedStage],
    *,
    owner_id: uuid.UUID,
) -> Held:
    """The postings whose automatic work, not started, each stage switched off holds: its own;
    for extraction, Evaluation's too, unless that is switched off itself; and for Screening, what
    later stages are due for a text that has not screened in."""
    if not off:
        return {}
    held: Held = {stage: {} for stage in off}
    not_screened_in = await pipeline_extraction.not_screened_in(session, owner_id=owner_id)
    for step in switches.STAGES:
        in_line = await runs.not_started(session, owner_id=owner_id, step=step)
        for first_run in (True, False):
            postings = due[step][first_run] | in_line[first_run]
            key = (step, first_run)
            if step in off:
                held[step][key] = postings
            elif step == "evaluation" and "extraction" in off:
                held["extraction"][key] = postings
            if step != "screening" and "screening" in off:
                held["screening"][key] = postings & not_screened_in
    return held


def _total(counted: Iterable[Counted], status: str) -> int:
    return sum(each.count for each in counted if each.status == status)


async def _due(session: AsyncSession, owner_id: uuid.UUID) -> Due:
    """The postings that need each stage and have no run of it under way, First Runs' (True)
    apart."""
    unscreened: dict[bool, set[int]] = {True: set(), False: set()}
    for each in await screening.unqueued(session, owner_id=owner_id):
        unscreened[each.first_run] |= each.job_posting_ids
    return {
        "screening": unscreened,
        "extraction": await pipeline_extraction.due(
            session, owner_id=owner_id, run_type=PipelineExtraction
        ),
        "evaluation": await pipeline_extraction.due(
            session, owner_id=owner_id, run_type=Evaluation
        ),
    }


async def _choices_of_due_work(
    session: AsyncSession, lister: ModelLister, owner_id: uuid.UUID
) -> dict[StageStep, ModelChoice]:
    """What the runs of each stage's due work will call, and so which waits will hold them. None
    for a default that cannot be used, whose runs fail at once rather than wait; nor for a board
    check, which waits for a pull before it is a run."""
    settings = await screening_settings.read(session, owner_id=owner_id)
    choices: dict[StageStep, ModelChoice] = {
        "screening": ModelChoice(
            provider=provider_settings.SCREENING_PROVIDER, model=settings.model, effort=None
        )
    }
    for default in await provider_settings.defaults(session, lister, owner_id=owner_id):
        if default.choice is None or default.problem is not None:
            continue
        if default.step == "extraction" or default.step == "evaluation":
            choices[default.step] = default.choice
    return choices


async def ended_runs(
    session: AsyncSession,
    *,
    owner_id: uuid.UUID,
    step: RunStep | None,
    status: EndedStatus | None,
    automatic: bool | None,
    limit: int,
) -> EndedRunsRead:
    """The runs that ended, the last first; those skipped only when asked for."""
    thresholds = (await screening_settings.read(session, owner_id=owner_id)).posting
    return await runs.ended(
        session,
        owner_id=owner_id,
        step=step,
        statuses=("done", "failed") if status is None else (status,),
        automatic=automatic,
        limit=limit,
        thresholds=thresholds,
    )
