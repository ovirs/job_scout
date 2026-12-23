"""The resources every process (API server, worker) needs: database sessions and the task queue."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

import procrastinate
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from job_scout import db, queue
from job_scout.board_checks import domain as board_checks
from job_scout.board_checks.tasks import BOARD_CHECK
from job_scout.clippings.tasks import EXTRACTION
from job_scout.config import Settings
from job_scout.cover_letters.tasks import GENERATION
from job_scout.llm_runs import domain as llm_runs
from job_scout.pipeline_extraction import domain as pipeline_extraction
from job_scout.pipeline_extraction.tasks import PIPELINE_EXTRACTION, WORKER_EVALUATION
from job_scout.screening import domain as screening
from job_scout.screening.tasks import SCREENING
from job_scout.screening_rules.tasks import SEARCH_WORDS

# Every task that calls the LLM, or Google's Decisions API, registered on the queue
LLM_TASKS: list[llm_runs.AnyTask] = [
    EXTRACTION,
    WORKER_EVALUATION,
    GENERATION,
    SEARCH_WORDS,
    SCREENING,
    BOARD_CHECK,
    PIPELINE_EXTRACTION,
]


@dataclass(frozen=True)
class Runtime:
    sessions: async_sessionmaker[AsyncSession]
    task_queue: procrastinate.App


@asynccontextmanager
async def open_runtime(settings: Settings) -> AsyncIterator[Runtime]:
    """Open the queue on a fresh engine; close both on exit."""
    engine = db.create_engine(settings)
    task_queue = queue.build(settings)
    llm_runs.register(task_queue, settings, LLM_TASKS)
    screening.register(task_queue, SCREENING)
    board_checks.register(task_queue)
    pipeline_extraction.register(task_queue, PIPELINE_EXTRACTION, WORKER_EVALUATION)
    try:
        async with task_queue.open_async():
            yield Runtime(db.create_sessionmaker(engine), task_queue)
    finally:
        await engine.dispose()
