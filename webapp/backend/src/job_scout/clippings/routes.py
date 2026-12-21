from collections.abc import Iterator
from contextlib import contextmanager

from fastapi import APIRouter, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from job_scout.clippings import domain as clippings
from job_scout.clippings.models import Clipping
from job_scout.clippings.schemas import ClippingConfirm, ClippingRead, ClippingSubmit
from job_scout.llm_runs import domain as llm_runs
from job_scout.llm_runs.schemas import LlmRunStart

# A route may build its response from the posting view, above it (see the import contract)
from job_scout.posting_view.schemas import JobPostingRead
from job_scout.routing import Lister, Owner, Session, TaskQueue
from job_scout.settings.routes import SET_UP, run_choice_refusals

router = APIRouter(prefix="/api")


@router.post("/clippings", status_code=201, dependencies=[SET_UP])
async def submit_clipping(
    body: ClippingSubmit, session: Session, task_queue: TaskQueue, lister: Lister, owner: Owner
) -> ClippingRead:
    """Store the pasted text as a Clipping and queue its extraction, with the model choice
    given or else the step's default; poll it for the result. Refused when that model
    cannot be used."""
    with run_choice_refusals():
        clipping = await clippings.submit(
            session,
            task_queue,
            lister,
            owner_id=owner,
            pasted_text=body.pasted_text,
            url=body.url,
            choice=body.choice(),
        )
    return await _read(session, clipping)


@router.get("/clippings/{clipping_id}")
async def get_clipping(clipping_id: int, session: Session, owner: Owner) -> ClippingRead:
    with _refusals():
        clipping = await clippings.clipping(session, owner_id=owner, clipping_id=clipping_id)
    return await _read(session, clipping)


@router.post("/clippings/{clipping_id}/retry", dependencies=[SET_UP])
async def retry_clipping(
    clipping_id: int,
    session: Session,
    task_queue: TaskQueue,
    lister: Lister,
    owner: Owner,
    body: LlmRunStart | None = None,
) -> ClippingRead:
    """Queue the extraction of a failed Clipping again, or of one stuck being read, with the
    model choice given or else the one it was read with. Refused when that model cannot be
    used."""
    with _refusals(), run_choice_refusals():
        clipping = await clippings.retry(
            session,
            task_queue,
            lister,
            owner_id=owner,
            clipping_id=clipping_id,
            choice=None if body is None else body.choice(),
        )
    return await _read(session, clipping)


@router.post("/clippings/{clipping_id}/confirm", status_code=201, dependencies=[SET_UP])
async def confirm_clipping(
    clipping_id: int,
    body: ClippingConfirm,
    session: Session,
    task_queue: TaskQueue,
    lister: Lister,
    owner: Owner,
) -> JobPostingRead:
    """Save a done Clipping as a Manual Entry, with the user's corrections."""
    with _refusals():
        confirmed = await clippings.confirm(
            session,
            task_queue,
            lister,
            owner_id=owner,
            clipping_id=clipping_id,
            **body.model_dump(),
        )
    return JobPostingRead.of(confirmed.posting, confirmed.evaluation)


@router.post("/clippings/{clipping_id}/abandon")
async def abandon_clipping(clipping_id: int, session: Session, owner: Owner) -> ClippingRead:
    """Give up on a done or failed Clipping, for instance for a similar posting already
    stored; nothing is saved as a Job Posting."""
    with _refusals():
        clipping = await clippings.abandon(session, owner_id=owner, clipping_id=clipping_id)
    return await _read(session, clipping)


async def _read(session: AsyncSession, clipping: Clipping) -> ClippingRead:
    return ClippingRead.of(clipping, stuck=await llm_runs.stuck(session, clipping))


@contextmanager
def _refusals() -> Iterator[None]:
    """Map the Clippings package's errors to HTTP."""
    try:
        yield
    except clippings.NoSuchClipping:
        raise HTTPException(status_code=404, detail="No such Clipping") from None
    except clippings.WrongStatus as refusal:
        raise HTTPException(status_code=409, detail=str(refusal)) from None
