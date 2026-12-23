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


def test_the_daily_dag_reports_the_adapters_runs_discovery_then_pulls_the_boards(
    dag_bag: DagBag,
) -> None:
    daily = dag_bag.dags["daily"]

    # Each task by its upstream tasks: `report_adapters` comes first, then `discovery`, then
    # each ATS's board pull, side by side
    assert {task.task_id: task.upstream_task_ids for task in daily.tasks} == {
        "report_adapters": set(),
        "discovery": {"report_adapters"},
        "pull_greenhouse": {"discovery"},
        "pull_ashby": {"discovery"},
        "pull_lever": {"discovery"},
    }


def test_a_failed_task_fails_the_daily_run(dag_bag: DagBag) -> None:
    daily = dag_bag.dags["daily"]

    # Airflow judges a run by its last tasks: a board pull that ran whatever came before it
    # would hide a failed Discovery. A task fails only when the webapp cannot be reached, and
    # then no board can be pulled anyway
    assert {task.trigger_rule for task in daily.tasks} == {"all_success"}


def test_the_daily_dag_runs_every_day(dag_bag: DagBag) -> None:
    daily = dag_bag.dags["daily"]

    assert isinstance(daily.timetable, CronTriggerTimetable)
    assert daily.timetable.description == "At 00:00"
    assert not daily.catchup
