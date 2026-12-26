"""What the background work is doing, for the Activity page."""

from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request

from job_scout.activity import domain as activity
from job_scout.activity.schemas import ActivityRead, EndedRunsRead, RunStep
from job_scout.llm_runs.routes import LlmTasks
from job_scout.routing import Lister, Owner, Session

router = APIRouter(prefix="/api")


def get_worker_slots(request: Request) -> int:
    """How many tasks the worker runs at once, by the API's own setting, which Compose gives the
    worker too."""
    slots: int = request.app.state.worker_slots
    return slots


WorkerSlots = Annotated[int, Depends(get_worker_slots)]


@router.get("/activity")
async def get_activity(
    session: Session, owner: Owner, lister: Lister, tasks: LlmTasks, slots: WorkerSlots
) -> ActivityRead:
    """Whether the background work goes on, what is to do at each stage and what holds it, what is
    running and next in line, and what the ETL last reported. Changes nothing."""
    await activity.reading(session)
    return await activity.activity(
        session, lister, tasks, owner_id=owner, slots=slots, now=datetime.now(UTC)
    )


@router.get("/activity/ended")
async def list_ended_runs(
    session: Session,
    owner: Owner,
    step: RunStep | None = None,
    status: Literal["done", "failed", "skipped"] | None = None,
    started_by: Literal["app", "user"] | None = None,
    # The list only ever grows by its button, so it is read whole each time, however long
    limit: Annotated[int, Query(ge=1, le=1_000_000)] = 20,
) -> EndedRunsRead:
    """The runs that ended, the last first: done and failed ones, or those of one `status`; those
    skipped show only when asked for. Changes nothing."""
    await activity.reading(session)
    return await activity.ended_runs(
        session,
        owner_id=owner,
        step=step,
        status=status,
        automatic=None if started_by is None else started_by == "app",
        limit=limit,
    )
