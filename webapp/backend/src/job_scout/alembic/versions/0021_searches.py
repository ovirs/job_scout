"""Searches, made from the Screening Rules

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-19 18:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0021"
down_revision: str | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "searches",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("target_title", sa.String(), nullable=False),
        sa.Column("location_word", sa.String(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_run_status", sa.String(), nullable=True),
        sa.Column("last_run_error", sa.String(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("owner_id", "target_title", "location_word"),
    )
    op.create_index(op.f("ix_searches_owner_id"), "searches", ["owner_id"], unique=False)
    # The Searches of rules saved before there were any: each Target Title searched for,
    # paired with each search word of the current version, first spelling kept
    op.execute(
        """
        INSERT INTO searches (owner_id, target_title, location_word, position)
        SELECT owner_id, target_title, location_word,
               row_number() OVER (
                   PARTITION BY owner_id ORDER BY title_at, location_at, word_at
               ) - 1
        FROM (
            SELECT DISTINCT ON (v.owner_id, lower(t.title), lower(w.word))
                   v.owner_id, t.title AS target_title, w.word AS location_word,
                   t.position AS title_at, l.position AS location_at, w.at AS word_at
            FROM screening_rules_versions v
            JOIN screening_rules_titles t ON t.version_id = v.id AND t.search
            JOIN screening_rules_locations l ON l.version_id = v.id
            CROSS JOIN LATERAL unnest(l.search_words) WITH ORDINALITY AS w(word, at)
            WHERE v.number = (
                SELECT max(latest.number) FROM screening_rules_versions latest
                WHERE latest.owner_id = v.owner_id
            )
            ORDER BY v.owner_id, lower(t.title), lower(w.word),
                     t.position, l.position, w.at
        ) AS first_spelt
        """
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_searches_owner_id"), table_name="searches")
    op.drop_table("searches")
