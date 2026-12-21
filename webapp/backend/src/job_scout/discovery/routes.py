from fastapi import APIRouter

from job_scout.ats_registry import domain as ats_registry
from job_scout.discovery import domain as discovery
from job_scout.discovery import runs
from job_scout.discovery.schemas import DiscoveryOptionsBody, SearchedAtsRead, SearchGroupRead
from job_scout.routing import Owner, Session
from job_scout.searches import domain as searches

router = APIRouter(prefix="/api")


@router.get("/searches")
async def list_searches(session: Session, owner: Owner) -> list[SearchGroupRead]:
    """The Searches the Screening Rules make now, grouped by Target Title in the rules'
    order, each with how it last ran (failed if any of its latest runs did), the companies it
    added to the Watchlist (in all and in the last 7 days) and the Leads it found."""
    active = await searches.active(session, owner_id=owner)
    last_runs = await runs.last_runs(session, owner_id=owner, of=active)
    yields = await discovery.yields(session, owner_id=owner, of=active)
    return SearchGroupRead.grouped(active, last_runs, yields)


@router.get("/searches/atss")
async def list_searched_atss(session: Session) -> list[SearchedAtsRead]:
    """The ATSs Discovery runs the Searches on: the supported ones, those the ETL's latest
    report has an adapter for. Empty while there is none, when Discovery makes no searches."""
    return [SearchedAtsRead.of(ats) for ats in await ats_registry.searched(session)]


@router.get("/settings/discovery")
async def get_discovery_options(session: Session, owner: Owner) -> DiscoveryOptionsBody:
    """How Discovery runs: the most companies a day's run adds to the Watchlist, 50 unless
    the owner set another or none."""
    return DiscoveryOptionsBody(
        limit_companies_per_run=await discovery.limit_companies_per_run(session, owner_id=owner)
    )


@router.put("/settings/discovery")
async def save_discovery_options(
    body: DiscoveryOptionsBody, session: Session, owner: Owner
) -> DiscoveryOptionsBody:
    """Set the most companies a day's Discovery run adds to the Watchlist, or null for no
    limit. It applies from the next Search Run's results."""
    await discovery.save_limit_companies_per_run(
        session, owner_id=owner, limit=body.limit_companies_per_run
    )
    await session.commit()
    return body
