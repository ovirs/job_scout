"""lowercase the Ashby boards already stored: Ashby ignores case in a board's name

The registry now reads an Ashby board in lowercase, so a board stored with capitals would no
longer be found: its Watchlist entry and its Leads would be added a second time, and its next
pull would store all its Job Postings again. The upgrade lowercases the board on all three.
The company names and URLs keep their capitals.

Rows that differ only in case are one board stored twice. The upgrade refuses to run while
there are any, naming them, rather than choose which to keep.

Revision ID: 0037
Revises: 0036
Create Date: 2026-12-24 01:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0037"
down_revision: str | None = "0036"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# What holds an Ashby board: the rows as the user knows them, their table, the column with
# the board, and the other columns that, with the ATS and the board, tell its rows apart
STORED_BOARDS = (
    ("Watchlist entries", "watchlist_entries", "ats_board", "owner_id"),
    ("Leads", "leads", "company_slug", "owner_id, posting_id"),
    ("Job Postings", "job_postings", "ats_board", "ats_posting_id"),
)


def upgrade() -> None:
    twice = [
        f"{rows} {', '.join(names)}"
        for rows, table, board, others in STORED_BOARDS
        if (names := _differing_only_in_case(table, board, others))
    ]
    if twice:
        raise RuntimeError(
            "Ashby ignores case in board names, so these rows, given by id and board, are the"
            f" same ones stored twice: {'; '.join(twice)}. Nothing was changed. Keep one of"
            " each in the database, then migrate again."
        )
    for _, table, board, _ in STORED_BOARDS:
        op.execute(
            f"UPDATE {table} SET {board} = lower({board})"
            f" WHERE ats = 'ashby' AND {board} <> lower({board})"
        )


def _differing_only_in_case(table: str, board: str, others: str) -> list[str]:
    """The table's Ashby rows that would be the same once lowercased, those of one board next
    to each other: each its id and its board."""
    found = op.get_bind().execute(
        sa.text(
            f"SELECT id, {board} FROM (SELECT id, {board}, min(id) OVER same AS first_id,"
            f" count(*) OVER same AS times FROM {table} WHERE ats = 'ashby'"
            f" WINDOW same AS (PARTITION BY lower({board}), {others})) AS stored"
            " WHERE times > 1 ORDER BY first_id, id"
        )
    )
    return [f"{row_id} ({name})" for row_id, name in found]


def downgrade() -> None:
    # The capitals are not kept, and Ashby finds a board without them
    pass
