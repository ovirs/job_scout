"""The DAGs load into Airflow, with the tasks and dependencies each should have. Parsing a
DAG runs none of its tasks, and needs neither the webapp nor a scheduler."""

from pathlib import Path

import pytest
from airflow.dag_processing.dagbag import DagBag
from airflow.timetables.trigger import CronTriggerTimetable

DAGS = Path(__file__).parents[1] / "dags"


@pytest.fixture(scope="module")
def dag_bag() -> DagBag:
    return DagBag(dag_folder=DAGS)


def test_the_dags_import_without_errors(dag_bag: DagBag) -> None:
    assert dag_bag.import_errors == {}
    assert set(dag_bag.dag_ids) == {"daily"}


def test_the_daily_dag_reports_the_adapters_then_runs_discovery(dag_bag: DagBag) -> None:
    daily = dag_bag.dags["daily"]

    # Each task by its upstream tasks: `report_adapters` comes first, then `discovery`, which
    # the board pulls will follow
    assert {task.task_id: task.upstream_task_ids for task in daily.tasks} == {
        "report_adapters": set(),
        "discovery": {"report_adapters"},
    }


def test_the_daily_dag_runs_every_day(dag_bag: DagBag) -> None:
    daily = dag_bag.dags["daily"]

    assert isinstance(daily.timetable, CronTriggerTimetable)
    assert daily.timetable.description == "At 00:00"
    assert not daily.catchup
