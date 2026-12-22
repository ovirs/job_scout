"""The background worker: runs every queued task. Start with `python -m job_scout.worker`."""

import asyncio
import logging

from job_scout import queue, tables  # noqa: F401  # tables: registers every table
from job_scout.config import Settings
from job_scout.llm import providers
from job_scout.llm.interface import Connect, ModelLister
from job_scout.runtime import open_runtime


async def run(
    settings: Settings,
    *,
    connect: Connect | None = None,
    lister: ModelLister | None = None,
    wait: bool = True,
) -> None:
    """Run queued tasks, `worker_concurrency` at once; with `wait=False`, return once there is
    none left to start, which with several at once can leave a task due a retry on the queue.

    Each LLM call goes to the API of the run's Provider with the run owner's key, read
    afresh for every attempt, unless another `connect` is given; and the Providers' models
    are those of their adapters, unless another `lister` is given.
    """
    connect = connect or providers.connect
    lister = lister or providers.ProviderModelLister()
    async with open_runtime(settings) as runtime:
        await runtime.task_queue.run_worker_async(
            additional_context=queue.worker_context(runtime.sessions, connect, lister),
            wait=wait,
            concurrency=settings.worker_concurrency,
        )


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(run(Settings()))
