"""The switch of each automatic stage: Screening, extraction and Evaluation, each on or off on its
own. Every stage is on until the owner switches it off.

Off pauses the stage, and lets nothing past it. Its looks queue no run, and an automatic run that
has not started is skipped as its turn comes, whether it waits in the queue, is held by a wait or
is to be tried again, without a call (see `screening` and `pipeline_extraction`). A skipped run
never counts as having read its posting, so the posting stays due, and is queued again, the
newest published first, once the stage is back on. A run under way finishes, and what the user
starts always runs.

Back on, all its work due is queued together, so that it starts in order: a run in line from
before the switch was last turned never starts (see `last_turned`), but is skipped and its posting
queued afresh, with those that came meanwhile.

What holds a later stage's work too is for `pipeline_extraction` to say.

A look that queues runs, and a run as it starts, read the switches locked until their transaction
ends, and saving waits for them. So once a stage is saved as off, none of its runs is queued, and
none that had not started does.
"""

import asyncio
import uuid
from collections.abc import Iterable
from datetime import UTC, datetime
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

# The looks that queue the work each stage held
LOOKS: dict[SwitchedStage, tuple[str, ...]] = {
    "screening": (queue.SCREENING_TASK, queue.PIPELINE_WORK_TASK),
    "extraction": (queue.PIPELINE_WORK_TASK,),
    "evaluation": (queue.PIPELINE_WORK_TASK,),
}

# How often saving looks whether those reading the switches locked are done
SAVE_TRIED_EVERY = 0.02  # seconds


async def switched_off(
    session: AsyncSession, *, owner_id: uuid.UUID, lock: bool = False
) -> frozenset[SwitchedStage]:
    """The stages the owner has switched off. With `lock`, none changes until the transaction
    ends, though others may read them locked too: for what queues or starts a run by them. It
    may be taken in any order with other locks (see `save`)."""
    if lock:
        await session.execute(select(func.pg_advisory_xact_lock_shared(_lock_key(owner_id))))
    found = await session.scalars(
        select(StageSwitch.stage).where(
            StageSwitch.owner_id == owner_id, StageSwitch.switched_on.is_(False)
        )
    )
    return frozenset(found)


async def last_turned(
    session: AsyncSession, *, owner_id: uuid.UUID, stages: Iterable[SwitchedStage]
) -> datetime:
    """When the owner last switched any of the stages on or off; long ago if never. An automatic
    run they hold that was queued before then, and has not started, never does."""
    found: datetime | None = await session.scalar(
        select(func.max(StageSwitch.switched_at)).where(
            StageSwitch.owner_id == owner_id, StageSwitch.stage.in_(tuple(stages))
        )
    )
    return found or datetime.min.replace(tzinfo=UTC)


async def save(
    session: AsyncSession,
    task_queue: procrastinate.App,
    *,
    owner_id: uuid.UUID,
    stage: SwitchedStage,
    on: bool,
) -> None:
    """Switch the stage on or off, committed, unless it is already. Switched on, its due work is
    queued at once.

    Tries for the lock rather than wait in line for it: whoever reads the switches locked would
    wait behind it there, while holding a run that another reader waits for, say, and so none
    would ever end. As it is, a reader waits only for a save that has the lock, which waits for
    nothing."""
    while not await session.scalar(select(func.pg_try_advisory_xact_lock(_lock_key(owner_id)))):
        await asyncio.sleep(SAVE_TRIED_EVERY)
    is_on = stage not in await switched_off(session, owner_id=owner_id)
    if on != is_on:
        turned = {"switched_on": on, "switched_at": func.clock_timestamp()}
        await session.execute(
            insert(StageSwitch)
            .values(owner_id=owner_id, stage=stage, **turned)
            .on_conflict_do_update(
                index_elements=[StageSwitch.owner_id, StageSwitch.stage], set_=turned
            )
        )
    await session.commit()
    if on:
        for look in LOOKS[stage]:
            await queue.look_soon(task_queue, look)


def _lock_key(owner_id: uuid.UUID) -> ColumnElement[int]:
    return func.hashtextextended(f"stage-switches:{owner_id}", 0)
