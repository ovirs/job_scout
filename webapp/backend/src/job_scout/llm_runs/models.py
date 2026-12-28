"""The columns every LLM run's table shares: its owner, status, timestamps, model and
failure."""

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import ClassVar, Literal

from sqlalchemy import CheckConstraint, String, false, func
from sqlalchemy.orm import Mapped, mapped_column

from job_scout.llm.interface import FailureKind, ModelChoice, Provider

# Queued until the worker picks it up, and again while it waits for its next attempt; running
# while it calls the LLM; then done or failed. An automatic run no longer wanted by the time
# its turn comes is skipped instead: nothing went wrong. An automatic run whose Provider will
# not take its call for now (see `waits`) is waiting, off the queue, until it may again.
RunStatus = Literal["queued", "running", "waiting", "done", "failed", "skipped"]

# Why a run failed: its LLM call failed; the feature refused it, for an input the user has
# to write first or a target that no longer takes its result; or it was stuck and replaced
RunFailureKind = FailureKind | Literal["missing_input", "locked", "stuck"]


@dataclass(frozen=True)
class CheckedBoard:
    """The board a run checks: its Watchlist entry, and whether Discovery found that in a First
    Run, to which the check then belongs."""

    watchlist_entry_id: int
    in_first_run: bool


class LlmRun:
    """One run of an LLM task, mixed into the feature's own table.

    A feature names its task, and narrows `status` to its own statuses, which include every
    `RunStatus`; it redeclares no other column.
    """

    task_name: ClassVar[str]  # the run's task on the queue

    id: Mapped[int] = mapped_column(primary_key=True)
    # Whose run it is, and so whose Provider keys it calls the LLM with
    owner_id: Mapped[uuid.UUID] = mapped_column(index=True)
    status: Mapped[str] = mapped_column(String)
    # Whether the app started it by itself, rather than the user (see Automatic work in the
    # glossary); the queue starts it after every user-started run
    automatic: Mapped[bool] = mapped_column(default=False, server_default=false())
    # The wait that holds it while it waits, or that it is the one call tried for; null
    # otherwise. Not a foreign key, so that a test's own run table needs no `waits` table.
    # Kept by a run that ended before the call tried was made, until another is tried
    wait_id: Mapped[int | None] = mapped_column(index=True)
    queued_at: Mapped[datetime] = mapped_column(server_default=func.now())
    started_at: Mapped[datetime | None]  # when its latest attempt started; null while queued
    finished_at: Mapped[datetime | None]

    # The model choice it was queued with; null when it had none to take (no default was
    # chosen, or it ran before choices were stored and never called the LLM)
    requested_provider: Mapped[Provider | None] = mapped_column(String)
    requested_model: Mapped[str | None]
    requested_effort: Mapped[str | None]  # null also for the Provider's default

    # The last LLM call it made: the Provider that answered, and the model it reported;
    # null when it made none
    provider: Mapped[Provider | None] = mapped_column(String)
    model: Mapped[str | None]
    prompt_version: Mapped[str | None]

    # Once failed
    failure_kind: Mapped[RunFailureKind | None] = mapped_column(String)
    failure_reason: Mapped[str | None]

    @property
    def board(self) -> CheckedBoard | None:
        """The board it checks, for a run about a board rather than a posting. A pull waits for
        its answer, so it starts before every other automatic run."""
        return None

    @property
    def clipping_id(self) -> int | None:
        """The Clipping it reads, for a run about one rather than a posting: its calls are
        recorded with it, so that the Manual Entry it becomes can count them."""
        return None

    def let_go(self) -> None:
        """Called as the run ends, however it does: a run that keeps something only until then
        drops it."""

    @property
    def requested(self) -> ModelChoice | None:
        """The model choice it was queued with, if it had one."""
        if self.requested_provider is None or self.requested_model is None:
            return None
        return ModelChoice(
            provider=self.requested_provider,
            model=self.requested_model,
            effort=self.requested_effort,
        )

    @requested.setter
    def requested(self, choice: ModelChoice | None) -> None:
        self.requested_provider = None if choice is None else choice.provider
        self.requested_model = None if choice is None else choice.model
        self.requested_effort = None if choice is None else choice.effort


def failure_complete() -> CheckConstraint:
    """The constraint every run table carries: a failure has both a kind and a reason."""
    return CheckConstraint(
        "(failure_kind IS NULL) = (failure_reason IS NULL)", name="failure_complete"
    )
