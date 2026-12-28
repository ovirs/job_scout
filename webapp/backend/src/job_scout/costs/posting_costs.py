"""What the app spent on one Job Posting, for its page: every recorded call about it, by step.

A Manual Entry's include the calls that read the Clipping it was confirmed from, which were
made before there was a posting. The calls are listed one by one, as a call does not say which
run made it. They are read at once and summed from that, so that the total, the subtotals and
the calls always agree.
"""

import uuid
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from job_scout.clippings.models import Clipping
from job_scout.llm_usage.domain import Spent
from job_scout.llm_usage.models import CallStep, LlmCall

# The steps a posting goes through, in that order: no other step's call is about one
STEPS: tuple[CallStep, ...] = ("screening", "extraction", "evaluation", "cover_letter")


@dataclass(frozen=True)
class StepCalls:
    """The calls of one step, the newest first, and what they cost together."""

    step: CallStep
    subtotal: Spent
    calls: list[LlmCall]


@dataclass(frozen=True)
class PostingCosts:
    """What the calls about a posting cost, in all and by step. A step with none is left out."""

    total: Spent
    steps: list[StepCalls]


async def posting_costs(
    session: AsyncSession, *, owner_id: uuid.UUID, job_posting_id: int
) -> PostingCosts:
    """What the owner's calls about the posting cost."""
    # One at most, and a scalar, so that each side of the OR is looked up by its index
    its_clipping = (
        select(Clipping.id)
        .where(Clipping.owner_id == owner_id, Clipping.job_posting_id == job_posting_id)
        .scalar_subquery()
    )
    calls = list(
        await session.scalars(
            select(LlmCall)
            .where(
                LlmCall.owner_id == owner_id,
                LlmCall.step.in_(STEPS),
                or_(LlmCall.job_posting_id == job_posting_id, LlmCall.clipping_id == its_clipping),
            )
            .order_by(LlmCall.called_at.desc(), LlmCall.id.desc())
        )
    )
    steps = []
    for step in STEPS:
        of_step = [call for call in calls if call.step == step]
        if of_step:
            steps.append(StepCalls(step, _spent(of_step), of_step))
    return PostingCosts(total=_spent(calls), steps=steps)


def _spent(calls: list[LlmCall]) -> Spent:
    known = [call.cost for call in calls if call.cost is not None]
    return Spent(
        calls=len(calls),
        cost=sum(known, Decimal(0)) if known or not calls else None,
        unknown_cost_calls=len(calls) - len(known),
    )
