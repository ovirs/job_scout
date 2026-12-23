from typing import Annotated

import httpx2
from fastapi import APIRouter, Depends, HTTPException, Request

from job_scout.frequencies import FrequencySave
from job_scout.routing import Owner, Session
from job_scout.search_providers import domain as search_providers
from job_scout.search_providers.models import SEARCH_PROVIDERS, SearchProvider
from job_scout.search_providers.schemas import SearchProviderRead
from job_scout.settings.schemas import ProviderKeySave

router = APIRouter(prefix="/api")


def _search_transport(request: Request) -> httpx2.AsyncBaseTransport | None:
    transport: httpx2.AsyncBaseTransport | None = request.app.state.search_transport
    return transport


SearchTransport = Annotated[httpx2.AsyncBaseTransport | None, Depends(_search_transport)]


@router.get("/settings/search-providers")
async def list_search_providers(session: Session, owner: Owner) -> list[SearchProviderRead]:
    """Every Search Provider, the owner's key for it, masked, and how often Discovery
    searches through it (Serper daily and Brave weekly unless the owner set another). Discovery
    runs on the ones that have a key and are not off; with none, it makes no search."""
    keys = await search_providers.keys(session, owner_id=owner)
    frequencies = await search_providers.frequencies(session, owner_id=owner)
    return [
        SearchProviderRead.of(
            search_provider, keys.get(search_provider), frequencies[search_provider]
        )
        for search_provider in SEARCH_PROVIDERS
    ]


@router.put("/settings/search-providers/{search_provider}/frequency")
async def save_search_provider_frequency(
    search_provider: SearchProvider, body: FrequencySave, session: Session, owner: Owner
) -> SearchProviderRead:
    """Set how often Discovery searches through the Search Provider, from its next run: off
    pauses it, keeping its key. For each Search on each ATS, the least frequent of the Target
    Title's, the ATS's and the Search Provider's frequencies wins, and off always wins."""
    await search_providers.save_frequency(
        session, owner_id=owner, search_provider=search_provider, frequency=body.frequency
    )
    await session.commit()
    keys = await search_providers.keys(session, owner_id=owner)
    return SearchProviderRead.of(search_provider, keys.get(search_provider), body.frequency)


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
        key = await search_providers.save_key(
            session,
            owner_id=owner,
            search_provider=search_provider,
            api_key=body.api_key,
            transport=transport,
        )
    except search_providers.KeyNotAccepted as refusal:
        raise HTTPException(status_code=422, detail=str(refusal)) from None
    frequencies = await search_providers.frequencies(session, owner_id=owner)
    return SearchProviderRead.of(search_provider, key, frequencies[search_provider])


@router.delete("/settings/search-providers/{search_provider}/key", status_code=204)
async def remove_search_provider_key(
    search_provider: SearchProvider, session: Session, owner: Owner
) -> None:
    """Remove the owner's key for the Search Provider, which stops Discovery on it."""
    try:
        await search_providers.remove_key(session, owner_id=owner, search_provider=search_provider)
    except search_providers.NoSuchKey:
        raise HTTPException(status_code=404, detail="No key for this Search Provider") from None
