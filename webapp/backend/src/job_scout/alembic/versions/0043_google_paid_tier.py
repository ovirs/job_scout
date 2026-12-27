"""Whether a Google key is on Google's paid tier: every key starts on the free one

Revision ID: 0043
Revises: 0042
Create Date: 2026-12-27 12:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0043"
down_revision: str | None = "0042"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "provider_keys",
        sa.Column("paid_tier", sa.Boolean(), server_default=sa.false(), nullable=False),
    )


def downgrade() -> None:
    op.drop_column("provider_keys", "paid_tier")
