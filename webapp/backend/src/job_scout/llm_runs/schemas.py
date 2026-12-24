from datetime import UTC, date, datetime

from pydantic import BaseModel

from job_scout.llm.interface import ModelChoice, Provider
from job_scout.llm_runs.models import LlmRun, RunFailureKind
from job_scout.months import month_of, next_month
from job_scout.settings.schemas import ModelChoiceBody
from job_scout.waits.models import Wait, WaitReason


class LlmRunFailureRead(BaseModel):
    """Why an LLM run failed."""

    kind: RunFailureKind
    reason: str

    @classmethod
    def of(cls, run: LlmRun) -> "LlmRunFailureRead | None":
        if run.failure_kind is None or run.failure_reason is None:
            return None
        return cls(kind=run.failure_kind, reason=run.failure_reason)


class LlmRunStart(BaseModel):
    """The model choice of a run the user starts. Left out, the run takes the step's default
    (a Clipping retry, the one it was read with); refused when the model cannot be used."""

    model_choice: ModelChoiceBody | None = None

    def choice(self) -> ModelChoice | None:
        return None if self.model_choice is None else self.model_choice.choice()


def model_choice_read(run: LlmRun) -> ModelChoiceBody | None:
    """The model choice a run was queued with, if it had one."""
    requested = run.requested
    return None if requested is None else ModelChoiceBody.of(requested)


class WaitRead(BaseModel):
    """One reason automatic work waits, and how many postings it holds.

    `provider` is null for the First Run Budget, which covers every Provider; `model` is the
    model with no price, null for the other reasons; `detail` is what the Provider said, for an
    account refusal; `next_try_at` is when one call is tried again, for an account refusal
    only; `resumes_on` is the first of the next month (UTC), when work a Monthly Cap holds
    resumes unless the cap is raised before, null for the other reasons: work the First Run Budget
    holds resumes only once that is raised."""

    id: int
    reason: WaitReason
    provider: Provider | None
    model: str | None
    detail: str | None
    since: datetime
    next_try_at: datetime | None
    resumes_on: date | None
    waiting_postings: int

    @classmethod
    def of(cls, wait: Wait, waiting_postings: int) -> "WaitRead":
        return cls(
            id=wait.id,
            reason=wait.reason,
            provider=wait.provider,
            model=wait.model,
            detail=wait.detail,
            since=wait.since,
            next_try_at=wait.next_try_at,
            resumes_on=next_month(month_of(datetime.now(UTC)))
            if wait.reason == "monthly_cap"
            else None,
            waiting_postings=waiting_postings,
        )
