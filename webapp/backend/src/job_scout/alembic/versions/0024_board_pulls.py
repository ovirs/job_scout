"""Board pulls: how each Watchlist entry's last pull went and its counts toward the lifecycle
rules, and when the ATS published a Job Posting

Revision ID: 0024
Revises: 0023
Create Date: 2026-12-21 12:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0024"
down_revision: str | None = "0023"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "job_postings", sa.Column("ats_published_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "watchlist_entries",
        sa.Column("last_pull_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column("watchlist_entries", sa.Column("last_pull_status", sa.String(), nullable=True))
    op.add_column("watchlist_entries", sa.Column("last_pull_error", sa.String(), nullable=True))
    op.add_column(
        "watchlist_entries",
        sa.Column("consecutive_failures", sa.Integer(), server_default="0", nullable=False),
    )
    op.add_column(
        "watchlist_entries",
        sa.Column("last_failed_pull_id", sa.String(), nullable=True),
    )
    op.add_column(
        "watchlist_entries",
        sa.Column("consecutive_empty_snapshots", sa.Integer(), server_default="0", nullable=False),
    )
    op.add_column(
        "watchlist_entries",
        sa.Column("last_snapshot_pull_id", sa.String(), nullable=True),
    )

    op.add_column(
        "watchlist_entries", sa.Column("last_rate_limited_pull_id", sa.String(), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("watchlist_entries", "last_rate_limited_pull_id")
    op.drop_column("watchlist_entries", "last_snapshot_pull_id")
    op.drop_column("watchlist_entries", "consecutive_empty_snapshots")
    op.drop_column("watchlist_entries", "last_failed_pull_id")
    op.drop_column("watchlist_entries", "consecutive_failures")
    op.drop_column("watchlist_entries", "last_pull_error")
    op.drop_column("watchlist_entries", "last_pull_status")
    op.drop_column("watchlist_entries", "last_pull_at")
    op.drop_column("job_postings", "ats_published_at")
