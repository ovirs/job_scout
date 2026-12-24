"""The First Run Budget: each owner's, in dollars, where they chose one

Revision ID: 0041
Revises: 0040
Create Date: 2026-12-24 15:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0041"
down_revision: str | None = "0040"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Every table of LLM runs, which a wait may hold
RUN_TABLES = (
    "clippings",
    "evaluations",
    "cover_letter_generations",
    "location_search_words_runs",
    "screening_runs",
    "pipeline_extractions",
    "board_check_runs",
)


def upgrade() -> None:
    op.create_table(
        "first_run_budgets",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("budget", sa.Numeric(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("owner_id"),
    )
    op.create_index(
        "ix_llm_calls_first_run",
        "llm_calls",
        ["owner_id"],
        postgresql_where=sa.text("first_run"),
    )


def downgrade() -> None:
    # A run held by the budget is queued again with no task: it counts as stuck, so it is
    # replaced once it has been for an hour
    for table in RUN_TABLES:
        op.execute(
            f"UPDATE {table} SET wait_id = NULL,"
            " status = CASE status WHEN 'waiting' THEN 'queued' ELSE status END"
            " WHERE wait_id IN (SELECT id FROM waits WHERE reason = 'first_run_budget')"
        )
    op.execute("DELETE FROM waits WHERE reason = 'first_run_budget'")
    op.drop_index("ix_llm_calls_first_run", table_name="llm_calls")
    op.drop_table("first_run_budgets")
