"""Fresh Runs and Full Sweeps: each Search Run's freshness filter, and how the owner wants
Discovery to run on each Search Provider (the most pages a run reads, and on Serper the
freshness filter of its Fresh Runs and how often a Full Sweep runs)

Revision ID: 0033
Revises: 0032
Create Date: 2026-12-23 18:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0033"
down_revision: str | None = "0032"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Every run recorded so far was a Full Sweep, with no filter
    op.add_column(
        "search_runs",
        sa.Column("freshness", sa.String(), server_default="none", nullable=False),
    )
    op.create_table(
        "search_provider_options",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("search_provider", sa.String(), nullable=False),
        sa.Column("pages", sa.Integer(), nullable=True),
        sa.Column("freshness", sa.String(), nullable=True),
        sa.Column("full_sweep", sa.String(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("owner_id", "search_provider"),
    )
    op.create_index(
        op.f("ix_search_provider_options_owner_id"),
        "search_provider_options",
        ["owner_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_search_provider_options_owner_id"), table_name="search_provider_options")
    op.drop_table("search_provider_options")
    op.drop_column("search_runs", "freshness")
