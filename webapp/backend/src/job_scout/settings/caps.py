"""Monthly Caps on the LLM Providers: the most dollars the owner lets each Provider cost in a
calendar month (UTC), and what counts toward it.

Every call counts at the cost saved with it, whoever started its work, except a First Run's
(see `llm_usage.month_toward_caps`); one whose cost is unknown counts once its model has a
price. What a Provider used is always read from the calls themselves, against the cap as it is
set now, so a new month, a changed cap and a cost filled in later all count at once.

At the cap, automatic work on the Provider waits (see `llm_runs`, which asks before each call,
and looks every minute for caps no longer reached). Calls under way finish, so the month may
pass the cap slightly. Work the user starts is never held back.
"""

import uuid
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from decimal import Decimal

import procrastinate
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from job_scout import queue
from job_scout.llm.interface import PROVIDERS, Provider
from job_scout.llm_usage import domain as llm_usage
from job_scout.llm_usage.domain import Spent
from job_scout.months import month_of, next_month
from job_scout.settings.models import DEFAULT_MONTHLY_CAP, ProviderCap

NOTHING = Spent()


@dataclass(frozen=True)
class CapUse:
    """What a Provider used of its Monthly Cap in a month."""

    month: date  # its first day
    monthly_cap: Decimal | None  # in dollars, as it is set now; None when off
    spent: Spent  # by the calls that count toward it

    @property
    def reached(self) -> bool:
        """Whether automatic work that counts toward the cap waits."""
        return self.monthly_cap is not None and (self.spent.cost or 0) >= self.monthly_cap

    @property
    def resumes_on(self) -> date | None:
        """When the next month, and its cap, begin; None while the cap is not reached."""
        return next_month(self.month) if self.reached else None


async def monthly_caps(
    session: AsyncSession, *, owner_id: uuid.UUID
) -> dict[Provider, Decimal | None]:
    """Every Provider's Monthly Cap in dollars: as the owner set it, else the default; None
    when turned off."""
    rows = await session.execute(
        select(ProviderCap.provider, ProviderCap.monthly_cap).where(
            ProviderCap.owner_id == owner_id
        )
    )
    chosen = {provider: cap for provider, cap in rows}
    return {provider: chosen.get(provider, DEFAULT_MONTHLY_CAP) for provider in PROVIDERS}


async def use(
    session: AsyncSession, *, owner_id: uuid.UUID, month: date | None = None
) -> dict[Provider, CapUse]:
    """What every Provider used of its Monthly Cap in the calendar month, this one without one;
    the cap is always the one set now."""
    month = month_of(datetime.now(UTC)) if month is None else month
    caps = await monthly_caps(session, owner_id=owner_id)
    spent = await llm_usage.month_toward_caps(session, owner_id=owner_id, month=month)
    return {
        provider: CapUse(month=month, monthly_cap=cap, spent=spent.get(provider, Spent()))
        for provider, cap in caps.items()
    }


async def reached(
    session: AsyncSession,
    *,
    owner_id: uuid.UUID,
    provider: Provider,
    unrecorded: Spent = NOTHING,
) -> bool:
    """Whether the Provider's Monthly Cap is reached now, with what calls answered but not
    recorded yet cost, if any."""
    found = (await use(session, owner_id=owner_id))[provider]
    return replace(found, spent=found.spent + unrecorded).reached


async def save(
    session: AsyncSession,
    task_queue: procrastinate.App,
    *,
    owner_id: uuid.UUID,
    provider: Provider,
    monthly_cap: Decimal | None,
) -> None:
    """Set the Provider's Monthly Cap in dollars, None to turn it off, committed. Work an
    earlier cap held resumes at once if this one is not reached."""
    await session.execute(
        insert(ProviderCap)
        .values(owner_id=owner_id, provider=provider, monthly_cap=monthly_cap)
        .on_conflict_do_update(
            index_elements=[ProviderCap.owner_id, ProviderCap.provider],
            set_={"monthly_cap": monthly_cap},
        )
    )
    await session.commit()
    await queue.look_soon(task_queue, queue.CAPPED_WORK_TASK)
