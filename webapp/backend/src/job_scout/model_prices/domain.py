"""Model prices: what each model charges, for the cost saved with every LLM call, and so
whether automatic work may call it at all.

A price table ships with the app (see `shipped`); the owner can put their own price in place
of a shipped one, or add one for a model that has none. A model is priced by its own entry,
the owner's before the shipped one, or else by that of the model a dated snapshot is of:
`gpt-5.1-2025-11-13` costs what `gpt-5.1` does unless it is listed apart.

A price can be changed, or the owner's dropped for the shipped one, but a model never goes
back to having none: so automatic work let through on a priced model is never priced too
late, and a wait for a price ends for good.

Whoever changes the owner's prices locks them against whoever reads them to record a call or
to hold a run, so that neither acts on a price from before the change was seen everywhere:
see `read` and `lock_for_change`. That lock comes before any on a wait, a run or a call.
"""

import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import ColumnElement, delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from job_scout.llm.interface import Provider
from job_scout.model_prices.models import ModelPrice
from job_scout.model_prices.shipped import SHIPPED, DatedPrice, Price, Schedule

# How each Provider ends the name of a model pinned to one release: by its date, or, on
# Google, a version
_PINNED: dict[Provider, re.Pattern[str]] = {
    "anthropic": re.compile(r"-\d{8}$"),
    "openai": re.compile(r"-\d{4}-\d{2}-\d{2}$"),
    "google": re.compile(r"-\d{3}$"),
}


class NoShippedPrice(Exception):
    """The model has no other price than the owner's, so theirs cannot be dropped."""


@dataclass(frozen=True)
class Prices:
    """The owner's prices and the shipped ones, as one table."""

    own: Mapping[tuple[Provider, str], Price]

    def schedule(self, provider: Provider, model: str) -> Schedule | None:
        """The model's prices, by when each starts; None for a model with no price."""
        for name in (model, _PINNED[provider].sub("", model)):
            own = self.own.get((provider, name))
            if own is not None:
                return (DatedPrice(own),)
            shipped = SHIPPED.get((provider, name))
            if shipped is not None:
                return shipped
        return None

    def at(self, provider: Provider, model: str, when: datetime) -> Price | None:
        """The model's price at that time; None for a model with no price."""
        schedule = self.schedule(provider, model)
        if schedule is None:
            return None
        started = [each for each in schedule if each.starts_at is None or each.starts_at <= when]
        return started[-1].price

    def priced(self, provider: Provider, model: str) -> bool:
        return self.schedule(provider, model) is not None

    def without_own(self, provider: Provider, model: str) -> "Prices":
        """The prices, were the owner's own for the model dropped."""
        return Prices({key: own for key, own in self.own.items() if key != (provider, model)})


async def read(session: AsyncSession, *, owner_id: uuid.UUID, lock: bool = False) -> Prices:
    """The owner's prices as they are now. With `lock`, they do not change until the
    transaction ends, though others may read them."""
    if lock:
        await session.execute(select(func.pg_advisory_xact_lock_shared(_lock_key(owner_id))))
    rows = await session.scalars(select(ModelPrice).where(ModelPrice.owner_id == owner_id))
    return Prices(
        {
            (row.provider, row.model): Price(
                input=row.input,
                cache_read=row.cache_read,
                cache_write=row.cache_write,
                output=row.output,
            )
            for row in rows
        }
    )


async def lock_for_change(session: AsyncSession, *, owner_id: uuid.UUID) -> None:
    """Wait for whoever reads the owner's prices with a lock, and keep others from doing so
    until the transaction ends."""
    await session.execute(select(func.pg_advisory_xact_lock(_lock_key(owner_id))))


def _lock_key(owner_id: uuid.UUID) -> ColumnElement[int]:
    return func.hashtextextended(f"model-prices:{owner_id}", 0)


async def save(
    session: AsyncSession, *, owner_id: uuid.UUID, provider: Provider, model: str, price: Price
) -> None:
    """Make this the owner's price for the model; uncommitted, the prices locked for change
    by the caller."""
    values = {
        "input": price.input,
        "cache_read": price.cache_read,
        "cache_write": price.cache_write,
        "output": price.output,
        "saved_at": datetime.now(UTC),
    }
    await session.execute(
        insert(ModelPrice)
        .values(owner_id=owner_id, provider=provider, model=model, **values)
        .on_conflict_do_update(
            index_elements=[ModelPrice.owner_id, ModelPrice.provider, ModelPrice.model],
            set_=values,
        )
    )


async def drop_own(
    session: AsyncSession, *, owner_id: uuid.UUID, provider: Provider, model: str
) -> None:
    """Drop the owner's own price for the model, which then has the shipped one; without one
    of their own nothing changes. Uncommitted, the prices locked for change by the caller.
    Raises `NoShippedPrice` when the model would be left with none."""
    prices = await read(session, owner_id=owner_id)
    if not prices.without_own(provider, model).priced(provider, model):
        raise NoShippedPrice
    await session.execute(
        delete(ModelPrice).where(
            ModelPrice.owner_id == owner_id,
            ModelPrice.provider == provider,
            ModelPrice.model == model,
        )
    )
