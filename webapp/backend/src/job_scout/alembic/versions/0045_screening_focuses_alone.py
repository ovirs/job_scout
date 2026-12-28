"""Whether a Screening run asked the Focuses alone, on an earlier run's title and location
scores. Null on the runs so far, which do not say.

Revision ID: 0045
Revises: 0044
Create Date: 2026-12-28 12:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0045"
down_revision: str | None = "0044"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("screening_runs", sa.Column("focuses_alone", sa.Boolean(), nullable=True))


def downgrade() -> None:
    op.drop_column("screening_runs", "focuses_alone")
