"""The ETL-facing HTTP contract: the only way the ETL reaches the webapp (ADR 0001). Every
route here requires the service credential, as an `Authorization: Bearer` header, and is
idempotent on retry."""

from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import ValidationError

from job_scout import queue
from job_scout.ats_registry import domain as ats_registry
from job_scout.discovery import caps
from job_scout.discovery import domain as discovery
from job_scout.etl_api import domain as etl_api
from job_scout.etl_api import request_body
from job_scout.etl_api.schemas import (
    AdapterReport,
    BoardSnapshot,
    DueAsk,
    EtlSearches,
    EtlWatchlistEntry,
    LogoCheck,
    LogoChecked,
    LogoDue,
    PullOutcome,
    SearchFailure,
    SearchResults,
    SearchResultsFiled,
    SnapshotIngested,
    SupportedAts,
)
from job_scout.routing import Owner, Session, TaskQueue
from job_scout.searches import domain as searches
from job_scout.watchlist import domain as watchlist
from job_scout.watchlist import logos, pulls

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


# The most a board snapshot may be, uncompressed
MAX_SNAPSHOT_BYTES = 150 * 1024 * 1024


async def _board_snapshot(request: Request) -> BoardSnapshot:
    """The snapshot in the request's body. Read here rather than by FastAPI, which knows no
    gzip and reads a body before it checks the service credential."""
    body = await request_body.read(request, limit=MAX_SNAPSHOT_BYTES)
    try:
        return BoardSnapshot.model_validate_json(body)
    except ValidationError as error:
        # Without the input, which may be the whole board
        errors = error.errors(include_input=False, include_url=False, include_context=False)
        raise RequestValidationError(
            [{**each, "loc": ("body", *each["loc"])} for each in errors]
        ) from error


def _snapshot_openapi() -> dict[str, Any]:
    """The snapshot's body as the OpenAPI schema describes it, its one nested model inline."""
    schema = BoardSnapshot.model_json_schema()
    schema["properties"]["postings"]["items"] = schema.pop("$defs")["SnapshotPosting"]
    return {"requestBody": {"required": True, "content": {"application/json": {"schema": schema}}}}


@router.post("/boards/snapshots", openapi_extra=_snapshot_openapi())
async def submit_board_snapshot(
    snapshot: Annotated[BoardSnapshot, Depends(_board_snapshot)],
    session: Session,
    task_queue: TaskQueue,
    owner: Owner,
) -> SnapshotIngested:
    """Endpoint 2: every posting one pull read from a board, as JSON, gzip-compressed
    (`Content-Encoding: gzip`) or not, up to 150 MB uncompressed (413 past it). All are
    stored, unscreened; those stored already are updated when their text changed, and
    reopened when closed. A `complete` snapshot closes the open postings it does not
    contain, except that a board with 5 or more open closes on an empty one only from the
    second pull's in a row. Records the pull as a success, which verifies the entry. 409 when
    the board is not an active Watchlist entry. A snapshot without descriptions is refused
    (422) for now. A retry, known by its `pull_id`, changes nothing. The postings new or
    changed are screened in the background, once there is a Google key and Screening Rules
    to screen against.

    The board of a company Discovery found is checked on its first pull, before anything of it
    is stored, which may take up to two minutes. `board` says what it came to: `ingested`;
    `rejected`, the company being an Aggregator's, an IT Services Firm's or an ATS's test
    board, never to be pulled again unless the user adds it anyway; or `undecided`, when the
    check could not be made, for its next pull to try again. A company is decided once."""
    try:
        ingested = await etl_api.ingest_snapshot(
            session,
            task_queue,
            owner_id=owner,
            ats=snapshot.ats,
            ats_board=snapshot.ats_board,
            pull_id=snapshot.pull_id,
            complete=snapshot.complete,
            board_name=(snapshot.board_name or "").strip() or None,
            postings=snapshot.pulled(),
        )
    except pulls.NotWatched as refused:
        raise HTTPException(status_code=409, detail=str(refused)) from refused
    await session.commit()
    if ingested.board == "ingested":
        await queue.screen_soon(task_queue)
    return SnapshotIngested.of(ingested)


@router.post("/boards/outcomes", status_code=204)
async def report_pull_outcome(body: PullOutcome, session: Session, owner: Owner) -> None:
    """Endpoint 3: a pull that produced no snapshot, and why. The seventh `failed` in a row
    marks the entry broken: it is no longer pulled, and its open postings close.
    `rate_limited` is only recorded: neither a failure nor a success. 409 when the board is
    not an active Watchlist entry, except that a report on one already broken changes
    nothing. A retry, known by its `pull_id`, changes nothing."""
    record = pulls.record_failure if body.outcome == "failed" else pulls.record_rate_limited
    try:
        await record(
            session,
            owner_id=owner,
            ats=body.ats,
            ats_board=body.ats_board,
            pull_id=body.pull_id,
            error=body.error,
            now=datetime.now(UTC),
        )
    except pulls.NotWatched as refused:
        raise HTTPException(status_code=409, detail=str(refused)) from refused
    await session.commit()


@router.get("/logos/due")
async def etl_logos_due(session: Session, owner: Owner, ats: str) -> list[LogoDue]:
    """Endpoint 8: the boards on `ats` whose company's logo is to be looked for: those of the
    Watchlist entries to pull never checked for one, or last checked 30 or more days ago. Not
    one Discovery found whose board has not passed its check yet."""
    entries = await logos.due(session, owner_id=owner, ats=ats, now=datetime.now(UTC))
    return [LogoDue.of(entry) for entry in entries]


@router.post("/logos/checks")
async def submit_logo_check(body: LogoCheck, session: Session, owner: Owner) -> LogoChecked:
    """Endpoint 9: an image a company's board page shows as its logo, or null, that it shows
    none that can be kept. Either replaces what the last check found, and the next check is due
    30 days later. Only a PNG, JPEG, WebP or GIF that can be read, of up to 512 KB, is kept:
    for anything else, SVG included, `kept` is false and nothing is recorded, so that the page's
    next image can be sent, or null once there is no other. Never null when the page or an image
    could not be fetched. Changes nothing about the company's pulls. 409 when the board is not
    an active Watchlist entry."""
    try:
        entry = await pulls.active_entry(
            session, owner_id=owner, ats=body.ats, ats_board=body.ats_board
        )
    except pulls.NotWatched as refused:
        raise HTTPException(status_code=409, detail=str(refused)) from refused
    now = datetime.now(UTC)
    if body.image is None:
        await logos.record_none(session, entry, now=now)
        kept = False
    else:
        kept = await logos.keep(session, entry, image=body.image, now=now)
    await session.commit()
    return LogoChecked(kept=kept)


@router.post("/searches/due")
async def etl_searches(body: DueAsk, session: Session, owner: Owner) -> EtlSearches:
    """Endpoint 4: the Search Providers in use (those with a key, not off), with the key in
    full, and the Search Runs that are due, in order: each active Search, on each search host
    of an ATS whose frequency is not off, through each Search Provider in use, once the least
    frequent of the Target Title's, the ATS's and the Search Provider's frequencies has passed
    since its last success, counted in UTC days. One that never ran is due; one that failed is
    not handed out again the same UTC day. Each comes with its kind and the most pages to
    read: a combination's first run is a Full Sweep, with no freshness filter; on Serper the
    later ones are Fresh Runs with the owner's freshness filter, plus a Full Sweep at its own
    frequency, which alone runs when both are due; a Fresh Run whose filter would not reach
    back to the last success is a Full Sweep instead. On Brave every run is a Full Sweep.

    Only runs whose pages fit in what is left of their Search Provider's Monthly Cap are
    handed out, each under a new `run_id` and holding its pages, `max_requests`, until a
    report of that `run_id`; the others wait for the next month or a higher cap. A
    combination handed out to another `batch_id` and not reported is left to it for 6 hours.
    Asked again under the same `batch_id`, as on a retry, a run that batch holds, not
    reported and still due, is handed out again under the same `run_id`, and one it reported
    is not handed out to it again, though due again. The ETL runs them, reports each under
    its `run_id`, and asks again until none is due."""
    handed = await caps.hand_out(session, owner_id=owner, batch_id=body.batch_id)
    await session.commit()
    return EtlSearches.of(handed)


@router.post("/searches/results")
async def submit_search_results(
    body: SearchResults, session: Session, owner: Owner
) -> SearchResultsFiled:
    """Endpoint 5: one Search Run's raw results, in the provider's ranking order. Each URL
    is filed: a board on a supported ATS, or a posting on one, joins the Watchlist
    unverified (unless the Watchlist already holds it, watched, removed or rejected; a
    broken one gets another try), while the day's limit on companies added allows; a posting
    on a known unsupported ATS becomes a Lead, titled only from Serper; anything else is
    dropped. Records the run, with its kind and freshness filter, as a success unless
    Endpoint 6 reported it failed. A retry, known by its `run_id`, changes nothing.
    404 for no such Search; 422 for a host no known ATS is searched on, a Full Sweep with a
    filter, or a Fresh Run on Brave."""
    try:
        filed = await discovery.file_results(
            session,
            owner_id=owner,
            reported=body.reported(),
            results=body.to_file(),
        )
    except searches.NoSuchSearch:
        raise HTTPException(status_code=404, detail="No such Search") from None
    except ats_registry.UnknownSearchHost as unknown:
        raise HTTPException(status_code=422, detail=str(unknown)) from unknown
    await session.commit()
    return SearchResultsFiled.of(filed)


@router.post("/searches/failures", status_code=204)
async def report_search_failure(body: SearchFailure, session: Session, owner: Owner) -> None:
    """Endpoint 6: a Search Run failed, and why; the Searches screen shows it. One that had
    found something submits those results after, under the same `run_id`, and is still one
    run. Recorded, with its kind and freshness filter, for a Search the Screening Rules have
    since dropped too. A retry changes nothing. 404 for no such Search; 422 for a host no
    known ATS is searched on, a Full Sweep with a filter, or a Fresh Run on Brave."""
    try:
        await discovery.record_failure(
            session, owner_id=owner, reported=body.reported(), error=body.error
        )
    except searches.NoSuchSearch:
        raise HTTPException(status_code=404, detail="No such Search") from None
    except ats_registry.UnknownSearchHost as unknown:
        raise HTTPException(status_code=422, detail=str(unknown)) from unknown
    await session.commit()
