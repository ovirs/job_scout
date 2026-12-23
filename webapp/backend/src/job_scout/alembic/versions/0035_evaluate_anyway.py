"""Evaluate anyway: whether the user asked to evaluate a Pipeline posting whatever its
Screening

Revision ID: 0035
Revises: 0034
Create Date: 2026-12-23 22:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0035"
down_revision: str | None = "0034"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "job_postings",
        sa.Column("evaluate_anyway", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )


def downgrade() -> None:
    op.drop_column("job_postings", "evaluate_anyway")
