"""The model prices Settings shows, and the owner's changes to them (see `model_prices`).

Every model there may be a call to pay for is listed, priced or not: those the app ships a
price for, those the owner's Providers list for their keys, and those a call or automatic
work is still missing a price for. Saving a model's first price works out what its calls
cost so far, and automatic work waiting for it resumes at once.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

import procrastinate
from sqlalchemy.ext.asyncio import AsyncSession

from job_scout import queue
from job_scout.llm.interface import PROVIDERS, ModelLister, Provider
from job_scout.llm_usage import domain as llm_usage
from job_scout.model_prices import domain as model_prices
from job_scout.model_prices.domain import Prices
from job_scout.model_prices.shipped import SHIPPED, DatedPrice, Price
from job_scout.settings import domain as settings
from job_scout.waits import domain as waits


class NoSuchModel(Exception):
    """The model is not one listed, so there is nothing to price."""


@dataclass(frozen=True)
class ListedPrice:
    """A model and what it charges now."""

    provider: Provider
    model: str
    price: Price | None  # None for a model with no price
    own: bool  # whether the price is the owner's own for the model
    # The price it would have without the owner's own; None when it has none of theirs, or no
    # other, so that theirs can only be changed
    reset_to: Price | None
    next: DatedPrice | None  # the change of price its Provider has announced, if any


async def listed(
    session: AsyncSession, lister: ModelLister, *, owner_id: uuid.UUID
) -> list[ListedPrice]:
    """Every model with its price now, by Provider, those with no price first. Never fetches
    a Provider's listing."""
    prices = await model_prices.read(session, owner_id=owner_id)
    names = await _models(session, lister, prices, owner_id=owner_id)
    now = datetime.now(UTC)
    found = [_listed(prices, provider, model, now) for provider, model in names]
    return sorted(
        found,
        key=lambda each: (PROVIDERS.index(each.provider), each.price is not None, each.model),
    )


async def _models(
    session: AsyncSession, lister: ModelLister, prices: Prices, *, owner_id: uuid.UUID
) -> set[tuple[Provider, str]]:
    offered = await settings.cached_models(session, lister, owner_id=owner_id)
    waiting = await waits.for_a_price(session, owner_id)
    return {
        *SHIPPED,
        *prices.own,
        *((model.provider, model.id) for each in offered.providers for model in each.models),
        *await llm_usage.models_with_unknown_costs(session, owner_id=owner_id),
        *((wait.provider, wait.model) for wait in waiting if wait.provider and wait.model),
    }


def _listed(prices: Prices, provider: Provider, model: str, now: datetime) -> ListedPrice:
    own = (provider, model) in prices.own
    schedule = prices.schedule(provider, model) or ()
    return ListedPrice(
        provider=provider,
        model=model,
        price=prices.at(provider, model, now),
        own=own,
        reset_to=prices.without_own(provider, model).at(provider, model, now) if own else None,
        next=next((each for each in schedule if each.starts_at and each.starts_at > now), None),
    )


async def save(
    session: AsyncSession,
    lister: ModelLister,
    task_queue: procrastinate.App,
    *,
    owner_id: uuid.UUID,
    provider: Provider,
    model: str,
    price: Price,
) -> None:
    """Make this the owner's price for the model, committed, for its calls from now on. The
    costs of its earlier calls are worked out now if it had no price, and never touched
    otherwise. Raises `NoSuchModel` for a model not listed, whose price could not be taken
    back were its name mistyped."""
    await model_prices.lock_for_change(session, owner_id=owner_id)
    prices = await model_prices.read(session, owner_id=owner_id)
    if (provider, model) not in await _models(session, lister, prices, owner_id=owner_id):
        raise NoSuchModel
    await model_prices.save(session, owner_id=owner_id, provider=provider, model=model, price=price)
    await llm_usage.fill_unknown_costs(session, owner_id=owner_id)
    await session.commit()
    await queue.look_soon(task_queue, queue.PRICED_WORK_TASK)


async def reset(
    session: AsyncSession, *, owner_id: uuid.UUID, provider: Provider, model: str
) -> None:
    """Drop the owner's own price for the model, committed, so that it has the shipped one
    again; saved costs stay. Raises `model_prices.NoShippedPrice`."""
    await model_prices.lock_for_change(session, owner_id=owner_id)
    await model_prices.drop_own(session, owner_id=owner_id, provider=provider, model=model)
    await session.commit()
