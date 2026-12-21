"""Automatic runs: which LLM runs the app started by itself, and which queueing of a run
each of its tasks is for

Revision ID: 0026
Revises: 0025
Create Date: 2026-12-21 21:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0026"
down_revision: str | None = "0025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Each run table, and the task its runs have on the queue
RUN_TABLES = {
    "clippings": "extract_clipping",
    "evaluations": "evaluate",
    "cover_letter_generations": "generate_cover_letter",
    "location_search_words_runs": "write_location_search_words",
}


def upgrade() -> None:
    # Every run stored so far was the user's doing
    for table in RUN_TABLES:
        op.add_column(
            table, sa.Column("automatic", sa.Boolean(), server_default=sa.false(), nullable=False)
        )
    for table, task_name in RUN_TABLES.items():
        # A run waiting for its next attempt was left running; it is now queued again. It
        # keeps when its first attempt started, which tells the downgrade it had one
        op.execute(
            f"UPDATE {table} AS run SET status = 'queued'"
            " FROM procrastinate_jobs AS job"
            f" WHERE job.task_name = '{task_name}' AND job.status = 'todo'"
            " AND (job.args->>'run_id')::int = run.id AND run.status = 'running'"
        )
        # A task now says when its run was queued, and leaves one queued again since alone
        op.execute(
            "UPDATE procrastinate_jobs AS job"
            " SET args = job.args || jsonb_build_object('queued_at', run.queued_at)"
            f" FROM {table} AS run"
            f" WHERE job.task_name = '{task_name}' AND job.status IN ('todo', 'doing')"
            " AND (job.args->>'run_id')::int = run.id"
        )


def downgrade() -> None:
    for table, task_name in RUN_TABLES.items():
        op.execute(
            f"UPDATE {table} AS run SET status = 'running'"
            " FROM procrastinate_jobs AS job"
            f" WHERE job.task_name = '{task_name}' AND job.status = 'todo'"
            " AND (job.args->>'run_id')::int = run.id"
            " AND run.status = 'queued' AND run.started_at IS NOT NULL"
        )
        # There was no skipped run: the nearest is one replaced without having run
        op.execute(
            f"UPDATE {table} SET status = 'failed', failure_kind = 'stuck',"
            " failure_reason = 'The run was skipped' WHERE status = 'skipped'"
        )
    op.execute(
        "UPDATE procrastinate_jobs SET args = args - 'queued_at'"
        " WHERE status IN ('todo', 'doing') AND args ? 'run_id'"
    )
    for table in RUN_TABLES:
        op.drop_column(table, "automatic")
