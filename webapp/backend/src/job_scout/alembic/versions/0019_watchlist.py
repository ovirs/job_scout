"""the Watchlist, and the ETL's adapter report

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-19 10:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0019"
down_revision: str | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "adapter_reports",
        sa.Column("id", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("adapters", sa.ARRAY(sa.String()), nullable=False),
        sa.Column("reported_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("id = 1", name="single_report"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "watchlist_entries",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("ats", sa.String(), nullable=False),
        sa.Column("ats_board", sa.String(), nullable=False),
        sa.Column("company_name", sa.String(), nullable=False),
        sa.Column("user_renamed", sa.Boolean(), nullable=False),
        sa.Column("origin", sa.String(), nullable=False),
        sa.Column(
            "added_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("verified", sa.Boolean(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("owner_id", "ats", "ats_board"),
    )
    op.create_index(
        op.f("ix_watchlist_entries_owner_id"), "watchlist_entries", ["owner_id"], unique=False
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_watchlist_entries_owner_id"), table_name="watchlist_entries")
    op.drop_table("watchlist_entries")
    op.drop_table("adapter_reports")
