"""The columns read of Procrastinate's tables, which its own migrations make: the queue's order,
retry times and try numbers, when each look last ran, and the worker's heartbeat. What became of a
piece of work is never read here: a job normally succeeds whatever its run came to.

A status is compared with a literal, not a parameter, so that Postgres can use the partial indexes
on the few jobs still to run.
"""

from typing import Any

from sqlalchemy import (
    BigInteger,
    ColumnElement,
    DateTime,
    Integer,
    String,
    column,
    literal_column,
    table,
)
from sqlalchemy.dialects.postgresql import JSONB

_TIME = DateTime(timezone=True)

JOBS = table(
    "procrastinate_jobs",
    column("id", BigInteger),
    column("task_name", String),
    column("priority", Integer),
    column("args", JSONB),
    column("status", String),
    column("scheduled_at", _TIME),
    column("attempts", Integer),
    column("worker_id", BigInteger),
)
EVENTS = table(
    "procrastinate_events",
    column("id", BigInteger),
    column("job_id", BigInteger),
    column("type", String),
    column("at", _TIME),
)
WORKERS = table(
    "procrastinate_workers",
    column("id", BigInteger),
    column("last_heartbeat", _TIME),
)

TODO: ColumnElement[Any] = literal_column("'todo'")
DOING: ColumnElement[Any] = literal_column("'doing'")
SUCCEEDED: ColumnElement[Any] = literal_column("'succeeded'")
