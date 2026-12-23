from fastapi import APIRouter, HTTPException

from job_scout.ats_registry import domain as ats_registry
from job_scout.discovery import domain as discovery
from job_scout.discovery import freshness, runs
from job_scout.discovery.schemas import AtsFrequencyRead, DiscoveryOptionsBody, SearchGroupRead
from job_scout.frequencies import FrequencySave
from job_scout.routing import Owner, Session
from job_scout.screening_rules import domain as screening_rules
from job_scout.screening_rules.schemas import ScreeningRulesRead
from job_scout.search_providers import domain as search_providers
from job_scout.search_providers.models import SearchProvider
from job_scout.search_providers.schemas import FreshnessSave, SearchProviderRead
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
        saved = await freshness.save_ats_frequency(
            session, owner_id=owner, ats=ats, frequency=body.frequency
        )
    except ats_registry.UnknownAts:
        raise HTTPException(status_code=404, detail="No such ATS") from None
    except freshness.FreshnessConflict as conflict:
        raise HTTPException(status_code=409, detail=str(conflict)) from None
    await session.commit()
    return AtsFrequencyRead.of(saved)


@router.put("/screening-rules/target-titles/{target_title_id}/frequency")
async def save_target_title_frequency(
    target_title_id: int, body: FrequencySave, session: Session, owner: Owner
) -> ScreeningRulesRead:
    """Set how often Discovery searches for a Target Title of the current Screening Rules,
    from its next run: off makes no Searches for it, as weekly, every 3 days or daily brings
    them back. Not a new version, so nothing is screened again. For each Search on each ATS,
    the least frequent of the Target Title's, the ATS's and the Search Provider's frequencies
    wins, and off always wins. 404 for a title not in the current rules; 409, with the reason,
    when it would be longer than Serper's freshness filter, so that its Fresh Runs would miss
    days, whether or not the title has Searches yet."""
    try:
        await freshness.save_title_frequency(
            session, owner_id=owner, target_title_id=target_title_id, frequency=body.frequency
        )
    except screening_rules.NoSuchTitle:
        raise HTTPException(status_code=404, detail="No such Target Title") from None
    except freshness.FreshnessConflict as conflict:
        raise HTTPException(status_code=409, detail=str(conflict)) from None
    await session.commit()
    rules = await screening_rules.current(session, owner_id=owner)
    assert rules is not None  # it holds the title
    return ScreeningRulesRead.of(rules)


@router.put("/settings/search-providers/{search_provider}/frequency")
async def save_search_provider_frequency(
    search_provider: SearchProvider, body: FrequencySave, session: Session, owner: Owner
) -> SearchProviderRead:
    """Set how often Discovery searches through the Search Provider, from its next run: off
    pauses it, keeping its key. For each Search on each ATS, the least frequent of the Target
    Title's, the ATS's and the Search Provider's frequencies wins, and off always wins. 409,
    with the reason, when it would bring a frequency longer than Serper's freshness filter
    into use, so that its Fresh Runs would miss days."""
    try:
        await freshness.save_provider_frequency(
            session, owner_id=owner, search_provider=search_provider, frequency=body.frequency
        )
    except freshness.FreshnessConflict as conflict:
        raise HTTPException(status_code=409, detail=str(conflict)) from None
    await session.commit()
    setups = await search_providers.setups(session, owner_id=owner)
    return SearchProviderRead.of(search_provider, setups[search_provider])


@router.put("/settings/search-providers/serper/freshness")
async def save_serper_freshness(
    body: FreshnessSave, session: Session, owner: Owner
) -> SearchProviderRead:
    """Set how old a page Serper's Fresh Runs ask for at most, from the next run: the past
    day, week or month, or none for no filter. 409, with the reason, when it is shorter than
    how often a Target Title, an ATS or Serper is searched, so that days would be missed."""
    try:
        await freshness.save_freshness(session, owner_id=owner, freshness=body.freshness)
    except freshness.FreshnessConflict as conflict:
        raise HTTPException(status_code=409, detail=str(conflict)) from None
    await session.commit()
    setups = await search_providers.setups(session, owner_id=owner)
    return SearchProviderRead.of("serper", setups["serper"])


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
