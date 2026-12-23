"""Screening thresholds: the owner's, kept with the screening model; the model that gave each
posting's scores; and the Focus checks loosened thresholds call for

Every posting screened so far takes the model of its latest Screening run, so that none is
screened again for want of one. A screening model already chosen takes the thresholds the app
used for every model until now.

A posting with no description used to screen in without the Focus check its Target Title
calls for. A check never made is no pass, so each such posting is screened out, its scores
kept, as it is by the thresholds from now on; one evaluated already keeps its Evaluation.

Revision ID: 0038
Revises: 0037
Create Date: 2026-12-24 02:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0038"
down_revision: str | None = "0037"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# The thresholds used for every model until now
THRESHOLDS = {
    "title_threshold": "0.5",
    "location_threshold": "0.4",
    "focus_threshold": "0.2",
    "aggregator_threshold": "0.4",
    "it_services_threshold": "0.7",
}
# The model Screening called unless another was chosen
SCREENING_MODEL = "gemini-decision-2"


def upgrade() -> None:
    for column, value in THRESHOLDS.items():
        op.add_column(
            "screening_models",
            sa.Column(column, sa.Float(), server_default=sa.text(value), nullable=False),
        )
        op.alter_column("screening_models", column, server_default=None)
    op.add_column(
        "screening_models",
        sa.Column("model_chosen_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "screening_runs",
        sa.Column("focus_only", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.add_column("job_postings", sa.Column("screened_model", sa.String(), nullable=True))
    op.add_column(
        "job_postings",
        sa.Column("focus_check_due", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.execute(
        sa.text(
            "UPDATE job_postings SET screened_model = coalesce("
            "(SELECT run.requested_model FROM screening_runs AS run"
            " WHERE run.job_posting_id = job_postings.id AND run.status = 'done'"
            " ORDER BY run.finished_at DESC, run.id DESC LIMIT 1), :model)"
            " WHERE screening_rules_version_id IS NOT NULL"
        ).bindparams(model=SCREENING_MODEL)
    )
    op.execute(
        "UPDATE job_postings SET screened_in = false"
        " WHERE screened_in AND ats IS NOT NULL AND description = ''"
        " AND jsonb_typeof(screening_scores -> 'focuses') = 'null'"
        " AND EXISTS (SELECT 1 FROM screening_rules_titles AS title"
        " JOIN screening_rules_focuses AS focus USING (version_id, target_title_id)"
        " WHERE title.version_id = job_postings.screening_rules_version_id"
        " AND title.title = job_postings.matched_target_title)"
    )


def downgrade() -> None:
    op.drop_column("job_postings", "focus_check_due")
    op.drop_column("job_postings", "screened_model")
    op.drop_column("screening_runs", "focus_only")
    op.drop_column("screening_models", "model_chosen_at")
    for column in THRESHOLDS:
        op.drop_column("screening_models", column)
