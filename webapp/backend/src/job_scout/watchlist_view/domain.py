"""The Watchlist page: its companies, a page at a time, with what each brings in, and one
company's postings.

Every pulled posting of a company (same owner, ATS and board) stands in exactly one place (see
`_standing`), by the rules of the packages below: what is cleared for Evaluation and what waits
for Screening are `job_postings`', acted on is `applications`', and the latest and the current
Evaluation are `evaluations`'. The stats, the tabs of a company's postings and the filters of
the companies are all sets of those places, so they always add up.

The stats are counted over every pulled posting of the owner in one query, never one for each
company.
"""

import uuid
from typing import Any, get_args

from sqlalchemy import (
    ColumnElement,
    Row,
    Select,
    String,
    Subquery,
    case,
    func,
    literal,
    or_,
    select,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from job_scout.applications import domain as applications
from job_scout.evaluations import domain as evaluations
from job_scout.evaluations.models import Evaluation
from job_scout.job_postings import domain as job_postings
from job_scout.job_postings.models import JobPosting
from job_scout.llm_runs import domain as llm_runs
from job_scout.pipeline_extraction import domain as pipeline_extraction
from job_scout.posting_view import domain as posting_view
from job_scout.posting_view.schemas import ScreeningFailureRead
from job_scout.screening.questions import ScreeningScores
from job_scout.settings import screening as screening_settings
from job_scout.watchlist import domain as watchlist
from job_scout.watchlist import logos
from job_scout.watchlist.models import WatchlistEntry
from job_scout.watchlist.schemas import WatchlistEntryRead
from job_scout.watchlist_view.schemas import (
    CompanyFilter,
    CompanyFilterCounts,
    CompanyPostingRead,
    CompanyPostingsPageRead,
    CompanyStats,
    PostingTab,
    PostingTabCounts,
    Standing,
    WatchlistCompanyRead,
    WatchlistPageRead,
)

ACTED_ON_FIRST: tuple[Standing, ...] = ("triaged_first", "application_first")
WAITING_FOR_EVALUATION: tuple[Standing, ...] = (
    "evaluation_queued",
    "evaluation_running",
    "evaluation_waiting",
    "evaluation_due",
)
TABS: dict[PostingTab, tuple[Standing, ...]] = {
    "screened_in": (
        "evaluated",
        "evaluation_failed",
        *ACTED_ON_FIRST,
        *WAITING_FOR_EVALUATION,
    ),
    "screened_out": ("screened_out",),
    "waiting_for_screening": ("waiting_for_screening",),
    "closed": ("closed",),
}
# The tabs whose postings show how their Evaluation went
EVALUATED_TABS: tuple[PostingTab, ...] = ("screened_in", "closed")

FILTERS: tuple[CompanyFilter, ...] = get_args(CompanyFilter)


async def as_of_now(session: AsyncSession) -> None:
    """Read everything that follows from the database as it is now, so that the counts, the
    postings and the companies agree though the worker changes them meanwhile. The session must
    not have read anything yet."""
    await session.connection(execution_options={"isolation_level": "REPEATABLE READ"})


def _standing(latest: type[Evaluation], current: type[Evaluation]) -> ColumnElement[str]:
    """Where a pulled posting stands, given its latest and its current Evaluation, if any."""

    def at(standing: Standing) -> ColumnElement[str]:
        return literal(standing, String)

    under_way = case(
        (latest.status == "queued", at("evaluation_queued")),
        (latest.status == "running", at("evaluation_running")),
        else_=at("evaluation_waiting"),
    )
    is_under_way = latest.status.in_(llm_runs.UNDER_WAY)
    # One already running, or that the user asked for, goes on though the user acted on the
    # posting; an automatic one is skipped as its turn comes. So is one for an earlier text,
    # unless the user asked for it by itself (see `pipeline_extraction.still_wanted`)
    for_its_text = pipeline_extraction.for_its_text(latest)
    asked_for = latest.automatic.is_(False) & or_(latest.for_screened_text.is_(False), for_its_text)
    goes_on = or_(latest.status == "running", asked_for)
    screened_in = case(
        (current.id.is_not(None), at("evaluated")),
        (latest.status == "failed", at("evaluation_failed")),
        (is_under_way & goes_on, under_way),
        (applications.has_live_application(), at("application_first")),
        (~applications.unacted(), at("triaged_first")),
        (is_under_way & for_its_text, under_way),
        else_=at("evaluation_due"),
    )
    return case(
        (JobPosting.closed_at.is_not(None), at("closed")),
        (job_postings.cleared_for_evaluation(), screened_in),
        (job_postings.awaits_screening(), at("waiting_for_screening")),
        else_=at("screened_out"),
    )


def _pulled(owner_id: uuid.UUID, company: WatchlistEntry | None = None) -> Subquery:
    """The owner's pulled postings, the company's alone if given, each with where it stands,
    which is worked out once for each posting however often a query reads it."""
    latest = aliased(Evaluation, evaluations.latest_runs(owner_id).subquery())
    current = aliased(Evaluation, evaluations.current_runs(owner_id).subquery())
    query: Select[*tuple[Any, ...]] = (
        select(
            JobPosting.id,
            JobPosting.ats,
            JobPosting.ats_board,
            JobPosting.title,
            JobPosting.location_text,
            JobPosting.created_at,
            JobPosting.closed_at,
            JobPosting.screening_scores,
            _standing(latest, current).label("standing"),
            latest.status.label("evaluation_status"),
            current.recommendation.label("recommendation"),
            current.result["score"].as_integer().label("score"),
        )
        .select_from(JobPosting)
        .outerjoin(latest, latest.job_posting_id == JobPosting.id)
        .outerjoin(current, current.job_posting_id == JobPosting.id)
        .where(JobPosting.owner_id == owner_id, JobPosting.ats.is_not(None))
    )
    if company is not None:
        query = query.where(
            JobPosting.ats == company.ats, JobPosting.ats_board == company.ats_board
        )
    # OFFSET 0 keeps Postgres from merging this into the query around it, which would copy the
    # whole of `_standing`, with its lookups, into every count that reads it
    return query.offset(0).subquery()


def _under_way(evaluation_status: ColumnElement[Any]) -> list[ColumnElement[bool]]:
    """Whether an Evaluation of one of the postings is queued or running, and whether one is
    held by a wait: what tells the page to look again."""
    return [
        func.coalesce(func.bool_or(evaluation_status.in_(("queued", "running"))), False).label(
            "evaluating"
        ),
        func.coalesce(func.bool_or(evaluation_status == "waiting"), False).label(
            "evaluation_waiting"
        ),
    ]


def _stats(posting: Subquery) -> list[ColumnElement[int]]:
    """The `CompanyStats` of these rows of `_pulled`, each under its name."""

    def count(standings: tuple[Standing, ...], *also: ColumnElement[bool]) -> ColumnElement[int]:
        return func.count().filter(posting.c.standing.in_(standings), *also)

    return [
        func.count().filter(posting.c.standing != "closed").label("active"),
        count(TABS["waiting_for_screening"]).label("waiting_for_screening"),
        count(TABS["screened_out"]).label("screened_out"),
        count(TABS["screened_in"]).label("screened_in"),
        count(("evaluated",)).label("evaluated"),
        count(("evaluation_failed",)).label("evaluation_failed"),
        count(ACTED_ON_FIRST).label("acted_on_first"),
        count(WAITING_FOR_EVALUATION).label("waiting_for_evaluation"),
        count(("evaluated",), posting.c.recommendation.in_(("apply", "maybe"))).label(
            "recommended"
        ),
        count(TABS["closed"]).label("closed"),
    ]


def _companies(
    owner_id: uuid.UUID, company: WatchlistEntry | None = None
) -> Select[*tuple[Any, ...]]:
    """The owner's Watchlist entries, removed ones left out, or the one given alone, each with
    its stats and the filter it is in."""
    posting = _pulled(owner_id, company)
    counted = (
        select(
            posting.c.ats,
            posting.c.ats_board,
            *_stats(posting),
            *_under_way(posting.c.evaluation_status),
        )
        .group_by(posting.c.ats, posting.c.ats_board)
        .subquery()
    )

    def stat(name: str) -> ColumnElement[int]:
        # A company with no pulled posting has no row to count
        return func.coalesce(counted.c[name], 0)

    in_filter = case(
        (WatchlistEntry.status == "rejected_by_discovery", "rejected"),
        (
            or_(
                WatchlistEntry.status == "broken",
                WatchlistEntry.last_pull_status.in_(("failed", "unchecked")),
            ),
            "needs_attention",
        ),
        (stat("screened_in") > 0, "with_matches"),
        (stat("active") > 0, "none_screened_in"),
        else_="nothing_active",
    )
    query: Select[*tuple[Any, ...]] = (
        select(
            WatchlistEntry.id,
            WatchlistEntry.company_name,
            in_filter.label("filter"),
            *(stat(name).label(name) for name in CompanyStats.model_fields),
            func.coalesce(counted.c.evaluating, False).label("evaluating"),
            func.coalesce(counted.c.evaluation_waiting, False).label("evaluation_waiting"),
        )
        .outerjoin(
            counted,
            (counted.c.ats == WatchlistEntry.ats)
            & (counted.c.ats_board == WatchlistEntry.ats_board),
        )
        .where(WatchlistEntry.owner_id == owner_id, WatchlistEntry.deleted_at.is_(None))
    )
    return query if company is None else query.where(WatchlistEntry.id == company.id)


async def page_of_companies(
    session: AsyncSession,
    *,
    owner_id: uuid.UUID,
    q: str,
    in_filter: CompanyFilter | None,
    sort: str,
    descending: bool,
    page: int,
    page_size: int,
) -> WatchlistPageRead:
    """A page of the companies whose name or board slug contains `q`, in any case, in the filter
    if given: by name or by one of the `CompanyStats`, equal ones by name. A page past the last
    gives the last. The counts say how many of those searched for each filter holds."""
    found = _companies(owner_id)
    if text := q.strip():
        found = found.where(
            or_(
                WatchlistEntry.company_name.icontains(text, autoescape=True),
                WatchlistEntry.ats_board.icontains(text, autoescape=True),
            )
        )
    each = found.subquery()
    by_name = func.lower(each.c.company_name)
    key = by_name if sort == "name" else each.c[sort]
    # One small row for each company, so that the counts and the page are of the same moment
    rows = (
        await session.execute(
            select(each).order_by(key.desc() if descending else key.asc(), by_name, each.c.id)
        )
    ).all()
    counts = dict.fromkeys(FILTERS, 0)
    for row in rows:
        counts[row.filter] += 1
    listed = [row for row in rows if in_filter is None or row.filter == in_filter]
    page = min(page, max(1, -(-len(listed) // page_size)))
    return WatchlistPageRead(
        items=await _reads(session, listed[(page - 1) * page_size : page * page_size]),
        total=len(listed),
        page=page,
        page_size=page_size,
        counts=CompanyFilterCounts(all=len(rows), **counts),
    )


async def company(session: AsyncSession, entry: WatchlistEntry) -> WatchlistCompanyRead:
    """The Watchlist entry with what its company brings in."""
    rows = (await session.execute(_companies(entry.owner_id, entry))).all()
    return (await _reads(session, rows))[0]


async def _reads(session: AsyncSession, rows: Any) -> list[WatchlistCompanyRead]:
    """The companies of these rows of `_companies`, in their order."""
    entries = {
        entry.id: entry
        for entry in await session.scalars(
            select(WatchlistEntry).where(WatchlistEntry.id.in_([row.id for row in rows]))
        )
    }
    found_by = await watchlist.found_by(session, entries.values())
    logo_versions = await logos.versions(session, entries.values())
    return [
        WatchlistCompanyRead(
            **dict(WatchlistEntryRead.of(entries[row.id], found_by, logo_versions)),
            filter=row.filter,
            stats=CompanyStats.model_validate(row, from_attributes=True),
            evaluating=row.evaluating,
            evaluation_waiting=row.evaluation_waiting,
        )
        for row in rows
    ]


async def page_of_postings(
    session: AsyncSession,
    entry: WatchlistEntry,
    *,
    tab: PostingTab,
    q: str,
    page: int,
    page_size: int,
) -> CompanyPostingsPageRead:
    """A page of the company's pulled postings on the tab whose title contains `q`, in any case,
    with its stats:
    the screened in and the closed ones best evaluated first, the screened out near misses
    first, as the Screened out list has them, and otherwise the newest first. The counts say
    how many of those searched for each tab holds."""
    posting = _pulled(entry.owner_id, entry)
    matches = posting.c.title.icontains(q.strip(), autoescape=True)
    counted = (
        await session.execute(
            select(
                *_stats(posting),
                *(
                    func.count()
                    .filter(posting.c.standing.in_(standings), matches)
                    .label(f"matching_{name}")
                    for name, standings in TABS.items()
                ),
                *_under_way(posting.c.evaluation_status),
            )
        )
    ).one()
    thresholds = (await screening_settings.read(session, owner_id=entry.owner_id)).posting
    listed = select(posting).where(posting.c.standing.in_(TABS[tab]), matches)
    newest_first = (posting.c.created_at.desc(), posting.c.id.desc())
    skipped = (page - 1) * page_size
    rows: list[Row[Any]]
    if tab == "screened_out":
        # How near a miss is comes from its scores by one rule, in Python, so all are read
        rows = [*(await session.execute(listed.order_by(*newest_first)))]
        rows.sort(key=lambda row: posting_view.near_miss(_scores(row), thresholds))
        rows = rows[skipped : skipped + page_size]
    else:
        if tab in EVALUATED_TABS:
            listed = listed.order_by(
                case({"apply": 0, "maybe": 1, "skip": 2}, value=posting.c.recommendation, else_=3),
                posting.c.score.desc().nulls_last(),
                posting.c.closed_at.desc(),
            )
        listed = listed.order_by(*newest_first).limit(page_size).offset(skipped)
        rows = [*(await session.execute(listed))]
    counts = PostingTabCounts(**{name: getattr(counted, f"matching_{name}") for name in TABS})
    return CompanyPostingsPageRead(
        items=[
            CompanyPostingRead(
                id=row.id,
                title=row.title,
                location_text=row.location_text,
                closed_at=row.closed_at,
                standing=row.standing,
                recommendation=row.recommendation if tab in EVALUATED_TABS else None,
                screening_failed=ScreeningFailureRead.all_of(_scores(row), thresholds)
                if tab == "screened_out"
                else [],
            )
            for row in rows
        ],
        total=getattr(counts, tab),
        page=page,
        page_size=page_size,
        counts=counts,
        stats=CompanyStats.model_validate(counted, from_attributes=True),
        evaluating=counted.evaluating,
        evaluation_waiting=counted.evaluation_waiting,
    )


def _scores(row: Row[Any]) -> ScreeningScores | None:
    scores = row.screening_scores
    return None if scores is None else ScreeningScores.model_validate(scores)
