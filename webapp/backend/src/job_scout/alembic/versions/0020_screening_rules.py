"""Screening Rules, versioned as one set, and the LLM step that writes a location's search words

The new step takes, for each owner who chose one, their default for reading a Clipping, so
an app already set up stays set up.

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-19 15:30:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0020"
down_revision: str | None = "0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "acceptable_locations",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_acceptable_locations_owner_id"), "acceptable_locations", ["owner_id"], unique=False
    )
    op.create_table(
        "screening_rules_versions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("owner_id", "number"),
    )
    op.create_index(
        op.f("ix_screening_rules_versions_owner_id"),
        "screening_rules_versions",
        ["owner_id"],
        unique=False,
    )
    op.create_table(
        "target_titles",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_target_titles_owner_id"), "target_titles", ["owner_id"], unique=False)
    op.create_table(
        "location_search_words_runs",
        sa.Column("acceptable_location_id", sa.Integer(), nullable=False),
        sa.Column("location", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("search_words", sa.ARRAY(sa.String()), nullable=True),
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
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
        sa.ForeignKeyConstraint(
            ["acceptable_location_id"],
            ["acceptable_locations.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_location_search_words_runs_acceptable_location_id"),
        "location_search_words_runs",
        ["acceptable_location_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_location_search_words_runs_owner_id"),
        "location_search_words_runs",
        ["owner_id"],
        unique=False,
    )
    op.create_table(
        "screening_rules_locations",
        sa.Column("version_id", sa.Integer(), nullable=False),
        sa.Column("acceptable_location_id", sa.Integer(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("location", sa.String(), nullable=False),
        sa.Column("search_words", sa.ARRAY(sa.String()), nullable=True),
        sa.ForeignKeyConstraint(
            ["acceptable_location_id"],
            ["acceptable_locations.id"],
        ),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["screening_rules_versions.id"],
        ),
        sa.PrimaryKeyConstraint("version_id", "acceptable_location_id"),
    )
    op.create_table(
        "screening_rules_titles",
        sa.Column("version_id", sa.Integer(), nullable=False),
        sa.Column("target_title_id", sa.Integer(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("search", sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(
            ["target_title_id"],
            ["target_titles.id"],
        ),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["screening_rules_versions.id"],
        ),
        sa.PrimaryKeyConstraint("version_id", "target_title_id"),
    )
    op.create_table(
        "screening_rules_focuses",
        sa.Column("version_id", sa.Integer(), nullable=False),
        sa.Column("target_title_id", sa.Integer(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("centres_on", sa.String(), nullable=False),
        sa.Column("is_not", sa.String(), nullable=True),
        sa.ForeignKeyConstraint(
            ["version_id", "target_title_id"],
            ["screening_rules_titles.version_id", "screening_rules_titles.target_title_id"],
        ),
        sa.PrimaryKeyConstraint("version_id", "target_title_id", "position"),
    )
    op.execute(
        "INSERT INTO step_defaults (owner_id, step, provider, model_id, effort)"
        " SELECT owner_id, 'location_search_words', provider, model_id, effort"
        " FROM step_defaults WHERE step = 'extraction'"
    )


def downgrade() -> None:
    op.execute("DELETE FROM step_defaults WHERE step = 'location_search_words'")
    op.drop_table("screening_rules_focuses")
    op.drop_table("screening_rules_titles")
    op.drop_table("screening_rules_locations")
    op.drop_index(
        op.f("ix_location_search_words_runs_owner_id"), table_name="location_search_words_runs"
    )
    op.drop_index(
        op.f("ix_location_search_words_runs_acceptable_location_id"),
        table_name="location_search_words_runs",
    )
    op.drop_table("location_search_words_runs")
    op.drop_index(op.f("ix_target_titles_owner_id"), table_name="target_titles")
    op.drop_table("target_titles")
    op.drop_index(
        op.f("ix_screening_rules_versions_owner_id"), table_name="screening_rules_versions"
    )
    op.drop_table("screening_rules_versions")
    op.drop_index(op.f("ix_acceptable_locations_owner_id"), table_name="acceptable_locations")
    op.drop_table("acceptable_locations")
