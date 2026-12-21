"""Automatic runs: which LLM runs the app started by itself

Revision ID: 0026
Revises: 0025
Create Date: 2026-12-21 21:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0026"
down_revision: str | None = "0025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

RUN_TABLES = [
    "clippings",
    "evaluations",
    "cover_letter_generations",
    "location_search_words_runs",
]


def upgrade() -> None:
    # Every run stored so far was the user's doing
    for table in RUN_TABLES:
        op.add_column(
            table, sa.Column("automatic", sa.Boolean(), server_default=sa.false(), nullable=False)
        )


def downgrade() -> None:
    for table in RUN_TABLES:
        op.drop_column(table, "automatic")
