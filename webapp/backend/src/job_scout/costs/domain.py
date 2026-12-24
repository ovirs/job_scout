"""What the app cost in a calendar month (UTC), for the Costs page: this month or a past one.

LLM calls are summed at the cost saved with each, unknown costs counted apart (see
`llm_usage`), and a Provider's again as its Monthly Cap counts them (see `settings.caps`), as a
Search Provider's requests are (see `discovery.caps`). A First Run may go on from one month into
the next, so what it cost is also given in all, as the First Run Budget counts it. Everything is
read from one snapshot of the database, so that the figures agree though a call is recorded, or
gets its cost, meanwhile.
"""

import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from job_scout.ats_registry.registry import KNOWN_ATS, KnownAts
from job_scout.discovery import caps
from job_scout.job_postings.models import JobPosting
from job_scout.llm.interface import Provider
from job_scout.llm_usage import domain as llm_usage
from job_scout.llm_usage.domain import SPENT, Spent
from job_scout.llm_usage.models import CallStep, LlmCall
from job_scout.months import month_of, next_month, start
from job_scout.settings import caps as provider_caps
from job_scout.settings.caps import BudgetUse, CapUse
from job_scout.watchlist.models import WatchlistEntry


class NotBegun(Exception):
    """The month is still to come, so there is nothing to show of it."""


@dataclass(frozen=True)
class StepCost:
    """What a step's calls cost: those of automatic work, and of work the user started."""

    step: CallStep
    automatic: Spent
    user_started: Spent


@dataclass(frozen=True)
class FirstRunCost:
    """What the automatic work of an ATS's First Run cost, in the month and in all."""

    ats: KnownAts
    month: Spent
    in_all: Spent


@dataclass(frozen=True)
class Costs:
    """What a month cost. A Provider, a step, a day and an ATS with no calls to show are left
    out."""

    month: date
    months: list[date]  # those there are to choose from, the newest first
    total: Spent
    providers: dict[Provider, Spent]
    cap_uses: dict[Provider, CapUse]  # every Provider's, against the caps as they are set today
    steps: list[StepCost]
    evaluation_days: dict[date, Spent]
    first_runs: list[FirstRunCost]
    first_run_budget: BudgetUse  # what they used of it in all, whatever the month
    search_providers: list[caps.Usage]  # against the caps as they are set today


async def costs(session: AsyncSession, *, owner_id: uuid.UUID, month: date | None = None) -> Costs:
    """What the owner's use of the app cost in the calendar month the date falls in, this
    month without one. The session must not have read anything yet. Raises `NotBegun`."""
    this_month = month_of(datetime.now(UTC))
    month = this_month if month is None else month.replace(day=1)
    if month > this_month:
        raise NotBegun
    await session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
    total = Spent()
    providers: defaultdict[Provider, Spent] = defaultdict(Spent)
    steps: defaultdict[CallStep, dict[bool, Spent]] = defaultdict(
        lambda: {True: Spent(), False: Spent()}
    )
    evaluation_days: defaultdict[date, Spent] = defaultdict(Spent)
    for each in await llm_usage.month_spent(session, owner_id=owner_id, month=month):
        total += each.spent
        providers[each.provider] += each.spent
        steps[each.step][each.automatic] += each.spent
        if each.step == "evaluation":
            evaluation_days[each.day] += each.spent
    usage = await caps.usage(session, owner_id=owner_id, now=start(month))
    return Costs(
        month=month,
        months=await _months(session, owner_id=owner_id, until=this_month),
        total=total,
        providers=dict(sorted(providers.items())),
        cap_uses=await provider_caps.use(session, owner_id=owner_id, month=month),
        steps=[
            StepCost(step, automatic=by[True], user_started=by[False])
            for step, by in sorted(steps.items())
        ],
        evaluation_days=dict(sorted(evaluation_days.items())),
        first_runs=await _first_runs(session, owner_id=owner_id, month=month),
        first_run_budget=await provider_caps.first_run_budget_use(session, owner_id=owner_id),
        search_providers=list(usage.values()),
    )


async def _months(session: AsyncSession, *, owner_id: uuid.UUID, until: date) -> list[date]:
    """Every month from the first the owner used a Provider or a Search Provider in, the
    newest first; `until` alone before any."""
    firsts = (
        await llm_usage.first_call_at(session, owner_id=owner_id),
        await caps.first_used_at(session, owner_id=owner_id),
    )
    month = min([until, *(month_of(first) for first in firsts if first is not None)])
    months = [month]
    while months[-1] < until:
        months.append(next_month(months[-1]))
    return months[::-1]


async def _first_runs(
    session: AsyncSession, *, owner_id: uuid.UUID, month: date
) -> list[FirstRunCost]:
    """What each ATS's First Run cost, in the registry's order: of its calls, each was about
    a posting its first pulls brought in, or was the check of a board before that; neither the
    posting nor the board's Watchlist entry is ever deleted, and both name the ATS."""
    in_month = (LlmCall.called_at >= start(month)) & (LlmCall.called_at < start(next_month(month)))
    ats_of_call = func.coalesce(JobPosting.ats, WatchlistEntry.ats)
    rows = await session.execute(
        select(ats_of_call, in_month, *SPENT)
        .select_from(LlmCall)
        .outerjoin(JobPosting, JobPosting.id == LlmCall.job_posting_id)
        .outerjoin(WatchlistEntry, WatchlistEntry.id == LlmCall.watchlist_entry_id)
        .where(LlmCall.owner_id == owner_id, LlmCall.first_run)
        .group_by(ats_of_call, in_month)
    )
    found: defaultdict[str | None, dict[bool, Spent]] = defaultdict(
        lambda: {True: Spent(), False: Spent()}
    )
    for ats, within, calls, cost, unknown in rows:
        found[ats][within] = Spent(calls, cost, unknown)
    return [
        FirstRunCost(ats, month=by[True], in_all=by[True] + by[False])
        for ats in KNOWN_ATS
        if (by := found.get(ats.name)) is not None
    ]
