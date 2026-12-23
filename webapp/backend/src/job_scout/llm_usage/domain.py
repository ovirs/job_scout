"""What every LLM and Decisions call used and cost, recorded call by call, and the month's.

`llm_runs` records the call of each attempt of an LLM run; a Decisions call is recorded the
same way by whatever makes it. Each is saved with its cost at its model's price when it was
made (see `model_prices`), which no later change of the price touches. The cost of a call of a
model with no price is unknown, until the model first gets one: it is then worked out from the
tokens recorded, once.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import ColumnElement, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from job_scout.llm.interface import ModelChoice, Provider, Usage
from job_scout.llm_usage.models import CallOutcome, CallStep, LlmCall
from job_scout.model_prices import domain as model_prices
from job_scout.model_prices.domain import Prices
from job_scout.model_prices.shipped import PER_TOKEN, Price


@dataclass(frozen=True)
class CallContext:
    """What a call was made for: whose, which step, about which Job Posting, whether the app
    started the work by itself, and whether it belongs to a First Run."""

    owner_id: uuid.UUID
    step: CallStep
    job_posting_id: int | None
    automatic: bool
    first_run: bool


async def record(
    session: AsyncSession,
    context: CallContext,
    *,
    choice: ModelChoice,
    model: str,
    called_at: datetime,
    outcome: CallOutcome,
    usage: Usage,
    price: Price | None,
) -> None:
    """Record one answered call of the model choice, with the model the Provider reported,
    the tokens it used and what they cost at `price`, the chosen model's as the call was made.
    Without one, a price saved since, while the call was under way, counts: saving it filled
    in the unknown costs recorded by then. The caller commits."""
    if price is None:
        prices = await model_prices.read(session, owner_id=context.owner_id, lock=True)
        price = prices.at(choice.provider, choice.model, called_at)
    session.add(
        LlmCall(
            owner_id=context.owner_id,
            provider=choice.provider,
            model=model,
            requested_model=choice.model,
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
            cost=None if price is None else price.cost(usage),
        )
    )


@dataclass(frozen=True)
class TokensUsed:
    """The tokens one Provider's model used for one step, in how many calls, and what they
    cost. Cache writes are None when the Provider reported none for any of them. The cost is
    that of the calls whose cost is known, None when none is."""

    provider: str
    model: str
    step: str
    calls: int
    input_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int | None
    output_tokens: int
    cost: Decimal | None
    unknown_cost_calls: int


async def month_tokens(
    session: AsyncSession, *, owner_id: uuid.UUID, now: datetime | None = None
) -> list[TokensUsed]:
    """The tokens the owner's calls used this calendar month in UTC, and their cost, per
    Provider, model and step, in that order."""
    since = month_start(now or datetime.now(UTC))
    key = (LlmCall.provider, LlmCall.model, LlmCall.step)
    rows = await session.execute(
        select(
            *key,
            func.count().label("calls"),
            func.sum(LlmCall.input_tokens).label("input_tokens"),
            func.sum(LlmCall.cache_read_tokens).label("cache_read_tokens"),
            func.sum(LlmCall.cache_write_tokens).label("cache_write_tokens"),
            func.sum(LlmCall.output_tokens).label("output_tokens"),
            func.sum(LlmCall.cost).label("cost"),
            func.count().filter(LlmCall.cost.is_(None)).label("unknown_cost_calls"),
        )
        .where(LlmCall.owner_id == owner_id, LlmCall.called_at >= since)
        .group_by(*key)
        .order_by(*key)
    )
    return [TokensUsed(**row._mapping) for row in rows]


async def models_with_unknown_costs(
    session: AsyncSession, *, owner_id: uuid.UUID
) -> list[tuple[Provider, str]]:
    """The models chosen for the owner's calls whose cost is unknown."""
    rows = await session.execute(
        select(LlmCall.provider, LlmCall.requested_model)
        .where(LlmCall.owner_id == owner_id, LlmCall.cost.is_(None))
        .distinct()
        .order_by(LlmCall.provider, LlmCall.requested_model)
    )
    return [(provider, model) for provider, model in rows]


async def owners_with_unknown_costs(session: AsyncSession) -> list[uuid.UUID]:
    owners = select(LlmCall.owner_id).where(LlmCall.cost.is_(None)).distinct()
    return list(await session.scalars(owners))


async def fill_unknown_costs(session: AsyncSession, *, owner_id: uuid.UUID) -> None:
    """Work out the cost of each of the owner's calls whose cost is unknown and whose model
    has a price now, at its price when the call was made. Uncommitted."""
    prices = await model_prices.read(session, owner_id=owner_id, lock=True)
    for provider, model in await models_with_unknown_costs(session, owner_id=owner_id):
        await _fill(session, owner_id, provider, model, prices)


async def _fill(
    session: AsyncSession, owner_id: uuid.UUID, provider: Provider, model: str, prices: Prices
) -> None:
    # The latest price first: each fills the calls made since it started that none has yet
    for dated in reversed(prices.schedule(provider, model) or ()):
        unknown = [
            LlmCall.owner_id == owner_id,
            LlmCall.provider == provider,
            LlmCall.requested_model == model,
            LlmCall.cost.is_(None),
        ]
        if dated.starts_at is not None:
            unknown.append(LlmCall.called_at >= dated.starts_at)
        await session.execute(
            update(LlmCall)
            .where(*unknown)
            .values(cost=_cost(dated.price))
            .execution_options(synchronize_session=False)
        )


def _cost(price: Price) -> ColumnElement[Decimal]:
    """`Price.cost` of a call's recorded tokens, in the database."""
    dollars: ColumnElement[Any] = PER_TOKEN * (
        LlmCall.input_tokens * price.input
        + LlmCall.cache_read_tokens * price.cache_read
        + func.coalesce(LlmCall.cache_write_tokens, 0) * price.cache_write
        + LlmCall.output_tokens * price.output
    )
    return dollars


def month_start(now: datetime) -> datetime:
    """The start of the calendar month in UTC that `now` falls in."""
    return now.astimezone(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
