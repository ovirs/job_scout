"""PROTOTYPE (#256), throwaway: the Watchlist a page at a time, searched and sorted on the
server, with what each company's postings came to. Never merge it.

The stats, per company, over its Job Postings (same owner, `ats` and `ats_board`):

- active: not closed. Every number below counts active postings only.
- waiting_screening: not screened on its current text, Screening Rules and model yet, or due a
  Focus check, and not sent on anyway. Not `screened_in IS NULL`: a change of rules or text
  withdraws the Screening but leaves the old answer in `screened_in`.
- screened_out: screened, and did not pass; not sent on anyway.
- screened_in: passed (`job_postings.cleared_for_evaluation`), or sent on with "evaluate anyway".
- evaluated: of the screened in, those with a finished Evaluation, even of an earlier text.
- evaluation_failed: of the screened in, those with none whose latest one failed. Nothing
  retries it by itself, so it is not waiting.
- acted_first: of the rest, those the user triaged or started an Application for, which get no
  automatic Evaluation (`applications.unacted`); not one whose Evaluation the user asked for, or
  that is running, which goes ahead.
- waiting_evaluation: the rest of the screened in, whose Evaluation is still to come.
- recommended: of the evaluated, those whose latest finished one says apply or maybe.
- closed: apart, for the record.

So  active = waiting_screening + screened_out + screened_in
and screened_in = evaluated + evaluation_failed + acted_first + waiting_evaluation.

Every entry is in exactly one group, the first that fits:

- rejected: rejected by Discovery.
- attention: broken, or its last pull failed, or its board could not be checked.
- matches: at least one posting screened in.
- none_in: active postings, none screened in.
- nothing_active: no active posting.

The query aggregates every posting of the owner on every call: its cost is #257's.
"""

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query
from sqlalchemy import select, text

from job_scout.routing import Owner, Session
from job_scout.screening.questions import ScreeningScores
from job_scout.settings import screening as screening_settings
from job_scout.settings.screening import PostingThresholds
from job_scout.watchlist import domain as watchlist
from job_scout.watchlist.models import WatchlistEntry
from job_scout.watchlist.schemas import WatchlistEntryRead

router = APIRouter(prefix="/api/prototype", include_in_schema=False)

Group = Literal["matches", "none_in", "nothing_active", "attention", "rejected"]
STATS = (
    "active",
    "waiting_screening",
    "screened_out",
    "screened_in",
    "waiting_evaluation",
    "acted_first",
    "evaluation_failed",
    "evaluated",
    "recommended",
    "closed",
)
Sort = Literal[
    "name",
    "added",
    "last_pull",
    "active",
    "waiting_screening",
    "screened_out",
    "screened_in",
    "waiting_evaluation",
    "acted_first",
    "evaluation_failed",
    "evaluated",
    "recommended",
    "closed",
]
COLUMNS = {
    "name": "lower(company_name)",
    "added": "coalesce(discovered_at, added_at)",
    "last_pull": "last_pull_at",
}

# With :rare, states the seed has none of are made up as the query runs, changing no row:
# broken entries, companies with nothing active, closed postings, and postings
# waiting for a step, sent on anyway, or acted on before their Evaluation
POSTINGS = """
postings as (
  select id, ats, ats_board, title, location_text, url, created_at,
    closed_at is not null or (:rare and (id % 9 = 0 or (ats, ats_board) in (
      select ats, ats_board from watchlist_entries where id % 40 in (0, 1)))) as closed,
    evaluate_anyway or (:rare and id % 400 = 0) as sent_on,
    screened_in, closed_at, screening_scores,
    focus_check_due,
    exists (select 1 from applications a where a.job_posting_id = job_postings.id
      and a.deleted_at is null) or (:rare and id % 105 = 0) as applied,
    exists (select 1 from triages t where t.job_posting_id = job_postings.id)
      or (:rare and (id % 15 = 0 or id % 35 = 0)) as triaged,
    screened_content_hash is not distinct from content_hash
      and not (:rare and id % 13 = 0) as screened
  from job_postings where owner_id = :owner and ats is not null
),
runs as (
  select distinct on (job_posting_id) job_posting_id, status, automatic from evaluations
  where owner_id = :owner and status <> 'skipped' and not (:rare and job_posting_id % 5 = 0)
  order by job_posting_id, id desc
),
done as (
  select distinct on (job_posting_id) job_posting_id, recommendation, result from evaluations
  where owner_id = :owner and status = 'done' and not (:rare and job_posting_id % 5 = 0)
  order by job_posting_id, id desc
),
judged as (
  select p.*, done.recommendation, done.result,
    case
      when sent_on or (screened_in and screened) then
        case when done.job_posting_id is not null then 'evaluated'
             when runs.status = 'failed' then 'evaluation_failed'
             when runs.status = 'running'
               or (runs.status in ('queued', 'waiting') and not runs.automatic)
               then 'waiting_evaluation'
             when applied then 'applied_first'
             when triaged then 'triaged_first'
             else 'waiting_evaluation' end
      when not screened or focus_check_due then 'waiting_screening'
      else 'screened_out'
    end as step
  from postings p
  left join done on done.job_posting_id = p.id
  left join runs on runs.job_posting_id = p.id
)
"""
ENTRIES = f"""
with {POSTINGS},
counted as (
  select ats, ats_board,
    count(*) filter (where not closed) as active,
    count(*) filter (where not closed and step = 'waiting_screening') as waiting_screening,
    count(*) filter (where not closed and step = 'screened_out') as screened_out,
    count(*) filter (where not closed
      and step not in ('waiting_screening', 'screened_out')) as screened_in,
    count(*) filter (where not closed
      and step in ('triaged_first', 'applied_first')) as acted_first,
    count(*) filter (where not closed and step = 'waiting_evaluation') as waiting_evaluation,
    count(*) filter (where not closed and step = 'evaluation_failed') as evaluation_failed,
    count(*) filter (where not closed and step = 'evaluated') as evaluated,
    count(*) filter (where not closed and step = 'evaluated'
      and recommendation in ('apply', 'maybe')) as recommended,
    count(*) filter (where closed) as closed
  from judged group by ats, ats_board
),
entries as (
  select w.id, w.company_name, w.added_at, w.discovered_at, w.last_pull_at, w.last_pull_status,
    case when :rare and w.status = 'active' and w.id % 40 = 0 then 'broken' else w.status end
      as status,
    {", ".join(f"coalesce(c.{stat}, 0) as {stat}" for stat in STATS)}
  from watchlist_entries w left join counted c using (ats, ats_board)
  where w.owner_id = :owner and w.deleted_at is null
    and (w.company_name ilike :like or w.ats_board ilike :like)
),
grouped as (
  select *, case
    when status = 'rejected_by_discovery' then 'rejected'
    when status = 'broken' or last_pull_status in ('failed', 'unchecked') then 'attention'
    when screened_in > 0 then 'matches'
    when active > 0 then 'none_in'
    else 'nothing_active' end as grp
  from entries
)
"""


def containing(q: str) -> str:
    """The `like` pattern of text that contains `q`, whose own % and _ mean themselves."""
    escaped = q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


@router.get("/watchlist")
async def prototype_watchlist(
    session: Session,
    owner: Owner,
    q: str = "",
    group: Group | None = None,
    sort: Sort = "name",
    desc: bool = False,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=500)] = 25,
    rare: bool = False,
) -> dict[str, Any]:
    """A page of the entries whose company name or board slug contains `q`, in any case, with
    how many there are in all and in each group. A page past the last gives the last."""
    params: dict[str, Any] = {"owner": owner, "like": containing(q), "rare": rare}
    groups = {
        row.grp: {"companies": row.companies, **{stat: int(getattr(row, stat)) for stat in STATS}}
        for row in await session.execute(
            text(
                f"{ENTRIES} select grp, count(*) as companies, "
                f"{', '.join(f'sum({stat}) as {stat}' for stat in STATS)} from grouped group by grp"
            ),
            params,
        )
    }
    total = sum(found["companies"] for name, found in groups.items() if group in (None, name))
    page = min(page, max(1, -(-total // page_size)))
    order = f"{COLUMNS.get(sort, sort)} {'desc' if desc else 'asc'} nulls last"
    rows = (
        await session.execute(
            text(
                f"{ENTRIES} select * from grouped "
                "where cast(:grp as text) is null or grp = :grp "
                f"order by {order}, lower(company_name), id limit :size offset :skip"
            ),
            {**params, "grp": group, "size": page_size, "skip": (page - 1) * page_size},
        )
    ).all()
    found = {
        entry.id: entry
        for entry in await session.scalars(
            select(WatchlistEntry).where(WatchlistEntry.id.in_([row.id for row in rows]))
        )
    }
    searches = await watchlist.found_by(session, found.values())
    return {
        "items": [
            {
                **WatchlistEntryRead.of(found[row.id], searches).model_dump(mode="json"),
                "status": row.status,
                "group": row.grp,
                "stats": {stat: getattr(row, stat) for stat in STATS},
            }
            for row in rows
        ],
        "total": total,
        "page": page,
        "page_size": page_size,
        "groups": groups,
    }


Show = Literal["screened_in", "screened_out", "waiting_screening", "closed"]
SHOWN = {
    "screened_in": "not closed and step not in ('waiting_screening', 'screened_out')",
    "screened_out": "not closed and step = 'screened_out'",
    "waiting_screening": "not closed and step = 'waiting_screening'",
    "closed": "closed",
}


@router.get("/watchlist/{entry_id}/postings")
async def prototype_postings(
    entry_id: int,
    session: Session,
    owner: Owner,
    show: Show = "screened_in",
    q: str = "",
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=200)] = 50,
    rare: bool = False,
) -> dict[str, Any]:
    """A page of the company's postings in one of the four parts its pulled postings fall into:
    the screened in, best evaluated first; the screened out, near misses first, as the app's
    Screened out list has them, with the questions they failed; and the others newest first.
    Only those whose title contains `q`, in any case; `counts` says how many of them are in
    each part."""
    params = {"owner": owner, "entry": entry_id, "like": containing(q), "rare": rare}
    company = (
        "from judged j join watchlist_entries w using (ats, ats_board) "
        "where w.id = :entry and w.owner_id = :owner and j.title ilike :like"
    )
    counts = (
        await session.execute(
            text(
                f"with {POSTINGS} select "
                + ", ".join(
                    f"count(*) filter (where {rule}) as {part}" for part, rule in SHOWN.items()
                )
                + f" {company}"
            ),
            params,
        )
    ).one()
    rows = (
        await session.execute(
            text(
                f"with {POSTINGS} select j.id, j.title, j.location_text, j.step, "
                "j.recommendation, j.closed_at, j.screening_scores "
                f"{company} and {SHOWN[show]} "
                "order by array_position(array['apply', 'maybe', 'skip'], j.recommendation), "
                "(j.result->>'score')::numeric desc nulls last, "
                "j.closed_at desc nulls last, j.created_at desc, j.id desc"
            ),
            params,
        )
    ).all()
    thresholds = (await screening_settings.read(session, owner_id=owner)).posting
    scores = {
        row.id: ScreeningScores.model_validate(row.screening_scores)
        for row in rows
        if show == "screened_out" and row.screening_scores is not None
    }
    if show == "screened_out":
        rows = sorted(
            rows,
            key=lambda row: (
                row.id not in scores,
                scores[row.id].shortfall(thresholds) if row.id in scores else 0.0,
            ),
        )
    skip = (page - 1) * page_size
    return {
        "items": [
            {
                "id": row.id,
                "title": row.title,
                "location_text": row.location_text,
                "step": row.step,
                "recommendation": row.recommendation,
                "closed_at": row.closed_at,
                "failed": failed(scores[row.id], thresholds) if row.id in scores else [],
            }
            for row in rows[skip : skip + page_size]
        ],
        "total": len(rows),
        "counts": dict(counts._mapping),
        "page": page,
        "page_size": page_size,
    }


def failed(scores: ScreeningScores, thresholds: PostingThresholds) -> list[dict[str, Any]]:
    """The Screening questions a posting failed, with its score and the one it needed."""
    return [
        {"question": question, "score": score, "needs": thresholds.of(question)}
        for question, score in scores.failed(thresholds).items()
    ]
