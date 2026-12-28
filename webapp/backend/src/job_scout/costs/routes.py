from datetime import date
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query

from job_scout.costs import domain as costs
from job_scout.costs.discovery_results import discovery_results
from job_scout.costs.posting_costs import posting_costs
from job_scout.costs.schemas import CostsRead, DiscoveryResultsRead, PostingCostsRead
from job_scout.job_postings.routes import job_posting_or_404
from job_scout.routing import Owner, Session

router = APIRouter(prefix="/api")


@router.get("/costs")
async def get_costs(
    session: Session,
    owner: Owner,
    month: Annotated[
        date | None, Query(description="Any day of the month to show; this month without one")
    ] = None,
) -> CostsRead:
    """What a calendar month (UTC) cost in dollars: per LLM Provider; per step, automatic work
    apart from what the user started; per day for Evaluations; and per ATS for its First Run,
    in the month and in all, with what First Runs spent in all of the First Run Budget. Every
    call a Provider answered counts, at the cost saved with it; a cost still unknown is counted
    apart. Then the requests each Search Provider used that month, with its Monthly Cap as it is
    set today. 422 for a month that has not begun."""
    try:
        return CostsRead.of(await costs.costs(session, owner_id=owner, month=month))
    except costs.NotBegun:
        raise HTTPException(status_code=422, detail="That month has not begun") from None


@router.get("/costs/discovery")
async def get_discovery_results(session: Session, owner: Owner) -> DiscoveryResultsRead:
    """What Discovery found for its requests, in the last 30 days and all time, whatever the
    month: per ATS, per Search Provider, and for Fresh Runs against Full Sweeps. For each, the
    requests its Search Runs made, the companies they added to the Watchlist, and how many of
    those have at least one posting screened in. A company is credited to the Search Run that
    found it first; one Discovery rejected does not count."""
    return DiscoveryResultsRead.of(await discovery_results(session, owner_id=owner))


@router.get("/job-postings/{job_posting_id}/costs")
async def get_posting_costs(
    job_posting_id: int, session: Session, owner: Owner
) -> PostingCostsRead:
    """What the app spent on a posting in dollars, in all and per step, with each LLM call a
    Provider answered, the newest first: those that read the Clipping a Manual Entry was confirmed
    from too. A cost still unknown is counted apart. A step with no calls is left out."""
    posting = await job_posting_or_404(session, owner, job_posting_id)
    return PostingCostsRead.of(
        await posting_costs(session, owner_id=owner, job_posting_id=posting.id)
    )
