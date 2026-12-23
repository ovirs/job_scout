from fastapi import APIRouter, HTTPException

from job_scout.ats_registry import domain as ats_registry
from job_scout.discovery import domain as discovery
from job_scout.discovery import runs
from job_scout.discovery.schemas import AtsFrequencyRead, DiscoveryOptionsBody, SearchGroupRead
from job_scout.frequencies import FrequencySave
from job_scout.routing import Owner, Session
from job_scout.search_providers import fresh_runs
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
async def list_searched_atss(session: Session, owner: Owner) -> list[AtsFrequencyRead]:
    """The ATSs Discovery runs the Searches on, with how often: those whose frequency is not
    off. Empty while there is none, when Discovery makes no searches."""
    searched = await ats_registry.searched(session, owner_id=owner)
    return [AtsFrequencyRead.of(each) for each in searched]


@router.get("/settings/atss")
async def list_ats_frequencies(session: Session, owner: Owner) -> list[AtsFrequencyRead]:
    """Every known ATS, whether it is supported (a Pipeline pulls its boards), and how often
    Discovery searches it: every 3 days for a supported one and never for another, unless
    the owner set another. What Discovery finds on an ATS that is not supported are Leads."""
    every = await ats_registry.frequencies(session, owner_id=owner)
    return [AtsFrequencyRead.of(each) for each in every]


@router.put("/settings/atss/{ats}/frequency")
async def save_ats_frequency(
    ats: str, body: FrequencySave, session: Session, owner: Owner
) -> AtsFrequencyRead:
    """Set how often Discovery searches the ATS, on every one of its search hosts, from its
    next run; supported or not. For each Search on each ATS, the least frequent of the Target
    Title's, the ATS's and the Search Provider's frequencies wins, and off always wins. 404
    for an ATS the registry does not know; 409, with the reason, when it would be longer than
    Serper's freshness filter, so that its Fresh Runs would miss days."""
    try:
        saved = await discovery.save_ats_frequency(
            session, owner_id=owner, ats=ats, frequency=body.frequency
        )
    except ats_registry.UnknownAts:
        raise HTTPException(status_code=404, detail="No such ATS") from None
    except fresh_runs.FreshnessConflict as conflict:
        raise HTTPException(status_code=409, detail=str(conflict)) from None
    await session.commit()
    return AtsFrequencyRead.of(saved)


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
