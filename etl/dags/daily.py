"""DAG 1, daily: report the ETL's adapters to the webapp, then run Discovery, so a company
discovered in the morning is pulled the same day. The board pulls follow Discovery as they
are built.

Each task runs an entrypoint from `job_scout_etl.tasks`, where the work is; the DAG only says
when, in what order and with what retries. Settings are read when a task runs, not when the
DAG is parsed.
"""

import asyncio
from dataclasses import asdict
from datetime import timedelta

from airflow.sdk import dag, task
from airflow.timetables.trigger import CronTriggerTimetable

from job_scout_etl import tasks
from job_scout_etl.config import EtlSettings


@dag(
    dag_id="daily",
    # Every day at midnight UTC, and once as soon as the DAG first appears, so a new ETL
    # reports its adapters without waiting for midnight
    schedule=CronTriggerTimetable("@daily", timezone="UTC", run_immediately=True),
    catchup=False,
    max_active_runs=1,
    # A self-hosted ETL runs as soon as Compose starts it, with no one to unpause it
    is_paused_upon_creation=False,
    # The webapp may still be starting, or restarting: try again a minute later
    default_args={"retries": 3, "retry_delay": timedelta(minutes=1)},
    tags=["job_scout"],
)
def daily() -> None:
    @task
    def report_adapters() -> list[str]:
        """Tell the webapp which ATSs the ETL pulls (Endpoint 7)."""
        return asyncio.run(tasks.report_adapters(EtlSettings()))

    @task
    def discovery() -> dict[str, int]:
        """Run every active Search on every search host of the supported ATSs through the
        search providers the user has given a key for, and submit the results to the webapp
        (Endpoints 4 to 6). A failed Search is reported to the webapp and does not fail the task."""
        return asdict(asyncio.run(tasks.discovery(EtlSettings())))

    report_adapters() >> discovery()


daily()
