from datetime import date
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query

from job_scout.costs import domain as costs
from job_scout.costs.schemas import CostsRead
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
    in the month and in all. Every call a Provider answered counts, at the cost saved with it;
    a cost still unknown is counted apart. Then the requests each Search Provider used that
    month, with its Monthly Cap as it is set today. 422 for a month that has not begun."""
    try:
        return CostsRead.of(await costs.costs(session, owner_id=owner, month=month))
    except costs.NotBegun:
        raise HTTPException(status_code=422, detail="That month has not begun") from None
