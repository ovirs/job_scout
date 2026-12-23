"""Model prices: the owner's own, the cost of each LLM call, and waits for a model's price

Revision ID: 0036
Revises: 0035
Create Date: 2026-12-23 23:30:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0036"
down_revision: str | None = "0035"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Every table of LLM runs, which a wait may hold
RUN_TABLES = (
    "clippings",
    "evaluations",
    "cover_letter_generations",
    "location_search_words_runs",
    "screening_runs",
    "pipeline_extractions",
)


def upgrade() -> None:
    op.create_table(
        "model_prices",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("provider", sa.String(), nullable=False),
        sa.Column("model", sa.String(), nullable=False),
        sa.Column("input", sa.Numeric(), nullable=False),
        sa.Column("cache_read", sa.Numeric(), nullable=False),
        sa.Column("cache_write", sa.Numeric(), nullable=False),
        sa.Column("output", sa.Numeric(), nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("model_prices_pkey")),
    )
    op.create_index(
        "ix_model_prices_in_force",
        "model_prices",
        ["owner_id", "provider", "model"],
        unique=True,
        postgresql_where=sa.text("ends_at IS NULL"),
    )
    op.create_index(op.f("ix_model_prices_owner_id"), "model_prices", ["owner_id"], unique=False)

    # The cost of every call so far is unknown: the worker works each out within a minute of
    # starting, as it does for any model that gets a price. The model asked for was not kept,
    # so its price goes by the one reported.
    op.add_column("llm_calls", sa.Column("cost", sa.Numeric(), nullable=True))
    op.add_column("llm_calls", sa.Column("requested_model", sa.String(), nullable=True))
    op.execute("UPDATE llm_calls SET requested_model = model")
    op.alter_column("llm_calls", "requested_model", nullable=False)
    op.create_index(
        "ix_llm_calls_unknown_cost",
        "llm_calls",
        ["owner_id", "provider", "requested_model"],
        unique=False,
        postgresql_where=sa.text("cost IS NULL"),
    )

    op.add_column("waits", sa.Column("model", sa.String(), nullable=True))
    op.drop_constraint("waits_owner_id_reason_provider_key", "waits", type_="unique")
    op.create_unique_constraint(
        op.f("waits_owner_id_reason_provider_model_key"),
        "waits",
        ["owner_id", "reason", "provider", "model"],
        postgresql_nulls_not_distinct=True,
    )


def downgrade() -> None:
    # A run held for a price is queued again with no task: it counts as stuck, so it is
    # replaced once it has been for an hour
    for table in RUN_TABLES:
        op.execute(
            f"UPDATE {table} SET wait_id = NULL,"
            " status = CASE status WHEN 'waiting' THEN 'queued' ELSE status END"
            " WHERE wait_id IN (SELECT id FROM waits WHERE reason = 'no_price')"
        )
    op.execute("DELETE FROM waits WHERE reason = 'no_price'")
    op.drop_constraint(op.f("waits_owner_id_reason_provider_model_key"), "waits", type_="unique")
    op.create_unique_constraint(
        "waits_owner_id_reason_provider_key",
        "waits",
        ["owner_id", "reason", "provider"],
        postgresql_nulls_not_distinct=True,
    )
    op.drop_column("waits", "model")

    op.drop_index("ix_llm_calls_unknown_cost", table_name="llm_calls")
    op.drop_column("llm_calls", "requested_model")
    op.drop_column("llm_calls", "cost")

    op.drop_index(op.f("ix_model_prices_owner_id"), table_name="model_prices")
    op.drop_index("ix_model_prices_in_force", table_name="model_prices")
    op.drop_table("model_prices")
