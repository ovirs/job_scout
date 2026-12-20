"""Procrastinate's queue schema, upgraded from 3.10.0 to 3.12.0

Applies Procrastinate's SQL migrations from 03.11.00_01 to 03.12.00_51, vendored in
procrastinate_3_12_0/, in order: 3.12.0 queues jobs with a lock_mode. The next upgrade
of Procrastinate applies, in a new revision, its migrations newer than 03.12.00_51.

The two CONCURRENTLY steps commit the steps before them first, so if one fails, the
database keeps those while it stays at revision 0022, and migrating again fails at
CREATE TYPE. To recover, drop the invalid index if 03.12.00_03 failed (as that file
says), run by hand the steps from the one that failed onwards, then
`alembic stamp 0023`.

The downgrade restores Procrastinate 3.10.0's schema (downgrade.sql, written for this
revision), and refuses to run while a job's lock_mode is not the default, 'ordered':
3.10 has no lock_mode, so dropping it would lose it.

Revision ID: 0023
Revises: 0022
Create Date: 2026-12-20 12:00:00.000000
"""

from collections.abc import Sequence
from pathlib import Path

import sqlalchemy as sa
from alembic import op

revision: str = "0023"
down_revision: str | None = "0022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

MIGRATIONS = Path(__file__).with_name("procrastinate_3_12_0")

# Procrastinate's migrations in the order it applies them: the pre-migrations, then the
# post-migrations. Those building or dropping an index CONCURRENTLY cannot run in a
# transaction.
STEPS = [
    ("03.11.00_01_pre_fetch_job_skip_null_lock.sql", False),
    ("03.12.00_01_pre_add_lock_mode.sql", False),
    ("03.12.00_02_pre_retry_job_fail_on_queueing_lock_conflict.sql", False),
    ("03.12.00_03_pre_add_todo_doing_lock_index.sql", True),
    ("03.12.00_50_post_add_lock_mode.sql", False),
    ("03.12.00_51_post_drop_id_lock_index.sql", True),
]


def upgrade() -> None:
    for name, concurrently in STEPS:
        sql = (MIGRATIONS / name).read_text(encoding="utf-8")
        if concurrently:
            with op.get_context().autocommit_block():
                op.execute(sql)
        else:
            op.execute(sql)


def downgrade() -> None:
    not_ordered = (
        op.get_bind()
        .execute(
            sa.text("SELECT id FROM procrastinate_jobs WHERE lock_mode <> 'ordered' ORDER BY id")
        )
        .scalars()
        .all()
    )
    if not_ordered:
        raise RuntimeError(
            "These Procrastinate jobs have a lock_mode other than 'ordered', which"
            f" Procrastinate 3.10 has no column for: {not_ordered}. Finish or delete them,"
            " then downgrade again."
        )
    op.execute((MIGRATIONS / "downgrade.sql").read_text(encoding="utf-8"))
