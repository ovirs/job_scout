"""Every LLM run of the owner, whatever its step, as rows of one shape: how many stand where, which
are running, which are next in line, and which ended.

A run's own table says what became of it. The queue is read only for the order of those in line,
when each may start, and which try it is at.

A run belongs to a First Run when it is automatic and its posting, or its board, does. So whatever
the user starts is ongoing work.
"""

import uuid
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal, get_args

from sqlalchemy import (
    CTE,
    BigInteger,
    ColumnElement,
    DateTime,
    Integer,
    Row,
    Select,
    SQLColumnExpression,
    String,
    Subquery,
    and_,
    case,
    cast,
    false,
    func,
    literal,
    null,
    or_,
    select,
    union_all,
)
from sqlalchemy.ext.asyncio import AsyncSession

from job_scout.activity.procrastinate_tables import DOING, JOBS, TODO
from job_scout.activity.schemas import (
    EndedRunRead,
    EndedRunsRead,
    LineRead,
    OutcomeRead,
    QueuedRunRead,
    RunningRunRead,
    RunStep,
    StageStep,
)
from job_scout.applications.models import Application
from job_scout.board_checks.models import BoardCheckRun
from job_scout.clippings.models import Clipping
from job_scout.cover_letters.models import CoverLetterGeneration
from job_scout.evaluations.models import Evaluation
from job_scout.job_postings.models import JobPosting
from job_scout.llm.interface import Provider
from job_scout.llm_runs import domain as llm_runs
from job_scout.llm_runs.models import LlmRun, RunStatus
from job_scout.llm_runs.schemas import LlmRunFailureRead
from job_scout.llm_usage.models import CallStep, LlmCall
from job_scout.pipeline_extraction.models import PipelineExtraction
from job_scout.screening.models import ScreeningRun
from job_scout.screening.questions import ScreeningScores
from job_scout.screening_rules.models import LocationSearchWordsRun
from job_scout.settings.screening import PostingThresholds
from job_scout.watchlist.gate import BoardDecision
from job_scout.watchlist.models import WatchlistEntry

STAGES: tuple[StageStep, ...] = get_args(StageStep.__value__)

# How many runs in line are listed, of all work and of each stage
IN_LINE_SHOWN = 10

type EndedStatus = Literal["done", "failed", "skipped"]

NO_ID = cast(null(), Integer)


def _runs(owner_id: uuid.UUID) -> Subquery:
    """The owner's runs of every table."""

    def of(
        step: RunStep,
        run: type[LlmRun],
        *,
        call_step: CallStep | None = None,  # the step its calls are recorded under, if another
        in_first_run: SQLColumnExpression[bool] | None = None,
        status: SQLColumnExpression[str] | None = None,
        posting_id: SQLColumnExpression[Any] = NO_ID,
        entry_id: SQLColumnExpression[Any] = NO_ID,
        label: SQLColumnExpression[Any] | None = None,
    ) -> Select[*tuple[Any, ...]]:
        return select(
            literal(step, String).label("step"),
            literal(call_step or step, String).label("call_step"),
            literal(run.task_name, String).label("task_name"),
            run.id.label("id"),
            (run.status if status is None else status).label("status"),
            run.automatic.label("automatic"),
            and_(run.automatic, false() if in_first_run is None else in_first_run).label(
                "first_run"
            ),
            run.queued_at.label("queued_at"),
            run.started_at.label("started_at"),
            run.finished_at.label("finished_at"),
            run.requested_provider.label("provider"),
            run.requested_model.label("model"),
            run.requested_effort.label("effort"),
            run.failure_kind.label("failure_kind"),
            run.failure_reason.label("failure_reason"),
            posting_id.label("posting_id"),
            entry_id.label("entry_id"),
            (cast(null(), String) if label is None else label).label("label"),
        ).where(run.owner_id == owner_id)

    def of_posting(
        step: RunStep, run: type[ScreeningRun] | type[PipelineExtraction] | type[Evaluation]
    ) -> Select[*tuple[Any, ...]]:
        return of(
            step, run, in_first_run=JobPosting.in_first_run, posting_id=run.job_posting_id
        ).join(JobPosting, JobPosting.id == run.job_posting_id)

    # Once its run ended, a Clipping goes on to be confirmed, or abandoned, read or failed: what
    # became of the run stays as it was
    clipping_status = case(
        (Clipping.status.not_in(("confirmed", "abandoned")), Clipping.status),
        (Clipping.failure_kind.is_not(None), "failed"),
        else_="done",
    )
    return union_all(
        of(
            "board_check",
            BoardCheckRun,
            in_first_run=BoardCheckRun.in_first_run,
            entry_id=BoardCheckRun.watchlist_entry_id,
        ),
        of_posting("screening", ScreeningRun),
        of_posting("extraction", PipelineExtraction),
        of_posting("evaluation", Evaluation),
        of(
            "clipping",
            Clipping,
            call_step="extraction",
            status=clipping_status,
            posting_id=Clipping.job_posting_id,
        ),
        of("cover_letter", CoverLetterGeneration, posting_id=Application.job_posting_id).join(
            Application, Application.id == CoverLetterGeneration.application_id
        ),
        of("location_search_words", LocationSearchWordsRun, label=LocationSearchWordsRun.location),
    ).subquery("runs")


@dataclass(frozen=True)
class Counted:
    """How many of a stage's runs, of First Runs or not, have a status, by what they call."""

    step: StageStep
    first_run: bool
    status: RunStatus
    provider: Provider | None
    model: str | None
    count: int


async def counted(
    session: AsyncSession, *, owner_id: uuid.UUID, ended_since: datetime
) -> list[Counted]:
    """The stages' runs under way now, and those that ended since then."""
    runs = _runs(owner_id)
    by = (runs.c.step, runs.c.first_run, runs.c.status, runs.c.provider, runs.c.model)
    found = await session.execute(
        select(*by, func.count())
        .where(
            runs.c.step.in_(STAGES),
            or_(
                runs.c.status.in_(llm_runs.UNDER_WAY),
                runs.c.status.in_(llm_runs.ENDED) & (runs.c.finished_at > ended_since),
            ),
        )
        .group_by(*by)
    )
    return [Counted(*row) for row in found]


async def not_started(
    session: AsyncSession, *, owner_id: uuid.UUID, step: StageStep
) -> dict[bool, set[int]]:
    """The postings with an automatic run of the stage that has not started, in the queue or held
    by a wait: by whether the run is a First Run's."""
    runs = _runs(owner_id)
    found = await session.execute(
        select(runs.c.first_run, runs.c.posting_id).where(
            runs.c.step == step,
            runs.c.automatic,
            runs.c.status.in_(("queued", "waiting")),
            runs.c.posting_id.is_not(None),
        )
    )
    postings: dict[bool, set[int]] = {True: set(), False: set()}
    for first_run, posting_id in found:
        postings[first_run].add(posting_id)
    return postings


def _tasks(status: ColumnElement[Any]) -> CTE:
    """The tasks of runs on the queue with this status."""
    earlier_attempts = cast(JOBS.c.args["earlier_attempts"].astext, Integer)
    return (
        select(
            JOBS.c.id.label("job_id"),
            JOBS.c.priority,
            JOBS.c.scheduled_at,
            JOBS.c.task_name,
            cast(JOBS.c.args["run_id"].astext, BigInteger).label("run_id"),
            cast(JOBS.c.args["queued_at"].astext, DateTime(timezone=True)).label("queued_at"),
            # The try it makes, or is in line to make: after its own earlier ones, and those of
            # the tasks the run was put off from
            (JOBS.c.attempts + func.coalesce(earlier_attempts, 0) + 1).label("attempt"),
        )
        .where(JOBS.c.status == status)
        .cte("tasks")
        .prefix_with("MATERIALIZED")
    )


def _task_of(tasks: CTE, runs: CTE) -> ColumnElement[bool]:
    """The run's task: the one queued with it as it was queued last."""
    return and_(
        tasks.c.task_name == runs.c.task_name,
        tasks.c.run_id == runs.c.id,
        tasks.c.queued_at == runs.c.queued_at,
    )


def _with_status(owner_id: uuid.UUID, status: RunStatus) -> CTE:
    """The owner's runs with this status. Found once, as the tasks are: Postgres takes far fewer
    to match than do in a First Run, and would search every table again for each task."""
    runs = _runs(owner_id)
    return (
        select(runs)
        .where(runs.c.status == status)
        .cte("runs_with_status")
        .prefix_with("MATERIALIZED")
    )


async def running(session: AsyncSession, *, owner_id: uuid.UUID) -> list[RunningRunRead]:
    """The runs calling the model now, the first started first; those a worker died at too, until
    they are given up on."""
    runs, tasks = _with_status(owner_id, "running"), _tasks(DOING)
    picked = (
        select(runs, tasks.c.attempt).outerjoin(tasks, _task_of(tasks, runs)).subquery("picked")
    )
    rows = await session.execute(
        _named(picked).order_by(picked.c.started_at, picked.c.step, picked.c.id)
    )
    return [
        RunningRunRead(
            **_what(row), attempt=row.attempt, started_at=row.started_at or row.queued_at
        )
        for row in rows
    ]


async def lines(session: AsyncSession, *, owner_id: uuid.UUID, now: datetime) -> list[LineRead]:
    """What is in line: of all work, then of each stage, so that a stage has its own first ones
    however far back they are. In the queue's own order: the highest priority first, then the
    first queued. A task to start later waits for its time aside, whatever its priority."""
    # A run that ended while it waited, replaced by the user's say, leaves its task behind
    runs, tasks = _with_status(owner_id, "queued"), _tasks(TODO)
    later = func.coalesce(tasks.c.scheduled_at > now, False)
    starts_at = case((later, tasks.c.scheduled_at))
    order = (starts_at, tasks.c.priority.desc(), tasks.c.job_id)
    ranked = (
        select(
            runs,
            tasks.c.attempt,
            starts_at.label("starts_at"),
            later.label("later"),
            func.row_number().over(partition_by=later, order_by=order).label("place"),
            func.count().over(partition_by=later).label("total"),
            func.row_number()
            .over(partition_by=(later, runs.c.step), order_by=order)
            .label("place_in_step"),
            func.count().over(partition_by=(later, runs.c.step)).label("total_in_step"),
        )
        .join(tasks, _task_of(tasks, runs))
        .subquery("ranked")
    )
    picked = (
        select(ranked)
        .where(or_(ranked.c.place <= IN_LINE_SHOWN, ranked.c.place_in_step <= IN_LINE_SHOWN))
        .subquery("picked")
    )
    rows = (await session.execute(_named(picked).order_by(picked.c.place))).all()
    by_stage: dict[str, list[Row[Any]]] = defaultdict(list)
    for row in rows:
        by_stage[row.step].append(row)
    return [
        _line(None, rows),
        *(_line(stage, by_stage[stage]) for stage in STAGES),
    ]


def _line(stage: StageStep | None, rows: Iterable[Row[Any]]) -> LineRead:
    """The line of these rows, in their order: a stage's, or everyone's."""
    listed: dict[bool, list[QueuedRunRead]] = {False: [], True: []}
    totals = {False: 0, True: 0}
    for row in rows:
        totals[row.later] = row.total if stage is None else row.total_in_step
        if len(listed[row.later]) < IN_LINE_SHOWN:
            listed[row.later].append(
                QueuedRunRead(**_what(row), attempt=row.attempt, starts_at=row.starts_at)
            )
    return LineRead(
        step=stage,
        next=listed[False],
        next_total=totals[False],
        later=listed[True],
        later_total=totals[True],
    )


async def ended(
    session: AsyncSession,
    *,
    owner_id: uuid.UUID,
    step: RunStep | None,
    statuses: tuple[EndedStatus, ...],
    automatic: bool | None,
    limit: int,
    thresholds: PostingThresholds,
) -> EndedRunsRead:
    """The runs that ended with one of the statuses, the last first, up to the limit; of one step,
    and automatic or user-started, if given."""
    runs = _runs(owner_id)
    matching = select(runs).where(runs.c.status.in_(statuses), runs.c.finished_at.is_not(None))
    if step is not None:
        matching = matching.where(runs.c.step == step)
    if automatic is not None:
        matching = matching.where(runs.c.automatic.is_(automatic))

    def last_first(rows: Subquery) -> tuple[ColumnElement[Any], ...]:
        return rows.c.finished_at.desc(), rows.c.step, rows.c.id.desc()

    picked = matching.order_by(*last_first(runs)).limit(limit + 1).subquery("picked")
    query = (
        _named(picked)
        .add_columns(
            _cost(owner_id, picked).label("cost"),
            ScreeningRun.screened_in,
            ScreeningRun.screening_scores,
            Evaluation.recommendation,
            Evaluation.result["score"].as_integer().label("score"),
            BoardCheckRun.pull_id,
            WatchlistEntry.board_decision,
        )
        .outerjoin(ScreeningRun, and_(picked.c.step == "screening", ScreeningRun.id == picked.c.id))
        .outerjoin(Evaluation, and_(picked.c.step == "evaluation", Evaluation.id == picked.c.id))
        .outerjoin(
            BoardCheckRun, and_(picked.c.step == "board_check", BoardCheckRun.id == picked.c.id)
        )
        .order_by(*last_first(picked))
    )
    rows = (await session.execute(query)).all()
    return EndedRunsRead(
        items=[_ended(row, thresholds) for row in rows[:limit]], more=len(rows) > limit
    )


def _named(picked: Subquery) -> Select[*tuple[Any, ...]]:
    """The runs, each with what it is about: its posting, or the company whose board it checks."""
    return (
        select(
            picked,
            func.coalesce(JobPosting.title, WatchlistEntry.company_name, picked.c.label).label(
                "title"
            ),
            JobPosting.company.label("company"),
        )
        .select_from(picked)
        .outerjoin(JobPosting, JobPosting.id == picked.c.posting_id)
        .outerjoin(WatchlistEntry, WatchlistEntry.id == picked.c.entry_id)
    )


def _cost(owner_id: uuid.UUID, picked: Subquery) -> ColumnElement[Any]:
    """What the run's calls cost. A call does not say which run made it, so they are those of its
    step about its posting, or its board, sent between when it was queued and when it ended; of a
    Clipping or a location, whose calls are about no posting, by step and time alone."""
    called_about = case((picked.c.step != "clipping", picked.c.posting_id))
    return (
        select(func.sum(LlmCall.cost))
        .where(
            LlmCall.owner_id == owner_id,
            LlmCall.step == picked.c.call_step,
            LlmCall.job_posting_id.is_not_distinct_from(called_about),
            LlmCall.watchlist_entry_id.is_not_distinct_from(picked.c.entry_id),
            LlmCall.called_at >= picked.c.queued_at,
            LlmCall.called_at <= picked.c.finished_at,
        )
        .scalar_subquery()
    )


def _what(row: Row[Any]) -> dict[str, Any]:
    """The fields of a `RunRead`."""
    return {
        "step": row.step,
        "id": row.id,
        "automatic": row.automatic,
        "title": row.title,
        "company": row.company,
        "job_posting_id": row.posting_id,
        "watchlist_entry_id": row.entry_id,
        "model": row.model,
        "effort": row.effort,
    }


def _ended(row: Row[Any], thresholds: PostingThresholds) -> EndedRunRead:
    took: timedelta | None = None if row.started_at is None else row.finished_at - row.started_at
    return EndedRunRead(
        **_what(row),
        status=row.status,
        finished_at=row.finished_at,
        seconds=None if took is None else took.total_seconds(),
        cost=None if row.cost is None else float(row.cost),
        outcome=_outcome(row, thresholds) if row.status == "done" else None,
        failure=LlmRunFailureRead(kind=row.failure_kind, reason=row.failure_reason)
        if row.status == "failed"
        else None,
    )


def _outcome(row: Row[Any], thresholds: PostingThresholds) -> OutcomeRead:
    """What the done run came to."""
    step: RunStep = row.step
    match step:
        case "screening":
            return _screened(row, thresholds)
        case "evaluation":
            return OutcomeRead(
                text=f"Score {row.score}, {row.recommendation}", good=row.recommendation == "apply"
            )
        case "board_check":
            return _checked(row)
        case "extraction" | "clipping":
            return OutcomeRead(text="Facts read", good=False)
        case "cover_letter":
            return OutcomeRead(text="Draft written", good=False)
        case "location_search_words":
            return OutcomeRead(text="Search words written", good=False)


def _screened(row: Row[Any], thresholds: PostingThresholds) -> OutcomeRead:
    if row.screened_in is None:
        return OutcomeRead(text="Not used: the posting or the rules changed meanwhile", good=False)
    if row.screened_in:
        return OutcomeRead(text="Screened in", good=True)
    # By the thresholds now, since those it was judged by are not kept. With none failed, it was
    # either by others, or for want of a description to check a Focus against
    failed = ScreeningScores.model_validate(row.screening_scores).failed(thresholds)
    return OutcomeRead(
        text=f"Screened out: {', '.join(failed) or 'no score fails the thresholds of today'}",
        good=False,
    )


def _checked(row: Row[Any]) -> OutcomeRead:
    """What was decided on the board, if by this check: the user may have settled it meanwhile."""
    made = None if row.board_decision is None else BoardDecision.model_validate(row.board_decision)
    if made is None or made.pull_id != row.pull_id:
        return OutcomeRead(text="Not used", good=False)
    if made.outcome == "accepted":
        return OutcomeRead(text="Accepted", good=False)
    return OutcomeRead(text=f"Rejected: {made.reason()}", good=False)
