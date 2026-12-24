"""The limits in dollars on what LLM calls cost: each Provider's Monthly Cap, and the First Run
Budget.

Every call counts toward one of the two, at the cost saved with it; one whose cost is unknown
counts once its model has a price:

- a First Run's, on any Provider, toward the First Run Budget: one amount for all First Runs,
  whenever they run, which no new month renews;
- any other, whoever started its work, toward its Provider's Monthly Cap, in its calendar month
  (UTC).

What was used is always read from the calls themselves, against the limit as it is set now, so a
new month, a changed limit and a cost filled in later all count at once.

At its limit, automatic work waits (see `llm_runs`, which asks before each call, and looks every
minute for limits no longer reached). Each call is recorded as soon as it is answered, for the
next to count it. Calls under way finish, those let through before the call that reached the
limit was recorded, so it may be passed slightly. Work the user starts is never held back, and
belongs to no First Run.
"""

import uuid
from dataclasses import dataclass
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
from job_scout.settings.models import (
    DEFAULT_FIRST_RUN_BUDGET,
    DEFAULT_MONTHLY_CAP,
    FirstRunBudget,
    ProviderCap,
)


@dataclass(frozen=True)
class CapUse:
    """What a Provider used of its Monthly Cap in a month."""

    month: date  # its first day
    monthly_cap: Decimal | None  # in dollars, as it is set now; None when off
    spent: Spent  # by the calls that count toward it

    @property
    def reached(self) -> bool:
        """Whether automatic work that counts toward the cap waits."""
        return _reached(self.spent, self.monthly_cap)

    @property
    def resumes_on(self) -> date | None:
        """When the next month, and its cap, begin; None while the cap is not reached."""
        return next_month(self.month) if self.reached else None


@dataclass(frozen=True)
class BudgetUse:
    """What First Runs used of the First Run Budget, in all."""

    budget: Decimal | None  # in dollars, as it is set now; None when off
    spent: Spent

    @property
    def reached(self) -> bool:
        """Whether First Runs' work waits."""
        return _reached(self.spent, self.budget)


def _reached(spent: Spent, limit: Decimal | None) -> bool:
    return limit is not None and (spent.cost or 0) >= limit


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


async def first_run_budget_use(session: AsyncSession, *, owner_id: uuid.UUID) -> BudgetUse:
    """What First Runs used of the First Run Budget: as the owner set it, else the default."""
    rows = await session.scalars(
        select(FirstRunBudget.budget).where(FirstRunBudget.owner_id == owner_id)
    )
    chosen = rows.all()
    return BudgetUse(
        budget=chosen[0] if chosen else DEFAULT_FIRST_RUN_BUDGET,
        spent=await llm_usage.first_runs_spent(session, owner_id=owner_id),
    )


async def reached(
    session: AsyncSession, *, owner_id: uuid.UUID, provider: Provider, first_run: bool
) -> bool:
    """Whether the limit an automatic call of the Provider counts toward is reached now, by the
    calls recorded: the First Run Budget for a First Run's, else the Provider's Monthly Cap."""
    if first_run:
        return (await first_run_budget_use(session, owner_id=owner_id)).reached
    return (await use(session, owner_id=owner_id))[provider].reached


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


async def save_first_run_budget(
    session: AsyncSession,
    task_queue: procrastinate.App,
    *,
    owner_id: uuid.UUID,
    budget: Decimal | None,
) -> None:
    """Set the First Run Budget in dollars, None to turn it off, committed. Work an earlier
    budget held resumes at once if this one is not reached."""
    await session.execute(
        insert(FirstRunBudget)
        .values(owner_id=owner_id, budget=budget)
        .on_conflict_do_update(index_elements=[FirstRunBudget.owner_id], set_={"budget": budget})
    )
    await session.commit()
    await queue.look_soon(task_queue, queue.CAPPED_WORK_TASK)
