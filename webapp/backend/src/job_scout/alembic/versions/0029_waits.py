"""Waits: why automatic work waits instead of calling a Provider, and the wait that holds each
waiting LLM run

Revision ID: 0029
Revises: 0028
Create Date: 2026-12-22 12:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0029"
down_revision: str | None = "0028"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

RUN_TABLES = (
    "clippings",
    "evaluations",
    "cover_letter_generations",
    "location_search_words_runs",
)


def upgrade() -> None:
    op.create_table(
        "waits",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("reason", sa.String(), nullable=False),
        sa.Column("provider", sa.String(), nullable=True),
        sa.Column("detail", sa.String(), nullable=True),
        sa.Column("since", sa.DateTime(timezone=True), nullable=False),
        sa.Column("refused_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_try_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("owner_id", "reason", "provider", postgresql_nulls_not_distinct=True),
    )
    op.create_index(op.f("ix_waits_owner_id"), "waits", ["owner_id"], unique=False)
    # No run waits yet: every one stored so far is on the queue, or ended
    for table in RUN_TABLES:
        op.add_column(table, sa.Column("wait_id", sa.Integer(), nullable=True))
        op.create_index(op.f(f"ix_{table}_wait_id"), table, ["wait_id"], unique=False)


def downgrade() -> None:
    # A run held when the waits go is queued again with no task: it counts as stuck, so the
    # user can retry it
    for table in RUN_TABLES:
        op.execute(f"UPDATE {table} SET status = 'queued' WHERE status = 'waiting'")
        op.drop_index(op.f(f"ix_{table}_wait_id"), table_name=table)
        op.drop_column(table, "wait_id")
    op.drop_index(op.f("ix_waits_owner_id"), table_name="waits")
    op.drop_table("waits")
