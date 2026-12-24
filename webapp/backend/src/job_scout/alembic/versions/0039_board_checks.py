"""Discovery's rejection gate: what it decided on each Watchlist entry's board, whether the
user asked for the company by themselves, the runs that check a board, and the entry a board
check's call was about

A company Discovery found and whose postings are stored already is never checked; one not
pulled yet is checked on its first pull.

Revision ID: 0039
Revises: 0038
Create Date: 2026-12-24 08:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0039"
down_revision: str | None = "0038"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "watchlist_entries",
        sa.Column("board_decision", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.add_column(
        "watchlist_entries",
        sa.Column("gate_waived", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.add_column(
        "watchlist_entries", sa.Column("last_unchecked_pull_id", sa.String(), nullable=True)
    )
    op.add_column("watchlist_entries", sa.Column("last_board_pull_id", sa.String(), nullable=True))
    op.add_column("llm_calls", sa.Column("watchlist_entry_id", sa.Integer(), nullable=True))
    op.create_table(
        "board_check_runs",
        sa.Column("watchlist_entry_id", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("pull_id", sa.String(), nullable=False),
        sa.Column("summary", sa.String(), nullable=True),
        sa.Column("aggregator_threshold", sa.Float(), nullable=False),
        sa.Column("it_services_threshold", sa.Float(), nullable=False),
        sa.Column("in_first_run", sa.Boolean(), nullable=False),
        sa.Column("wanted_until", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("automatic", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("wait_id", sa.Integer(), nullable=True),
        sa.Column(
            "queued_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("requested_provider", sa.String(), nullable=True),
        sa.Column("requested_model", sa.String(), nullable=True),
        sa.Column("requested_effort", sa.String(), nullable=True),
        sa.Column("provider", sa.String(), nullable=True),
        sa.Column("model", sa.String(), nullable=True),
        sa.Column("prompt_version", sa.String(), nullable=True),
        sa.Column("failure_kind", sa.String(), nullable=True),
        sa.Column("failure_reason", sa.String(), nullable=True),
        sa.CheckConstraint(
            "(failure_kind IS NULL) = (failure_reason IS NULL)", name="failure_complete"
        ),
        sa.ForeignKeyConstraint(["watchlist_entry_id"], ["watchlist_entries.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    for column in ("watchlist_entry_id", "owner_id", "wait_id"):
        op.create_index(
            op.f(f"ix_board_check_runs_{column}"), "board_check_runs", [column], unique=False
        )


def downgrade() -> None:
    op.drop_table("board_check_runs")
    op.drop_column("llm_calls", "watchlist_entry_id")
    op.drop_column("watchlist_entries", "last_board_pull_id")
    op.drop_column("watchlist_entries", "last_unchecked_pull_id")
    op.drop_column("watchlist_entries", "gate_waived")
    op.drop_column("watchlist_entries", "board_decision")
