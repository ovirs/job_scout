"""LLM calls: every call a Provider answered, with the tokens it used; and which Job
Postings a First Run company's first pull brought in

Revision ID: 0028
Revises: 0027
Create Date: 2026-12-22 09:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0028"
down_revision: str | None = "0027"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "llm_calls",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("provider", sa.String(), nullable=False),
        sa.Column("model", sa.String(), nullable=False),
        sa.Column("effort", sa.String(), nullable=True),
        sa.Column("step", sa.String(), nullable=False),
        sa.Column("called_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("outcome", sa.String(), nullable=False),
        sa.Column("job_posting_id", sa.Integer(), nullable=True),
        sa.Column("automatic", sa.Boolean(), nullable=False),
        sa.Column("first_run", sa.Boolean(), nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=False),
        sa.Column("cache_read_tokens", sa.Integer(), nullable=False),
        sa.Column("cache_write_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_llm_calls_owner_id_called_at", "llm_calls", ["owner_id", "called_at"], unique=False
    )
    op.create_index(
        op.f("ix_llm_calls_job_posting_id"), "llm_calls", ["job_posting_id"], unique=False
    )

    op.add_column(
        "job_postings",
        sa.Column("in_first_run", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    # A pull stores all its new postings at one time, so a board's first pull brought in
    # those first seen at the board's earliest time. A First Run company whose first pull
    # found an empty board had no posting in it, but is counted from its next one: the
    # nearest the stored data allows.
    op.execute(
        """
        UPDATE job_postings AS posting SET in_first_run = true
        FROM watchlist_entries AS entry
        WHERE entry.in_first_run
          AND entry.owner_id = posting.owner_id
          AND entry.ats = posting.ats
          AND entry.ats_board = posting.ats_board
          AND posting.created_at = (
            SELECT min(earliest.created_at) FROM job_postings AS earliest
            WHERE earliest.owner_id = posting.owner_id
              AND earliest.ats = posting.ats
              AND earliest.ats_board = posting.ats_board
          )
        """
    )


def downgrade() -> None:
    op.drop_column("job_postings", "in_first_run")
    op.drop_index(op.f("ix_llm_calls_job_posting_id"), table_name="llm_calls")
    op.drop_index("ix_llm_calls_owner_id_called_at", table_name="llm_calls")
    op.drop_table("llm_calls")
