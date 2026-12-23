"""Monthly Caps on the Search Providers: each owner's cap per Search Provider, the key checks
that count toward it, and the Search Runs handed out to the ETL, each holding its pages of the
cap until it is reported

Revision ID: 0034
Revises: 0033
Create Date: 2026-12-23 20:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0034"
down_revision: str | None = "0033"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "search_provider_caps",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("search_provider", sa.String(), nullable=False),
        sa.Column("monthly_cap", sa.Integer(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("owner_id", "search_provider"),
    )
    op.create_index(op.f("ix_search_provider_caps_owner_id"), "search_provider_caps", ["owner_id"])
    op.create_table(
        "search_key_checks",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("search_provider", sa.String(), nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_search_key_checks_owner_id"), "search_key_checks", ["owner_id"])
    op.create_table(
        "search_run_leases",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("batch_id", sa.String(), nullable=False),
        sa.Column("search_id", sa.Integer(), nullable=False),
        sa.Column("host", sa.String(), nullable=False),
        sa.Column("search_provider", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("max_requests", sa.Integer(), nullable=False),
        sa.Column("handed_out_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("run_id", sa.String(), nullable=True),
        sa.ForeignKeyConstraint(["search_id"], ["searches.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("owner_id", "run_id"),
    )
    op.create_index(op.f("ix_search_run_leases_owner_id"), "search_run_leases", ["owner_id"])
    op.create_index(
        "ix_search_run_leases_open",
        "search_run_leases",
        ["owner_id", "search_id", "host", "search_provider"],
        postgresql_where=sa.text("run_id IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_search_run_leases_open", table_name="search_run_leases")
    op.drop_index(op.f("ix_search_run_leases_owner_id"), table_name="search_run_leases")
    op.drop_table("search_run_leases")
    op.drop_index(op.f("ix_search_key_checks_owner_id"), table_name="search_key_checks")
    op.drop_table("search_key_checks")
    op.drop_index(op.f("ix_search_provider_caps_owner_id"), table_name="search_provider_caps")
    op.drop_table("search_provider_caps")
