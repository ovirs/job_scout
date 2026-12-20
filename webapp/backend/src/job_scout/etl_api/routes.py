"""The ETL-facing HTTP contract: the only way the ETL reaches the webapp (ADR 0001). Every
route here requires the service credential, as an `Authorization: Bearer` header, and is
idempotent on retry."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from job_scout.ats_registry import domain as ats_registry
from job_scout.ats_registry.registry import SEARCH_HOSTS
from job_scout.discovery import domain as discovery
from job_scout.etl_api import domain as etl_api
from job_scout.etl_api.schemas import (
    AdapterReport,
    EtlSearch,
    EtlSearches,
    EtlWatchlistEntry,
    SearchFailure,
    SearchResults,
    SearchResultsFiled,
    SupportedAts,
)
from job_scout.routing import Owner, Session
from job_scout.searches import domain as searches
from job_scout.watchlist import domain as watchlist

_bearer = HTTPBearer(auto_error=False, description="The ETL's service credential")


def _require_service_credential(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> None:
    presented = None if credentials is None else credentials.credentials
    if not etl_api.authorised(request.app.state.etl_service_token, presented):
        raise HTTPException(
            status_code=401,
            detail="The ETL's service credential is missing or wrong",
            headers={"WWW-Authenticate": "Bearer"},
        )


router = APIRouter(prefix="/api/etl", dependencies=[Depends(_require_service_credential)])


@router.post("/adapters")
async def report_adapters(body: AdapterReport, session: Session) -> SupportedAts:
    """Endpoint 7: the ETL reports the ATSs it has adapters for, at the start of each run.
    The report replaces the last one: those ATSs, and only those, are supported. Refused
    (422) when it names an ATS the registry does not know."""
    try:
        supported = await ats_registry.record_report(session, body.adapters)
    except ats_registry.UnknownAts as unknown:
        raise HTTPException(status_code=422, detail=str(unknown)) from unknown
    await session.commit()
    return SupportedAts(supported=sorted(supported))


@router.get("/watchlist")
async def etl_watchlist(
    session: Session, owner: Owner, ats: str | None = None
) -> list[EtlWatchlistEntry]:
    """Endpoint 1: the Watchlist entries to pull (neither removed nor broken), only those on
    `ats` when given."""
    entries = await watchlist.to_pull(session, owner_id=owner, ats=ats)
    return [EtlWatchlistEntry.of(entry) for entry in entries]


@router.get("/searches")
async def etl_searches(session: Session, owner: Owner) -> EtlSearches:
    """Endpoint 4: the active Searches, and every known ATS's search hosts, which Discovery
    runs each Search on."""
    active = await searches.active(session, owner_id=owner)
    return EtlSearches(
        searches=[EtlSearch.of(search) for search in active], search_hosts=list(SEARCH_HOSTS)
    )


@router.post("/searches/results")
async def submit_search_results(
    body: SearchResults, session: Session, owner: Owner
) -> SearchResultsFiled:
    """Endpoint 5: one Search run's raw results, in the provider's ranking order. Each URL
    is filed: a board on a supported ATS, or a posting on one, joins the Watchlist
    unverified (unless the Watchlist already holds it, watched, removed, rejected or
    broken), while the day's limit on companies added allows; a posting on a known
    unsupported ATS becomes a Lead, titled only from Serper; anything else is dropped.
    Records the run as a success. Idempotent on retry. 404 for no such Search."""
    try:
        filed = await discovery.file_results(
            session,
            owner_id=owner,
            search_id=body.search_id,
            provider=body.provider,
            results=body.to_file(),
        )
    except searches.NoSuchSearch:
        raise HTTPException(status_code=404, detail="No such Search") from None
    await session.commit()
    return SearchResultsFiled.of(filed)


@router.post("/searches/failures", status_code=204)
async def report_search_failure(body: SearchFailure, session: Session, owner: Owner) -> None:
    """Endpoint 6: a Search's run failed, and why; the Searches screen shows it as its last
    run. Recorded for a Search the Screening Rules have since dropped too. 404 for no such
    Search."""
    try:
        await searches.record_failure(
            session, owner_id=owner, search_id=body.search_id, error=body.error
        )
    except searches.NoSuchSearch:
        raise HTTPException(status_code=404, detail="No such Search") from None
    await session.commit()
