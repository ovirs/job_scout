"""Each Watchlist company's logo, and when it was last looked for: with no row, a company was
never checked, so the first run of the ETL after this checks every one

Revision ID: 0044
Revises: 0043
Create Date: 2026-12-27 18:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0044"
down_revision: str | None = "0043"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "watchlist_logos",
        sa.Column("watchlist_entry_id", sa.Integer(), nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("image", sa.LargeBinary(), nullable=True),
        sa.Column("content_type", sa.String(), nullable=True),
        sa.Column("version", sa.String(), nullable=True),
        sa.CheckConstraint(
            "(image IS NULL) = (content_type IS NULL) AND (image IS NULL) = (version IS NULL)",
            name="logo_complete",
        ),
        sa.ForeignKeyConstraint(["watchlist_entry_id"], ["watchlist_entries.id"]),
        sa.PrimaryKeyConstraint("watchlist_entry_id"),
    )


def downgrade() -> None:
    op.drop_table("watchlist_logos")
