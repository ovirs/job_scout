"""Why automatic work waits, for the banner: each wait, with how many postings it holds."""

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request

from job_scout.llm_runs import domain as llm_runs
from job_scout.llm_runs.schemas import WaitRead
from job_scout.routing import Owner, Session, TaskQueue
from job_scout.waits import domain as waits

router = APIRouter(prefix="/api")


def get_llm_tasks(request: Request) -> Sequence[llm_runs.AnyTask]:
    """Every task that calls the LLM, as the app registered them: whose runs a wait holds."""
    tasks: Sequence[llm_runs.AnyTask] = request.app.state.llm_tasks
    return tasks


LlmTasks = Annotated[Sequence[llm_runs.AnyTask], Depends(get_llm_tasks)]


@router.get("/waits")
async def list_waits(session: Session, tasks: LlmTasks, owner: Owner) -> list[WaitRead]:
    """Why automatic work waits, the oldest reason first, each with how many postings it
    holds: work the user starts goes ahead all the same. Empty while nothing waits, and
    without a Provider's refusal whose try found nothing to call, or a model with no price that
    nothing waits to call."""
    shown = await llm_runs.shown(session, tasks, owner_id=owner, now=datetime.now(UTC))
    return [WaitRead.of(wait, count) for wait, count in shown]


@router.post("/waits/{wait_id}/try-again")
async def try_wait_again(
    wait_id: int, session: Session, task_queue: TaskQueue, tasks: LlmTasks, owner: Owner
) -> WaitRead:
    """Try one call of a Provider that refused calls because of the account at once, rather
    than at its next try. Once a call goes through, every posting waiting resumes, in order.
    Refused for a wait of another reason, which only a new month, a higher limit or a price
    lifts."""
    wait = await waits.owned(session, owner_id=owner, wait_id=wait_id)
    if wait is None:
        raise HTTPException(status_code=404, detail="Nothing waits for that any more")
    try:
        await waits.try_again(session, task_queue, wait)
    except waits.NotTriedAgain:
        raise HTTPException(
            status_code=409, detail="Only a Provider refusing calls can be tried again"
        ) from None
    return WaitRead.of(wait, await llm_runs.held(session, tasks, wait))
