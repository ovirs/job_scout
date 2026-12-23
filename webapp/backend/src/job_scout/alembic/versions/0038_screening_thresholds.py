"""Screening thresholds: the owner's, kept with the screening model; the model that gave each
posting's scores; and the Focus checks loosened thresholds call for

Every posting screened so far takes the model of its latest Screening run, so that none is
screened again for want of one. A screening model already chosen takes the thresholds the app
used for every model until now.

A posting with no description used to screen in without the Focus check its Target Title
calls for. A check never made is no pass, so each such posting is screened out, its scores
kept, as it is by the thresholds from now on; one evaluated already keeps its Evaluation.

Two kinds of Screening are withdrawn, their scores kept but their postings to be screened
again before they go on: one by Screening Rules changed since, which used to clear its posting
until the next; and one whose `other` may be a Target Title of that name with Focuses to ask,
rather than none matched, which the scores did not tell apart.

A posting whose Screening failed is tried again once: earlier runs do not say whether its
first request was answered, whose scores were not kept then.

Revision ID: 0038
Revises: 0037
Create Date: 2026-12-24 02:00:00.000000
"""

import hashlib
import json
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
        "screening_runs",
        sa.Column("focus_only", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.add_column(
        "job_postings",
        sa.Column("screening_version", sa.Integer(), server_default=sa.text("0"), nullable=False),
    )
    op.add_column("screening_runs", sa.Column("screening_version", sa.Integer(), nullable=True))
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
    # Which of the two `other` is
    op.execute(
        "UPDATE job_postings SET screened_content_hash = NULL"
        " WHERE screening_scores ->> 'target_title' = 'other'"
        " AND jsonb_typeof(screening_scores -> 'focuses') = 'null'"
        " AND EXISTS (SELECT 1 FROM screening_rules_titles AS title"
        " JOIN screening_rules_focuses AS focus USING (version_id, target_title_id)"
        " WHERE title.version_id = job_postings.screening_rules_version_id"
        " AND title.title = 'other')"
    )
    connection = op.get_bind()
    for owner_id, version_id in connection.execute(
        sa.text(
            "SELECT DISTINCT ON (owner_id) owner_id, id FROM screening_rules_versions"
            " ORDER BY owner_id, number DESC"
        )
    ).all():
        connection.execute(
            sa.text(
                "UPDATE job_postings SET screened_content_hash = NULL"
                " WHERE owner_id = :owner AND ats IS NOT NULL"
                " AND screened_rules_hash IS DISTINCT FROM :hash"
            ),
            {"owner": owner_id, "hash": rules_hash(connection, version_id)},
        )


def rules_hash(connection: sa.Connection, version_id: int) -> str:
    """The hash of what Screening reads of a version of the Screening Rules, as the app makes
    it at this revision."""
    focuses: dict[int, list[list[str | None]]] = {}
    for title_id, centres_on, is_not in connection.execute(
        sa.text(
            "SELECT target_title_id, centres_on, is_not FROM screening_rules_focuses"
            " WHERE version_id = :version ORDER BY target_title_id, position"
        ),
        {"version": version_id},
    ):
        focuses.setdefault(title_id, []).append([centres_on, is_not])
    titles = connection.execute(
        sa.text(
            "SELECT target_title_id, title FROM screening_rules_titles"
            " WHERE version_id = :version ORDER BY position"
        ),
        {"version": version_id},
    ).all()
    locations = connection.scalars(
        sa.text(
            "SELECT location FROM screening_rules_locations"
            " WHERE version_id = :version ORDER BY position"
        ),
        {"version": version_id},
    ).all()
    read = json.dumps([[[title, focuses.get(id_, [])] for id_, title in titles], list(locations)])
    return hashlib.sha256(read.encode()).hexdigest()


def downgrade() -> None:
    op.drop_column("job_postings", "focus_check_due")
    op.drop_column("job_postings", "screened_model")
    for table in ("job_postings", "screening_runs"):
        op.drop_column(table, "screening_version")
    op.drop_column("screening_runs", "focus_only")
    for column in THRESHOLDS:
        op.drop_column("screening_models", column)
