"""The switch of each automatic stage: Screening, extraction and Evaluation, each on or off on its
own. Every stage is on until the owner switches it off.

Off pauses the stage, and lets nothing past it. Its looks queue no run, and an automatic run that
has not started is skipped as its turn comes, whether it waits in the queue, is held by a wait or
is to be tried again, without a call (see `screening` and `pipeline_extraction`). A skipped run
never counts as having read its posting, so the posting stays due, and is queued again, the
newest published first, once the stage is back on. A run under way finishes, and what the user
starts always runs.

Whether a run may start is read locked, in the transaction that marks it running, and saving locks
the switch for change. So once a stage is saved as off, no run that had not started does. That
lock comes after any on a price, a wait or a run, and before any on the screening settings or a
posting. Whoever saves holds no other.
"""

import uuid
from typing import Literal, get_args

import procrastinate
from sqlalchemy import ColumnElement, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from job_scout import queue
from job_scout.settings.models import StageSwitch

# The automatic stages the owner may switch off, in the order a posting passes them
type SwitchedStage = Literal["screening", "extraction", "evaluation"]
STAGES: tuple[SwitchedStage, ...] = get_args(SwitchedStage.__value__)

# The look that queues each stage's due work
LOOKS: dict[SwitchedStage, str] = {
    "screening": queue.SCREENING_TASK,
    "extraction": queue.PIPELINE_WORK_TASK,
    "evaluation": queue.PIPELINE_WORK_TASK,
}


async def switched_off(session: AsyncSession, *, owner_id: uuid.UUID) -> frozenset[SwitchedStage]:
    """The stages the owner has switched off."""
    found = await session.scalars(
        select(StageSwitch.stage).where(
            StageSwitch.owner_id == owner_id, StageSwitch.switched_on.is_(False)
        )
    )
    return frozenset(found)


async def may_start(session: AsyncSession, *, owner_id: uuid.UUID, stage: SwitchedStage) -> bool:
    """Whether an automatic run of the stage may start now. The switch does not change until the
    transaction ends, though others may read it."""
    await session.execute(select(func.pg_advisory_xact_lock_shared(_lock_key(owner_id))))
    return stage not in await switched_off(session, owner_id=owner_id)


async def save(
    session: AsyncSession,
    task_queue: procrastinate.App,
    *,
    owner_id: uuid.UUID,
    stage: SwitchedStage,
    on: bool,
) -> None:
    """Switch the stage on or off, committed. Switched on, its due work is queued at once."""
    await session.execute(select(func.pg_advisory_xact_lock(_lock_key(owner_id))))
    await session.execute(
        insert(StageSwitch)
        .values(owner_id=owner_id, stage=stage, switched_on=on)
        .on_conflict_do_update(
            index_elements=[StageSwitch.owner_id, StageSwitch.stage], set_={"switched_on": on}
        )
    )
    await session.commit()
    if on:
        await queue.look_soon(task_queue, LOOKS[stage])


def _lock_key(owner_id: uuid.UUID) -> ColumnElement[int]:
    return func.hashtextextended(f"stage-switches:{owner_id}", 0)
