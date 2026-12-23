"""Search frequencies: how often Discovery searches for each Target Title (in place of its
"search for this" switch), on each ATS and through each Search Provider; and whether each
Search Run's ATS was supported

Revision ID: 0032
Revises: 0031
Create Date: 2026-12-23 14:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0032"
down_revision: str | None = "0031"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "target_titles",
        sa.Column("frequency", sa.String(), server_default="daily", nullable=False),
    )
    # Each title's switch as the latest version holding it has it: on searches daily, off
    # stays off
    op.execute(
        """
        UPDATE target_titles AS t SET frequency = 'off'
        FROM (
            SELECT DISTINCT ON (st.target_title_id) st.target_title_id, st.search
            FROM screening_rules_titles AS st
            JOIN screening_rules_versions AS v ON v.id = st.version_id
            ORDER BY st.target_title_id, v.number DESC
        ) AS latest
        WHERE latest.target_title_id = t.id AND NOT latest.search
        """
    )
    op.drop_column("screening_rules_titles", "search")
    # Only titles searched for made Searches, and they searched daily
    op.add_column(
        "searches",
        sa.Column("frequency", sa.String(), server_default="daily", nullable=False),
    )
    op.create_table(
        "ats_frequencies",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("ats", sa.String(), nullable=False),
        sa.Column("frequency", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("owner_id", "ats"),
    )
    op.create_index(
        op.f("ix_ats_frequencies_owner_id"), "ats_frequencies", ["owner_id"], unique=False
    )
    op.create_table(
        "search_provider_frequencies",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("search_provider", sa.String(), nullable=False),
        sa.Column("frequency", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("owner_id", "search_provider"),
    )
    op.create_index(
        op.f("ix_search_provider_frequencies_owner_id"),
        "search_provider_frequencies",
        ["owner_id"],
        unique=False,
    )
    # Runs recorded so far were on supported ATSs only: Discovery searched no other
    op.add_column(
        "search_runs",
        sa.Column("ats_supported", sa.Boolean(), server_default=sa.true(), nullable=False),
    )


def downgrade() -> None:
    op.drop_column("search_runs", "ats_supported")
    op.drop_index(
        op.f("ix_search_provider_frequencies_owner_id"), table_name="search_provider_frequencies"
    )
    op.drop_table("search_provider_frequencies")
    op.drop_index(op.f("ix_ats_frequencies_owner_id"), table_name="ats_frequencies")
    op.drop_table("ats_frequencies")
    op.drop_column("searches", "frequency")
    # Every version takes its title's frequency as its switch: on unless it is off
    op.add_column(
        "screening_rules_titles",
        sa.Column("search", sa.Boolean(), server_default=sa.true(), nullable=False),
    )
    op.execute(
        """
        UPDATE screening_rules_titles AS st SET search = (t.frequency <> 'off')
        FROM target_titles AS t
        WHERE t.id = st.target_title_id
        """
    )
    op.alter_column("screening_rules_titles", "search", server_default=None)
    op.drop_column("target_titles", "frequency")
