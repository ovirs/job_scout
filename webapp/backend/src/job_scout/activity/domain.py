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

# How much work is due at each stage, First Runs' (True) apart
type Due = dict[StageStep, dict[bool, int]]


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
        switched_off=_switched_off(counted, due, off),
        stages=await _stages(
            session,
            lister,
            owner_id=owner_id,
            in_place=[wait for wait, _ in held],
            off=off,
            counted=counted,
            due=due,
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
    counted: Sequence[Counted],
    due: Due,
) -> list[StageRead]:
    """Each stage's work, and which of these waits and of the stages switched off hold it."""
    choices = await _choices_of_due_work(session, lister, owner_id)

    def switched_off(step: StageStep, first_run: bool) -> list[SwitchedStage]:
        holds: set[SwitchedStage] = {stage for stage in off if stage == step}
        if step == "evaluation":
            holds |= off & pipeline_extraction.HELD_BY[Evaluation]
        # What is screened in already goes on, so Screening holds only what may still come
        if step in ("extraction", "evaluation") and "screening" in off:
            if _not_started(counted, due, "screening", first_run) > 0:
                holds.add("screening")
        return [stage for stage in switches.STAGES if stage in holds]

    def counts(step: StageStep, first_run: bool) -> StageCountsRead:
        mine = [each for each in counted if (each.step, each.first_run) == (step, first_run)]
        due_now = due[step].get(first_run, 0)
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


def _switched_off(
    counted: Sequence[Counted], due: Due, off: frozenset[SwitchedStage]
) -> list[SwitchedOffRead]:
    """The stages switched off, each with how much work it holds. Evaluation's counts as held by
    its own switch, or, while that is on, by extraction's."""

    def held(stage: SwitchedStage) -> int:
        stages = [stage]
        if stage == "extraction" and "evaluation" not in off:
            stages.append("evaluation")
        return sum(
            _not_started(counted, due, each, first_run)
            for each in stages
            for first_run in (True, False)
        )

    return [
        SwitchedOffRead(stage=stage, postings=held(stage))
        for stage in switches.STAGES
        if stage in off
    ]


def _not_started(counted: Iterable[Counted], due: Due, stage: StageStep, first_run: bool) -> int:
    """How much automatic work of the stage is still to start, queued or not."""
    return due[stage].get(first_run, 0) + sum(
        each.count
        for each in counted
        if (each.step, each.first_run) == (stage, first_run)
        and each.automatic
        and each.status in ("queued", "waiting")
    )


def _total(counted: Iterable[Counted], status: str) -> int:
    return sum(each.count for each in counted if each.status == status)


async def _due(session: AsyncSession, owner_id: uuid.UUID) -> Due:
    """How much work needs each stage and has no run under way, First Runs' (True) apart."""
    return {
        "board_check": await board_checks.due(session, owner_id=owner_id),
        "screening": {
            each.first_run: len(each.job_posting_ids)
            for each in await screening.unqueued(session, owner_id=owner_id)
        },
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
