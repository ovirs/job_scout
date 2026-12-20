from fastapi import APIRouter

from job_scout.leads import domain as leads
from job_scout.leads.schemas import LeadRead
from job_scout.routing import Owner, Session

router = APIRouter(prefix="/api")


@router.get("/leads")
async def list_leads(session: Session, owner: Owner) -> list[LeadRead]:
    """The Leads Discovery found on unsupported ATSs, newest first."""
    return [LeadRead.of(lead) for lead in await leads.leads(session, owner_id=owner)]
