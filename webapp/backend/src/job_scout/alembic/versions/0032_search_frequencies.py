"""Search frequencies: how often Discovery searches for each Target Title (in place of its
"search for this" switch), on each ATS and through each Search Provider; and when each First
Run began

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

# Each known ATS's search hosts as the registry had them at this revision, for the First Runs
# begun before it
_SEARCH_HOSTS = {
    "greenhouse": ("job-boards.greenhouse.io", "boards.greenhouse.io"),
    "ashby": ("jobs.ashbyhq.com",),
    "lever": ("jobs.lever.co",),
    "workday": ("myworkdayjobs.com",),
    "icims": ("icims.com",),
    "workable": ("apply.workable.com",),
    "rippling": ("ats.rippling.com",),
    "smartrecruiters": ("jobs.smartrecruiters.com",),
}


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
    # A First Run begun before this began with the earliest run recorded on its ATS's hosts:
    # every run so far counts toward ending it, as each day's did
    op.add_column("first_runs", sa.Column("began_at", sa.DateTime(timezone=True), nullable=True))
    pairs = [(ats, host) for ats, each in _SEARCH_HOSTS.items() for host in each]
    values = ", ".join(f"('{ats}', '{host}')" for ats, host in pairs)
    op.execute(
        f"""
        UPDATE first_runs AS f SET began_at = COALESCE(
            (
                SELECT min(r.ran_at)
                FROM search_runs AS r
                JOIN (VALUES {values}) AS h (ats, host) ON h.host = r.host
                WHERE r.owner_id = f.owner_id AND h.ats = f.ats
            ),
            now()
        )
        """
    )
    op.alter_column("first_runs", "began_at", nullable=False)


def downgrade() -> None:
    op.drop_column("first_runs", "began_at")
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
