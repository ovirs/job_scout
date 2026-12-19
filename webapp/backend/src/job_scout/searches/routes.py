from fastapi import APIRouter

from job_scout.routing import Owner, Session
from job_scout.searches import domain as searches
from job_scout.searches.schemas import SearchGroupRead

router = APIRouter(prefix="/api")


@router.get("/searches")
async def list_searches(session: Session, owner: Owner) -> list[SearchGroupRead]:
    """The Searches the Screening Rules make now, grouped by Target Title in the rules'
    order, each with how its last run went."""
    return SearchGroupRead.grouped(await searches.active(session, owner_id=owner))
