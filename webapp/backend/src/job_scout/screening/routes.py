from fastapi import APIRouter

from job_scout.routing import Owner, Session
from job_scout.screening import domain as screening
from job_scout.screening.schemas import ScreeningRead

router = APIRouter(prefix="/api")


@router.get("/screening")
async def get_screening(session: Session, owner: Owner) -> ScreeningRead:
    """How Screening stands: the model it calls, whether it can run (it needs a Google key,
    and a Target Title and an Acceptable Location in the Screening Rules), and how many open
    Pipeline postings wait to be screened. Without a Google key they are stored unscreened,
    with no keyword rule in its place."""
    return ScreeningRead.of(await screening.backlog(session, owner_id=owner))
