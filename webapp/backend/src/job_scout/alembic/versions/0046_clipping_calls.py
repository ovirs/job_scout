"""The Clipping an LLM call read, so that the Manual Entry it became can count the call. A past
call gets the only Clipping that could have made it, and none when several could.

Revision ID: 0046
Revises: 0045
Create Date: 2026-12-28 15:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0046"
down_revision: str | None = "0045"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("llm_calls", sa.Column("clipping_id", sa.Integer(), nullable=True))
    # A Clipping's calls were sent between when it was pasted, not when it was last queued,
    # which a retry overwrites, and when it was read, if it was yet
    op.execute(
        """
        UPDATE llm_calls AS call SET clipping_id = matched.clipping_id
        FROM (
          SELECT read.id AS call_id, min(clipping.id) AS clipping_id
          FROM llm_calls AS read
          JOIN clippings AS clipping
            ON clipping.owner_id = read.owner_id
            AND read.called_at >= clipping.created_at
            AND (clipping.finished_at IS NULL OR read.called_at <= clipping.finished_at)
          WHERE read.step = 'extraction' AND read.job_posting_id IS NULL
          GROUP BY read.id
          HAVING count(*) = 1
        ) AS matched
        WHERE call.id = matched.call_id
        """
    )
    op.create_index(op.f("ix_llm_calls_clipping_id"), "llm_calls", ["clipping_id"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_llm_calls_clipping_id"), table_name="llm_calls")
    op.drop_column("llm_calls", "clipping_id")
