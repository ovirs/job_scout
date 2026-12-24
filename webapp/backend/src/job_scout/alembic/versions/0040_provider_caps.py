"""Monthly Caps on the LLM Providers: each owner's cap per Provider, in dollars, where they
chose one

Revision ID: 0040
Revises: 0039
Create Date: 2026-12-24 12:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0040"
down_revision: str | None = "0039"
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
        "provider_caps",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("provider", sa.String(), nullable=False),
        sa.Column("monthly_cap", sa.Numeric(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("owner_id", "provider"),
    )
    op.create_index(op.f("ix_provider_caps_owner_id"), "provider_caps", ["owner_id"])


def downgrade() -> None:
    # A run held by a cap is queued again with no task: it counts as stuck, so it is replaced
    # once it has been for an hour
    for table in RUN_TABLES:
        op.execute(
            f"UPDATE {table} SET wait_id = NULL,"
            " status = CASE status WHEN 'waiting' THEN 'queued' ELSE status END"
            " WHERE wait_id IN (SELECT id FROM waits WHERE reason = 'monthly_cap')"
        )
    op.execute("DELETE FROM waits WHERE reason = 'monthly_cap'")
    op.drop_index(op.f("ix_provider_caps_owner_id"), table_name="provider_caps")
    op.drop_table("provider_caps")
