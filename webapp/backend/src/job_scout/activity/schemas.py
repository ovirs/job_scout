"""What the Activity page reads."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel

from job_scout.llm_runs.schemas import LlmRunFailureRead, WaitRead
from job_scout.settings.switches import SwitchedStage

# The steps a posting or its board passes through by itself, each with a card of its own
type StageStep = Literal["board_check", "screening", "extraction", "evaluation"]
# Every step the worker runs: those, and what only the user starts
type RunStep = StageStep | Literal["clipping", "cover_letter", "location_search_words"]

type Look = Literal["queue_screening", "queue_pipeline_work"]

# How it all stands, the worst news first: the first that holds
type ActivityState = Literal[
    "worker_not_running",
    "not_looking_for_work",
    "working_some_held",
    "working",
    "idle_some_held",
    "idle",
]


class WorkerRead(BaseModel):
    """The latest worker: every one stopped cleanly is gone, so with none there is no heartbeat."""

    last_heartbeat: datetime | None
    running: bool  # sent a heartbeat lately
    busy: int  # the slots taken, by a run or by any other task
    slots: int


class LookRead(BaseModel):
    """When a look for due work, which runs every minute, last ran to its end."""

    look: Look
    last_ran_at: datetime | None
    late: bool


class StageCountsRead(BaseModel):
    """A stage's work: what is to do now, and what ended in the last 24 hours. A posting tried
    twice counts twice among the latter."""

    due: int  # needs the step, with no run under way
    queued: int
    running: int
    waiting: int
    done: int
    failed: int
    skipped: int
    held_by: list[int]  # the ids of the waits that hold what is to do
    # The stages switched off in Settings that hold it, in the order a posting passes them: itself
    # and, for Evaluation, extraction, whatever is to do; and Screening while it holds work that is
    # to do here or may come on here once it is done
    switched_off: list[SwitchedStage]


class StageRead(BaseModel):
    """A stage's work, that of First Runs apart from the ongoing rest, which includes whatever
    the user starts."""

    step: StageStep
    first_runs: StageCountsRead
    ongoing: StageCountsRead


class RunRead(BaseModel):
    """One run: what it is about and the model choice it was queued with."""

    step: RunStep
    id: int
    automatic: bool  # started by the app rather than the user
    # The posting's title, the company whose board is checked, or the location; null for a
    # Clipping that is no posting yet
    title: str | None
    company: str | None  # the posting's
    job_posting_id: int | None
    watchlist_entry_id: int | None
    model: str | None
    effort: str | None


class QueuedRunRead(RunRead):
    attempt: int  # the try it is in line for, from 1
    starts_at: datetime | None  # when it may start, if not at once


class RunningRunRead(RunRead):
    attempt: int | None  # null when the queue lost its task
    started_at: datetime


class OutcomeRead(BaseModel):
    """What a done run came to, in a few words, and whether that is good news."""

    text: str
    good: bool


class EndedRunRead(RunRead):
    status: Literal["done", "failed", "skipped"]
    finished_at: datetime
    seconds: float | None  # its last try took; null when it never started
    # What its calls cost in dollars, matched to it by posting, step and time; null when it made
    # none, or none with a known cost
    cost: float | None
    outcome: OutcomeRead | None  # once done
    failure: LlmRunFailureRead | None  # once failed


class LineRead(BaseModel):
    """What waits its turn on the queue: of one stage, or of all work."""

    step: StageStep | None  # null for all work
    next: list[QueuedRunRead]  # the first of those that may start now, in the queue's own order
    next_total: int
    later: list[QueuedRunRead]  # those between two tries or put off, the first to start first
    later_total: int


class DiscoveryRunRead(BaseModel):
    """The last Discovery run: the Search Runs handed out together."""

    ended_at: datetime
    search_runs: int
    failed: int
    companies_added: int
    error: str | None  # the last failure's


class FailingCompanyRead(BaseModel):
    company: str
    error: str
    consecutive_failures: int


class BoardPullsRead(BaseModel):
    """The board pulls of the last day (UTC) with one, from each company's latest pull."""

    ended_at: datetime
    ok: int
    failed: int
    rate_limited: int
    unchecked: int  # read, but the board's check could not be made
    not_pulled: int  # watched, and not pulled that day
    broken: int  # no longer pulled, having failed too often
    failing: list[FailingCompanyRead]  # the first few of those that failed


class EtlRead(BaseModel):
    """What the ETL last reported. Whether it is up cannot be seen from the app (ADR 0001), only
    that it has been silent for too long."""

    checked_in_at: datetime | None
    overdue: bool
    discovery: DiscoveryRunRead | None
    pulls: BoardPullsRead | None


class SwitchedOffRead(BaseModel):
    """A stage switched off in Settings."""

    stage: SwitchedStage
    # How many postings' automatic work it holds, not started: its own; for extraction that of
    # Evaluation too, unless that is switched off itself; and for Screening that of later stages on
    # a text that has not screened in
    postings: int


class ActivityRead(BaseModel):
    as_of: datetime
    state: ActivityState
    worker: WorkerRead
    looks: list[LookRead]
    waits: list[WaitRead]  # the oldest first
    switched_off: list[SwitchedOffRead]  # in the order a posting passes them
    stages: list[StageRead]
    running: list[RunningRunRead]  # the first started first
    lines: list[LineRead]  # of all work, then of each stage
    max_attempts: int  # the tries a run gets
    etl: EtlRead


class EndedRunsRead(BaseModel):
    items: list[EndedRunRead]  # the last ended first
    more: bool  # whether there are others after these
