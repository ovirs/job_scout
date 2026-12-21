"""Search Runs, the First Run of each ATS, and which of both a Watchlist entry was found in

Revision ID: 0026
Revises: 0025
Create Date: 2026-12-21 18:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0026"
down_revision: str | None = "0025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "search_runs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.String(), nullable=False),
        sa.Column("search_id", sa.Integer(), nullable=False),
        sa.Column("host", sa.String(), nullable=False),
        sa.Column("search_provider", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column(
            "ran_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column("requests", sa.Integer(), nullable=False),
        sa.Column("results", sa.Integer(), nullable=True),
        sa.Column("companies_added", sa.Integer(), nullable=False),
        sa.Column("companies_over_limit", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("error", sa.String(), nullable=True),
        sa.ForeignKeyConstraint(["search_id"], ["searches.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("owner_id", "run_id"),
    )
    op.create_index(op.f("ix_search_runs_owner_id"), "search_runs", ["owner_id"], unique=False)
    op.create_index(op.f("ix_search_runs_search_id"), "search_runs", ["search_id"], unique=False)
    op.create_table(
        "first_runs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("ats", sa.String(), nullable=False),
        sa.Column("ended_on", sa.Date(), nullable=True),
        sa.Column("left_out_on", sa.Date(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("owner_id", "ats"),
    )
    op.create_index(op.f("ix_first_runs_owner_id"), "first_runs", ["owner_id"], unique=False)
    op.add_column(
        "watchlist_entries",
        sa.Column("discovered_by_search_run_id", sa.Integer(), nullable=True),
    )
    op.add_column(
        "watchlist_entries",
        sa.Column("in_first_run", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.create_foreign_key(
        op.f("watchlist_entries_discovered_by_search_run_id_fkey"),
        "watchlist_entries",
        "search_runs",
        ["discovered_by_search_run_id"],
        ["id"],
    )
    op.create_index(
        op.f("ix_watchlist_entries_discovered_by_search_run_id"),
        "watchlist_entries",
        ["discovered_by_search_run_id"],
        unique=False,
    )
    # No First Run has ended yet, since none ends before its runs are recorded: every company
    # Discovery has found so far belongs to its ATS's
    op.execute("UPDATE watchlist_entries SET in_first_run = true WHERE origin = 'discovery'")


def downgrade() -> None:
    op.drop_index(
        op.f("ix_watchlist_entries_discovered_by_search_run_id"), table_name="watchlist_entries"
    )
    op.drop_constraint(
        op.f("watchlist_entries_discovered_by_search_run_id_fkey"),
        "watchlist_entries",
        type_="foreignkey",
    )
    op.drop_column("watchlist_entries", "in_first_run")
    op.drop_column("watchlist_entries", "discovered_by_search_run_id")
    op.drop_index(op.f("ix_first_runs_owner_id"), table_name="first_runs")
    op.drop_table("first_runs")
    op.drop_index(op.f("ix_search_runs_search_id"), table_name="search_runs")
    op.drop_index(op.f("ix_search_runs_owner_id"), table_name="search_runs")
    op.drop_table("search_runs")
