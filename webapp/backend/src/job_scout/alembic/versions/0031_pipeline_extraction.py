"""Pipeline Extraction: each extraction run of a Pipeline posting that screened in, and the
version of the posting's text each run and Evaluation read

Revision ID: 0031
Revises: 0030
Create Date: 2026-12-23 10:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0031"
down_revision: str | None = "0030"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "pipeline_extractions",
        sa.Column("job_posting_id", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("content_hash", sa.String(), nullable=False),
        sa.Column("content_version", sa.Integer(), nullable=False),
        sa.Column("extracted_fields", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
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
        sa.PrimaryKeyConstraint("id"),
    )
    for column in ("job_posting_id", "owner_id", "wait_id"):
        op.create_index(
            op.f(f"ix_pipeline_extractions_{column}"),
            "pipeline_extractions",
            [column],
            unique=False,
        )
    op.add_column(
        "job_postings",
        sa.Column("content_version", sa.Integer(), server_default=sa.text("0"), nullable=False),
    )
    op.add_column("evaluations", sa.Column("content_version", sa.Integer(), nullable=True))
    op.add_column(
        "evaluations",
        sa.Column(
            "for_screened_text", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
    )
    # Every text so far is its posting's first version, and each Evaluation that read one
    # read that; one yet to read it (queued, with no text recorded) reads it as it starts
    op.execute("UPDATE evaluations SET content_version = 0 WHERE content_hash IS NOT NULL")


def downgrade() -> None:
    op.drop_column("evaluations", "for_screened_text")
    op.drop_column("evaluations", "content_version")
    op.drop_column("job_postings", "content_version")
    op.drop_table("pipeline_extractions")
