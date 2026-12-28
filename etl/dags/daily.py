"""DAG 1, daily: report the ETL's adapters to the webapp, then run Discovery, then pull every
watched board, each ATS's in a task of its own side by side, so a company discovered in the
morning is pulled the same day, and last fetch the logos that are due.

Each task runs an entrypoint from `job_scout_etl.tasks`, where the work is; the DAG only says
when, in what order and with what retries. Settings are read when a task runs, not when the
DAG is parsed.
"""

import asyncio
from dataclasses import asdict
from datetime import timedelta

from airflow.sdk import dag, task, teardown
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
        (Endpoints 4 to 6). A failed run is reported to the webapp and does not fail the task."""
        return asdict(asyncio.run(tasks.discovery(EtlSettings())))

    @task
    def pull_greenhouse() -> dict[str, int]:
        """Pull every watched Greenhouse board in one request each and submit it as a complete
        snapshot (Endpoints 1 to 3). A failed pull is reported to the webapp and does not fail
        the task."""
        return asdict(asyncio.run(tasks.pull_greenhouse(EtlSettings())))

    @task
    def pull_ashby() -> dict[str, int]:
        """Pull every watched Ashby board in one request each, pay included, and submit it as
        a complete snapshot (Endpoints 1 to 3). A failed pull is reported to the webapp and
        does not fail the task."""
        return asdict(asyncio.run(tasks.pull_ashby(EtlSettings())))

    @task
    def pull_lever() -> dict[str, int]:
        """Pull every watched Lever site in one request each, pay included, and submit it as
        a complete snapshot (Endpoints 1 to 3); a site that lists no postings is first checked
        on Lever's job site, and one Lever no longer has is a failed pull. A failed pull is
        reported to the webapp and does not fail the task."""
        return asdict(asyncio.run(tasks.pull_lever(EtlSettings())))

    # A teardown runs once every pull has ended, however it did, and Airflow leaves it out when
    # it judges the run: a failed pull still fails the run, which any other task after the pulls
    # would hide by succeeding
    @teardown
    def fetch_logos() -> dict[str, int]:
        """Fetch each company's logo from its board's public page, for the companies never
        checked for one or last checked 30 or more days ago, and submit it (Endpoints 8 and 9).
        One that cannot be fetched is tried again on the next run, and does not fail the task."""
        return asdict(asyncio.run(tasks.fetch_logos(EtlSettings())))

    pulls = [pull_greenhouse(), pull_ashby(), pull_lever()]
    report_adapters() >> discovery() >> pulls >> fetch_logos()


daily()
