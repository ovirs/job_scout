"""What every LLM and Decisions call used, recorded call by call, and the month's tokens.

`llm_runs` records the call of each attempt of an LLM run; a Decisions call is recorded the
same way by whatever makes it. Costs come later, from these tokens.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from job_scout.llm.interface import ModelChoice, Usage
from job_scout.llm_usage.models import CallOutcome, CallStep, LlmCall


@dataclass(frozen=True)
class CallContext:
    """What a call was made for: whose, which step, about which Job Posting, whether the app
    started the work by itself, and whether it belongs to a First Run."""

    owner_id: uuid.UUID
    step: CallStep
    job_posting_id: int | None
    automatic: bool
    first_run: bool


def record(
    session: AsyncSession,
    context: CallContext,
    *,
    choice: ModelChoice,
    model: str,
    called_at: datetime,
    outcome: CallOutcome,
    usage: Usage,
) -> None:
    """Record one answered call of the model choice, with the model the Provider reported
    and the tokens it used. The caller commits."""
    session.add(
        LlmCall(
            owner_id=context.owner_id,
            provider=choice.provider,
            model=model,
            effort=choice.effort,
            step=context.step,
            called_at=called_at,
            outcome=outcome,
            job_posting_id=context.job_posting_id,
            automatic=context.automatic,
            first_run=context.first_run,
            input_tokens=usage.input_tokens,
            cache_read_tokens=usage.cache_read_tokens,
            cache_write_tokens=usage.cache_write_tokens,
            output_tokens=usage.output_tokens,
        )
    )


@dataclass(frozen=True)
class TokensUsed:
    """The tokens one Provider's model used for one step, and in how many calls. Cache
    writes are None when the Provider reported none for any of them."""

    provider: str
    model: str
    step: str
    calls: int
    input_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int | None
    output_tokens: int


async def month_tokens(
    session: AsyncSession, *, owner_id: uuid.UUID, now: datetime | None = None
) -> list[TokensUsed]:
    """The tokens the owner's calls used this calendar month in UTC, per Provider, model and
    step, in that order."""
    since = month_start(now or datetime.now(UTC))
    key = (LlmCall.provider, LlmCall.model, LlmCall.step)
    rows = await session.execute(
        select(
            *key,
            func.count(),
            func.sum(LlmCall.input_tokens),
            func.sum(LlmCall.cache_read_tokens),
            func.sum(LlmCall.cache_write_tokens),
            func.sum(LlmCall.output_tokens),
        )
        .where(LlmCall.owner_id == owner_id, LlmCall.called_at >= since)
        .group_by(*key)
        .order_by(*key)
    )
    return [TokensUsed(*row) for row in rows]


def month_start(now: datetime) -> datetime:
    """The start of the calendar month in UTC that `now` falls in."""
    return now.astimezone(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
