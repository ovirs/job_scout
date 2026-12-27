"""The switch of each automatic stage, where the owner set it: every stage starts switched on

Revision ID: 0042
Revises: 0041
Create Date: 2026-12-26 12:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0042"
down_revision: str | None = "0041"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "stage_switches",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("stage", sa.String(), nullable=False),
        sa.Column("switched_on", sa.Boolean(), nullable=False),
        sa.Column("switched_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("owner_id", "stage"),
    )
    op.create_index("ix_stage_switches_owner_id", "stage_switches", ["owner_id"])


def downgrade() -> None:
    op.drop_index("ix_stage_switches_owner_id", table_name="stage_switches")
    op.drop_table("stage_switches")
