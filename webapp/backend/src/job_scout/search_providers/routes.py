from typing import Annotated

import httpx2
from fastapi import APIRouter, Depends, HTTPException, Request

from job_scout.routing import Owner, Session
from job_scout.search_providers import domain as search_providers
from job_scout.search_providers import options
from job_scout.search_providers.models import SEARCH_PROVIDERS, SearchProvider
from job_scout.search_providers.schemas import (
    FullSweepSave,
    MonthlyCapSave,
    PagesSave,
    SearchProviderRead,
)
from job_scout.settings.schemas import ProviderKeySave

# How often Discovery searches through each, and Serper's freshness filter, are saved by
# Discovery, which checks them against each other (see `discovery.routes`)
router = APIRouter(prefix="/api")


def _search_transport(request: Request) -> httpx2.AsyncBaseTransport | None:
    transport: httpx2.AsyncBaseTransport | None = request.app.state.search_transport
    return transport


SearchTransport = Annotated[httpx2.AsyncBaseTransport | None, Depends(_search_transport)]


@router.get("/settings/search-providers")
async def list_search_providers(session: Session, owner: Owner) -> list[SearchProviderRead]:
    """Every Search Provider, the owner's key for it, masked, how often Discovery searches
    through it (Serper daily and Brave weekly unless the owner set another), and the most pages
    a run reads on it (6 of 10 results on Serper and 2 of 20 on Brave unless the owner set
    another), and its Monthly Cap in requests (2,000 on Serper and 900 on Brave unless the
    owner set another or turned it off). Serper's also says how its Fresh Runs and Full Sweeps
    run: Fresh Runs ask for pages of the past week, and a Full Sweep runs every 4 weeks,
    unless the owner set another. Discovery runs on the ones that have a key and are not off;
    with none, it makes no search."""
    setups = await search_providers.setups(session, owner_id=owner)
    return [SearchProviderRead.of(name, setups[name]) for name in SEARCH_PROVIDERS]


async def _read(
    session: Session, owner: Owner, search_provider: SearchProvider
) -> SearchProviderRead:
    setups = await search_providers.setups(session, owner_id=owner)
    return SearchProviderRead.of(search_provider, setups[search_provider])


@router.put("/settings/search-providers/{search_provider}/pages")
async def save_search_provider_pages(
    search_provider: SearchProvider, body: PagesSave, session: Session, owner: Owner
) -> SearchProviderRead:
    """Set the most pages of results a run reads on the Search Provider, from its next run:
    from 1 to 10, of 10 results each on Serper and 20 on Brave."""
    await options.save_pages(
        session, owner_id=owner, search_provider=search_provider, pages=body.pages
    )
    await session.commit()
    return await _read(session, owner, search_provider)


@router.put("/settings/search-providers/{search_provider}/monthly-cap")
async def save_search_provider_monthly_cap(
    search_provider: SearchProvider, body: MonthlyCapSave, session: Session, owner: Owner
) -> SearchProviderRead:
    """Set the most requests Discovery makes through the Search Provider in a calendar month
    (UTC), or null to turn the cap off, from Discovery's next ask for what is due. Search Runs
    whose pages would not fit in what is left of the month wait for the next month, or a
    higher cap; a key's check is never held back by it, but counts toward it."""
    await search_providers.save_monthly_cap(
        session, owner_id=owner, search_provider=search_provider, monthly_cap=body.monthly_cap
    )
    await session.commit()
    return await _read(session, owner, search_provider)


@router.put("/settings/search-providers/serper/full-sweep")
async def save_serper_full_sweep(
    body: FullSweepSave, session: Session, owner: Owner
) -> SearchProviderRead:
    """Set how often Serper runs a Full Sweep of each Search on each ATS, from the next run:
    every 1, 2, 4 or 8 weeks, counted from its last Full Sweep, or off for only its first
    run's. A Fresh Run never puts one off, and when both are due only the Full Sweep runs."""
    await options.save_full_sweep(session, owner_id=owner, full_sweep=body.full_sweep)
    await session.commit()
    return await _read(session, owner, "serper")


@router.put("/settings/search-providers/{search_provider}/key")
async def save_search_provider_key(
    search_provider: SearchProvider,
    body: ProviderKeySave,
    session: Session,
    owner: Owner,
    transport: SearchTransport,
) -> SearchProviderRead:
    """Save the owner's key for the Search Provider, replacing any earlier one; Discovery uses
    it from its next run. Checked first with one search request, which counts as use on the
    owner's plan and toward the Monthly Cap whenever the Search Provider answered it: a key
    the search does not work with is not saved, and the reason is returned (422)."""
    try:
        await search_providers.save_key(
            session,
            owner_id=owner,
            search_provider=search_provider,
            api_key=body.api_key,
            transport=transport,
        )
    except search_providers.KeyNotAccepted as refusal:
        raise HTTPException(status_code=422, detail=str(refusal)) from None
    return await _read(session, owner, search_provider)


@router.delete("/settings/search-providers/{search_provider}/key", status_code=204)
async def remove_search_provider_key(
    search_provider: SearchProvider, session: Session, owner: Owner
) -> None:
    """Remove the owner's key for the Search Provider, which stops Discovery on it."""
    try:
        await search_providers.remove_key(session, owner_id=owner, search_provider=search_provider)
    except search_providers.NoSuchKey:
        raise HTTPException(status_code=404, detail="No key for this Search Provider") from None
