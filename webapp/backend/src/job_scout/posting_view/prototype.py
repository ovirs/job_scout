"""Throwaway reads for the #270 posting layout comparison."""

from fastapi import APIRouter
from sqlalchemy import select, text

from job_scout.job_postings.routes import job_posting_or_404
from job_scout.routing import Owner, Session
from job_scout.screening.models import ScreeningRun
from job_scout.settings import screening

router = APIRouter(prefix="/api/prototype")


@router.get("/job-postings/{job_posting_id}/screenings")
async def prototype_screenings(job_posting_id: int, session: Session, owner: Owner):
    await job_posting_or_404(session, owner, job_posting_id)
    settings = await screening.read(session, owner_id=owner)
    runs = await session.scalars(
        select(ScreeningRun)
        .where(ScreeningRun.owner_id == owner, ScreeningRun.job_posting_id == job_posting_id)
        .order_by(ScreeningRun.queued_at.desc(), ScreeningRun.id.desc())
    )
    return {
        "today": settings.posting,
        "runs": [
            {
                "at": run.started_at or run.queued_at,
                "model": run.model or run.requested_model,
                "status": run.status,
                "reason": run.failure_reason,
                "focus_only": run.focus_only,
                "scores": run.screening_scores,
                "target": run.matched_target_title,
                "outcome": run.screened_in,
            }
            for run in runs
        ],
    }


@router.get("/examples")
async def prototype_examples(session: Session, owner: Owner):
    """Find examples in the local snapshot without shipping postings or their IDs."""
    limits = (await screening.read(session, owner_id=owner)).posting
    row = await session.execute(
        text("""
        WITH examples AS (
          SELECT p.id, length(p.description) AS size, p.screened_in,
                 (p.screening_scores->>'title')::float AS title,
                 (p.screening_scores->>'location')::float AS location,
                 jsonb_typeof(p.screening_scores->'focuses') = 'array' AS focused,
                 jsonb_array_length(p.extracted_fields->'salary_ranges') AS salaries,
                 s.focus_only, e.status, e.recommendation, e.disqualified_but_recommended,
                 jsonb_array_length(e.result->'red_flags') +
                 jsonb_array_length(e.result->'green_flags') AS flags
          FROM job_postings p
          LEFT JOIN evaluations e ON e.job_posting_id = p.id
          LEFT JOIN screening_runs s ON s.job_posting_id = p.id
          WHERE p.owner_id = :owner
        )
        SELECT
          (array_agg(id ORDER BY flags DESC, size DESC)
            FILTER (WHERE recommendation = 'apply' AND focused AND salaries = 1)) [1] AS review,
          min(id) FILTER (WHERE disqualified_but_recommended) AS conflict,
          min(id) FILTER (WHERE NOT screened_in AND title < :title AND location >= :location) AS title,
          min(id) FILTER (WHERE NOT screened_in AND title >= :title AND location < :location) AS location,
          min(id) FILTER (WHERE NOT screened_in AND title >= :title AND location >= :location AND focused) AS focus,
          min(id) FILTER (WHERE focus_only AND focused) AS retained,
          min(id) FILTER (WHERE status = 'failed') AS failed,
          min(id) FILTER (WHERE salaries > 2 AND status = 'done') AS ranges,
          min(id) AS fallback
        FROM examples
        """),
        {"owner": owner, "title": limits.title, "location": limits.location},
    )
    return dict(row.mappings().one())
