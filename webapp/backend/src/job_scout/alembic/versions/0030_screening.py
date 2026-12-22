"""Screening: each Screening run of a Pipeline posting, the posting's latest Screening and
what it read, and the model Screening calls

Revision ID: 0030
Revises: 0029
Create Date: 2026-12-22 15:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0030"
down_revision: str | None = "0029"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "screening_runs",
        sa.Column("job_posting_id", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("content_hash", sa.String(), nullable=False),
        sa.Column("screening_rules_version_id", sa.Integer(), nullable=False),
        sa.Column("rules_hash", sa.String(), nullable=False),
        sa.Column("screening_scores", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("screened_in", sa.Boolean(), nullable=True),
        sa.Column("matched_target_title", sa.String(), nullable=True),
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("automatic", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("wait_id", sa.Integer(), nullable=True),
        sa.Column(
            "queued_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("requested_provider", sa.String(), nullable=True),
        sa.Column("requested_model", sa.String(), nullable=True),
        sa.Column("requested_effort", sa.String(), nullable=True),
        sa.Column("provider", sa.String(), nullable=True),
        sa.Column("model", sa.String(), nullable=True),
        sa.Column("prompt_version", sa.String(), nullable=True),
        sa.Column("failure_kind", sa.String(), nullable=True),
        sa.Column("failure_reason", sa.String(), nullable=True),
        sa.CheckConstraint(
            "(failure_kind IS NULL) = (failure_reason IS NULL)", name="failure_complete"
        ),
        sa.ForeignKeyConstraint(["job_posting_id"], ["job_postings.id"]),
        sa.ForeignKeyConstraint(["screening_rules_version_id"], ["screening_rules_versions.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    for column in ("job_posting_id", "owner_id", "wait_id"):
        op.create_index(
            op.f(f"ix_screening_runs_{column}"), "screening_runs", [column], unique=False
        )

    op.add_column("job_postings", sa.Column("matched_target_title", sa.String(), nullable=True))
    op.add_column(
        "job_postings", sa.Column("screening_rules_version_id", sa.Integer(), nullable=True)
    )
    op.add_column("job_postings", sa.Column("screened_content_hash", sa.String(), nullable=True))
    op.add_column("job_postings", sa.Column("screened_rules_hash", sa.String(), nullable=True))
    op.create_foreign_key(
        op.f("job_postings_screening_rules_version_id_fkey"),
        "job_postings",
        "screening_rules_versions",
        ["screening_rules_version_id"],
        ["id"],
    )

    op.create_table(
        "screening_models",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("model", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("owner_id"),
    )


def downgrade() -> None:
    op.drop_table("screening_models")
    op.drop_constraint(
        op.f("job_postings_screening_rules_version_id_fkey"), "job_postings", type_="foreignkey"
    )
    for column in (
        "screened_rules_hash",
        "screened_content_hash",
        "screening_rules_version_id",
        "matched_target_title",
    ):
        op.drop_column("job_postings", column)
    op.drop_table("screening_runs")
