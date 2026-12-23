import uuid
from typing import Annotated

import httpx2
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from job_scout.frequencies import FrequencySave
from job_scout.routing import Owner, Session
from job_scout.search_providers import domain as search_providers
from job_scout.search_providers import fresh_runs
from job_scout.search_providers.models import SEARCH_PROVIDERS, SearchProvider
from job_scout.search_providers.schemas import (
    FreshnessSave,
    FullSweepSave,
    PagesSave,
    SearchProviderRead,
)
from job_scout.settings.schemas import ProviderKeySave

router = APIRouter(prefix="/api")


def _search_transport(request: Request) -> httpx2.AsyncBaseTransport | None:
    transport: httpx2.AsyncBaseTransport | None = request.app.state.search_transport
    return transport


SearchTransport = Annotated[httpx2.AsyncBaseTransport | None, Depends(_search_transport)]


async def _read(
    session: AsyncSession, owner: uuid.UUID, search_provider: SearchProvider
) -> SearchProviderRead:
    """The Search Provider as the owner has it set up now."""
    return (await _read_all(session, owner))[SEARCH_PROVIDERS.index(search_provider)]


async def _read_all(session: AsyncSession, owner: uuid.UUID) -> list[SearchProviderRead]:
    keys = await search_providers.keys(session, owner_id=owner)
    frequencies = await search_providers.frequencies(session, owner_id=owner)
    options = await fresh_runs.options(session, owner_id=owner)
    return [
        SearchProviderRead.of(
            search_provider, keys.get(search_provider), frequencies[search_provider], options
        )
        for search_provider in SEARCH_PROVIDERS
    ]


@router.get("/settings/search-providers")
async def list_search_providers(session: Session, owner: Owner) -> list[SearchProviderRead]:
    """Every Search Provider, the owner's key for it, masked, how often Discovery searches
    through it (Serper daily and Brave weekly unless the owner set another), and the most pages
    a run reads on it (6 of 10 results on Serper and 2 of 20 on Brave unless the owner set
    another). Serper's also says how its Fresh Runs and Full Sweeps run: Fresh Runs ask for
    pages of the past week, and a Full Sweep runs every 4 weeks, unless the owner set another.
    Discovery runs on the ones that have a key and are not off; with none, it makes no
    search."""
    return await _read_all(session, owner)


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
        await search_providers.save_frequency(
            session, owner_id=owner, search_provider=search_provider, frequency=body.frequency
        )
    except fresh_runs.FreshnessConflict as conflict:
        raise HTTPException(status_code=409, detail=str(conflict)) from None
    await session.commit()
    return await _read(session, owner, search_provider)


@router.put("/settings/search-providers/{search_provider}/pages")
async def save_search_provider_pages(
    search_provider: SearchProvider, body: PagesSave, session: Session, owner: Owner
) -> SearchProviderRead:
    """Set the most pages of results a run reads on the Search Provider, from its next run:
    from 1 to 10, of 10 results each on Serper and 20 on Brave."""
    await fresh_runs.save_pages(
        session, owner_id=owner, search_provider=search_provider, pages=body.pages
    )
    await session.commit()
    return await _read(session, owner, search_provider)


@router.put("/settings/search-providers/serper/freshness")
async def save_serper_freshness(
    body: FreshnessSave, session: Session, owner: Owner
) -> SearchProviderRead:
    """Set how old a page Serper's Fresh Runs ask for at most, from the next run: the past
    day, week or month, or none for no filter. 409, with the reason, when it is shorter than
    how often a Target Title, an ATS or Serper is searched, so that days would be missed."""
    try:
        await fresh_runs.save_freshness(session, owner_id=owner, freshness=body.freshness)
    except fresh_runs.FreshnessConflict as conflict:
        raise HTTPException(status_code=409, detail=str(conflict)) from None
    await session.commit()
    return await _read(session, owner, "serper")


@router.put("/settings/search-providers/serper/full-sweep")
async def save_serper_full_sweep(
    body: FullSweepSave, session: Session, owner: Owner
) -> SearchProviderRead:
    """Set how often Serper runs a Full Sweep of each Search on each ATS, from the next run:
    every 1, 2, 4 or 8 weeks, counted from its last Full Sweep, or off for only its first
    run's. A Fresh Run never puts one off, and when both are due only the Full Sweep runs."""
    await fresh_runs.save_full_sweep(session, owner_id=owner, full_sweep=body.full_sweep)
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
    owner's plan: a key the search does not work with is not saved, and the reason is
    returned (422)."""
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
