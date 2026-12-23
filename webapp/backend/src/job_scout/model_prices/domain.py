"""Model prices: what each model charges, for the cost saved with every LLM call, and so
whether automatic work may call it at all.

A price table ships with the app (see `shipped`); the owner can put their own price in place
of a shipped one, or add one for a model that has none. A model is priced by its own entry,
the owner's before the shipped one, or else by that of the model a dated snapshot is of:
`gpt-5.1-2025-11-13` costs what `gpt-5.1` does unless it is listed apart.

Every price is kept with when it held, the owner's as the shipped ones, so what a call cost
depends only on when it was made, whenever its cost is worked out. A call made before its
model had any price costs what it first did.

A price can be changed, or the owner's dropped for the shipped one, but a model never goes
back to having none: so automatic work let through on a priced model is never priced too
late, and a wait for a price ends for good.

Whoever changes the owner's prices locks them against whoever reads them to record a call or
to hold a run, so that neither acts on a price from before the change was seen everywhere:
see `read` and `lock_for_change`. That lock comes before any on a wait, a run or a call.
"""

import re
import uuid
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, datetime

from sqlalchemy import ColumnElement, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from job_scout.llm.interface import Provider
from job_scout.model_prices.models import ModelPrice
from job_scout.model_prices.shipped import SHIPPED, DatedPrice, Price, Schedule

# How each Provider ends the name of a model pinned to one release: by its date, or, on
# Google, also a version
_PINNED: dict[Provider, re.Pattern[str]] = {
    "anthropic": re.compile(r"-\d{8}$"),
    "openai": re.compile(r"-\d{4}-\d{2}-\d{2}$"),
    "google": re.compile(r"-(\d{3}|\d{2}-\d{2}|\d{2}-\d{4}|\d{4}-\d{2}-\d{2})$"),
}


class NoShippedPrice(Exception):
    """The model has no other price than the owner's, so theirs cannot be dropped."""


@dataclass(frozen=True)
class Prices:
    """The owner's prices and the shipped ones, as one table."""

    own: Mapping[tuple[Provider, str], Schedule]

    def at(self, provider: Provider, model: str, when: datetime) -> Price | None:
        """The model's price at that time, or its first when it had none yet; None for a model
        with no price."""
        schedules = self._schedules(provider, model)
        for schedule in schedules:
            held = _held_at(schedule, when)
            if held is not None:
                return held.price
        firsts = [schedule[0] for schedule in schedules]
        return min(firsts, key=lambda first: first.starts_at or when).price if firsts else None

    def priced(self, provider: Provider, model: str) -> bool:
        return bool(self._schedules(provider, model))

    def has_own(self, provider: Provider, model: str, when: datetime) -> bool:
        """Whether the owner's own price for the model held at that time."""
        return _held_at(self.own.get((provider, model), ()), when) is not None

    def next(self, provider: Provider, model: str, now: datetime) -> DatedPrice | None:
        """The model's next price, if a change is known: its Provider announced one."""
        for schedule in self._schedules(provider, model):
            if _held_at(schedule, now) is not None:
                later = (each for each in schedule if each.starts_at and each.starts_at > now)
                return next(later, None)
        return None

    def without_own(self, provider: Provider, model: str) -> "Prices":
        """The prices, had the owner none of their own for the model."""
        return Prices({key: own for key, own in self.own.items() if key != (provider, model)})

    def _schedules(self, provider: Provider, model: str) -> list[Schedule]:
        """The prices that may be the model's, those that come first given first."""
        names = dict.fromkeys((model, _PINNED[provider].sub("", model)))
        return [
            schedule
            for name in names
            for table in (self.own, SHIPPED)
            if (schedule := table.get((provider, name)))
        ]


def _held_at(schedule: Schedule, when: datetime) -> DatedPrice | None:
    """The price of the schedule that held then, if one did."""
    started = [each for each in schedule if each.starts_at is None or each.starts_at <= when]
    if not started or (started[-1].ends_at is not None and started[-1].ends_at <= when):
        return None
    return started[-1]


async def read(session: AsyncSession, *, owner_id: uuid.UUID, lock: bool = False) -> Prices:
    """The owner's prices as they are now. With `lock`, they do not change until the
    transaction ends, though others may read them."""
    if lock:
        await session.execute(select(func.pg_advisory_xact_lock_shared(_lock_key(owner_id))))
    rows = await session.scalars(
        select(ModelPrice)
        .where(ModelPrice.owner_id == owner_id)
        .order_by(ModelPrice.starts_at, ModelPrice.id)
        .execution_options(populate_existing=True)
    )
    own: defaultdict[tuple[Provider, str], Schedule] = defaultdict(tuple)
    for row in rows:
        price = Price(row.input, row.cache_read, row.cache_write, row.output)
        own[row.provider, row.model] += (DatedPrice(price, row.starts_at, row.ends_at),)
    return Prices(own)


async def lock_for_change(session: AsyncSession, *, owner_id: uuid.UUID) -> None:
    """Wait for whoever reads the owner's prices with a lock, and keep others from doing so
    until the transaction ends."""
    await session.execute(select(func.pg_advisory_xact_lock(_lock_key(owner_id))))


def _lock_key(owner_id: uuid.UUID) -> ColumnElement[int]:
    return func.hashtextextended(f"model-prices:{owner_id}", 0)


async def save(
    session: AsyncSession, *, owner_id: uuid.UUID, provider: Provider, model: str, price: Price
) -> None:
    """Make this the owner's price for the model from now on; uncommitted, the prices locked
    for change by the caller."""
    now = datetime.now(UTC)
    await _end(session, owner_id, provider, model, now)
    session.add(
        ModelPrice(
            owner_id=owner_id, provider=provider, model=model, starts_at=now, **asdict(price)
        )
    )
    await session.flush()


async def drop_own(
    session: AsyncSession, *, owner_id: uuid.UUID, provider: Provider, model: str
) -> None:
    """End the owner's own price for the model, which then has the shipped one; without one
    of their own nothing changes. Uncommitted, the prices locked for change by the caller.
    Raises `NoShippedPrice` when the model would be left with none."""
    now = datetime.now(UTC)
    prices = (await read(session, owner_id=owner_id)).without_own(provider, model)
    if not prices.priced(provider, model):
        raise NoShippedPrice
    await _end(session, owner_id, provider, model, now)


async def _end(
    session: AsyncSession, owner_id: uuid.UUID, provider: Provider, model: str, now: datetime
) -> None:
    await session.execute(
        update(ModelPrice)
        .where(
            ModelPrice.owner_id == owner_id,
            ModelPrice.provider == provider,
            ModelPrice.model == model,
            ModelPrice.ends_at.is_(None),
        )
        .values(ends_at=now)
    )
