"""Discovery's results: the Search that found a Watchlist entry, Leads, and the limit on
companies a day's run adds

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-20 10:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0022"
down_revision: str | None = "0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "watchlist_entries", sa.Column("discovered_by_search_id", sa.Integer(), nullable=True)
    )
    op.add_column(
        "watchlist_entries",
        sa.Column("discovered_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_foreign_key(
        op.f("watchlist_entries_discovered_by_search_id_fkey"),
        "watchlist_entries",
        "searches",
        ["discovered_by_search_id"],
        ["id"],
    )
    op.create_index(
        op.f("ix_watchlist_entries_discovered_by_search_id"),
        "watchlist_entries",
        ["discovered_by_search_id"],
        unique=False,
    )
    op.create_table(
        "leads",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("ats", sa.String(), nullable=False),
        sa.Column("company_slug", sa.String(), nullable=False),
        sa.Column("company_name", sa.String(), nullable=False),
        sa.Column("posting_id", sa.String(), nullable=False),
        sa.Column("url", sa.String(), nullable=False),
        sa.Column("title", sa.String(), nullable=True),
        sa.Column("search_id", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column(
            "first_seen_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["search_id"], ["searches.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("owner_id", "ats", "company_slug", "posting_id"),
    )
    op.create_index(op.f("ix_leads_owner_id"), "leads", ["owner_id"], unique=False)
    op.create_index(op.f("ix_leads_search_id"), "leads", ["search_id"], unique=False)
    op.create_table(
        "discovery_options",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("limit_companies_per_run", sa.Integer(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("owner_id"),
    )


def downgrade() -> None:
    op.drop_table("discovery_options")
    op.drop_index(op.f("ix_leads_search_id"), table_name="leads")
    op.drop_index(op.f("ix_leads_owner_id"), table_name="leads")
    op.drop_table("leads")
    op.drop_index(
        op.f("ix_watchlist_entries_discovered_by_search_id"), table_name="watchlist_entries"
    )
    op.drop_constraint(
        op.f("watchlist_entries_discovered_by_search_id_fkey"),
        "watchlist_entries",
        type_="foreignkey",
    )
    op.drop_column("watchlist_entries", "discovered_at")
    op.drop_column("watchlist_entries", "discovered_by_search_id")
