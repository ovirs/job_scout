"""What every LLM and Decisions call used and cost, recorded call by call, and the month's.

`llm_runs` records the call of each attempt of an LLM run; a Decisions call is recorded the
same way by whatever makes it. Each is saved with its cost at its model's price when it was
made (see `model_prices`), which no later change of the price touches. The cost of a call of a
model with no price is unknown, until the model first gets one: it is then worked out from the
tokens recorded, once. A Decisions call made on Google's free tier costs nothing, whatever its
model's price, and stays at $0 if the owner moves to the paid tier.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import Date, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from job_scout.llm.interface import ModelChoice, Provider, Usage
from job_scout.llm_usage.models import CallOutcome, CallStep, LlmCall
from job_scout.model_prices import domain as model_prices
from job_scout.months import month_of, next_month, start


@dataclass(frozen=True)
class CallContext:
    """What a call was made for: whose, which step, about which Job Posting, whether the app
    started the work by itself, and whether it belongs to a First Run. A board check is about a
    Watchlist entry instead of a posting, and the reading of a Clipping about that."""

    owner_id: uuid.UUID
    step: CallStep
    job_posting_id: int | None
    automatic: bool
    first_run: bool
    watchlist_entry_id: int | None = None
    clipping_id: int | None = None


# What a group of calls cost, as the columns of a `Spent`
SPENT = (
    func.count(LlmCall.id),
    func.sum(LlmCall.cost),
    func.count(LlmCall.id).filter(LlmCall.cost.is_(None)),
)


async def record(
    session: AsyncSession,
    context: CallContext,
    *,
    choice: ModelChoice,
    model: str,
    called_at: datetime,
    outcome: CallOutcome,
    usage: Usage,
    free_tier: bool,
) -> None:
    """Record one answered call of the model choice, with the model the Provider reported,
    the tokens it used and what they cost at the chosen model's price when it was sent, or $0
    for one made on a free tier, whatever the price. The prices are read here, locked, rather
    than before the call: so a first price saved while the call was under way, which could not
    fill in its cost, still counts. The caller commits."""
    if free_tier:
        cost: Decimal | None = Decimal(0)
    else:
        prices = await model_prices.read(session, owner_id=context.owner_id, lock=True)
        price = prices.at(choice.provider, choice.model, called_at)
        cost = None if price is None else price.cost(usage)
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
            watchlist_entry_id=context.watchlist_entry_id,
            clipping_id=context.clipping_id,
            automatic=context.automatic,
            first_run=context.first_run,
            input_tokens=usage.input_tokens,
            cache_read_tokens=usage.cache_read_tokens,
            cache_write_tokens=usage.cache_write_tokens,
            output_tokens=usage.output_tokens,
            cost=cost,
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
    since = start(month_of(now or datetime.now(UTC)))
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


@dataclass(frozen=True)
class Spent:
    """What a number of calls cost, in dollars: `cost` is that of the calls whose cost is
    known, None when none is, though there were calls. No calls cost 0."""

    calls: int = 0
    cost: Decimal | None = Decimal(0)
    unknown_cost_calls: int = 0

    def __add__(self, other: "Spent") -> "Spent":
        known = [each.cost for each in (self, other) if each.calls and each.cost is not None]
        calls = self.calls + other.calls
        return Spent(
            calls=calls,
            cost=sum(known, Decimal(0)) if known or not calls else None,
            unknown_cost_calls=self.unknown_cost_calls + other.unknown_cost_calls,
        )


@dataclass(frozen=True)
class SpentOn:
    """What the calls of one step to one Provider on one UTC day cost, the work the app
    started by itself apart from the user's."""

    provider: Provider
    step: CallStep
    automatic: bool
    day: date
    spent: Spent


async def month_spent(session: AsyncSession, *, owner_id: uuid.UUID, month: date) -> list[SpentOn]:
    """What the owner's calls of the calendar month in UTC cost, by Provider, step, who started
    the work and day, in that order: read at once, so that any sums of them agree."""
    day = cast(func.timezone("UTC", LlmCall.called_at), Date)
    key = (LlmCall.provider, LlmCall.step, LlmCall.automatic, day)
    rows = await session.execute(
        select(*key, *SPENT)
        .where(
            LlmCall.owner_id == owner_id,
            LlmCall.called_at >= start(month),
            LlmCall.called_at < start(next_month(month)),
        )
        .group_by(*key)
        .order_by(*key)
    )
    return [
        SpentOn(provider, step, automatic, on, Spent(calls, cost, unknown))
        for provider, step, automatic, on, calls, cost, unknown in rows
    ]


async def month_toward_caps(
    session: AsyncSession, *, owner_id: uuid.UUID, month: date
) -> dict[Provider, Spent]:
    """What the owner's calls of the calendar month in UTC that count toward the Monthly Caps
    cost, by Provider: all but a First Run's. A Provider with none is left out."""
    rows = await session.execute(
        select(LlmCall.provider, *SPENT)
        .where(
            LlmCall.owner_id == owner_id,
            LlmCall.called_at >= start(month),
            LlmCall.called_at < start(next_month(month)),
            ~LlmCall.first_run,
        )
        .group_by(LlmCall.provider)
    )
    return {provider: Spent(calls, cost, unknown) for provider, calls, cost, unknown in rows}


async def first_runs_spent(session: AsyncSession, *, owner_id: uuid.UUID) -> Spent:
    """What the calls of the owner's First Runs cost in all, on every Provider."""
    rows = await session.execute(
        select(*SPENT).where(LlmCall.owner_id == owner_id, LlmCall.first_run)
    )
    calls, cost, unknown = rows.one()
    return Spent(calls, cost, unknown) if calls else Spent()


async def first_call_at(session: AsyncSession, *, owner_id: uuid.UUID) -> datetime | None:
    return await session.scalar(
        select(func.min(LlmCall.called_at)).where(LlmCall.owner_id == owner_id)
    )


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
    now = datetime.now(UTC)
    for provider, model in await models_with_unknown_costs(session, owner_id=owner_id):
        if prices.at(provider, model, now) is None:
            continue
        calls = await session.scalars(
            select(LlmCall)
            .where(
                LlmCall.owner_id == owner_id,
                LlmCall.provider == provider,
                LlmCall.requested_model == model,
                LlmCall.cost.is_(None),
            )
            .order_by(LlmCall.id)
            .with_for_update()
        )
        for call in calls:
            price = prices.at(provider, model, call.called_at)
            call.cost = None if price is None else price.cost(_used(call))


def _used(call: LlmCall) -> Usage:
    return Usage(
        input_tokens=call.input_tokens,
        cache_read_tokens=call.cache_read_tokens,
        cache_write_tokens=call.cache_write_tokens,
        output_tokens=call.output_tokens,
    )
