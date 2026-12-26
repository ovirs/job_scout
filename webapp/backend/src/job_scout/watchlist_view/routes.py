from typing import Annotated, Literal

from fastapi import APIRouter, Query

from job_scout.routing import Owner, Session
from job_scout.watchlist.routes import entry_or_404
from job_scout.watchlist_view import domain as watchlist_view
from job_scout.watchlist_view.schemas import (
    CompanyFilter,
    CompanyPostingsPageRead,
    PostingTab,
    WatchlistCompanyRead,
    WatchlistPageRead,
)

router = APIRouter(prefix="/api")

# What the user searches for; the database cannot compare text with a NUL character
SearchText = Annotated[str, Query(pattern=r"^[^\x00]*$")]
PageNumber = Annotated[int, Query(ge=1, le=1_000_000)]
PageSize = Annotated[int, Query(ge=1, le=100)]
# The page reads all of a company's postings that it shows at once, not page after page, so that
# none is missed or shown twice when they change in between: as many as a company may have
PostingsPageSize = Annotated[int, Query(ge=1, le=1_000_000_000)]


@router.get("/watchlist")
async def list_watchlist(
    session: Session,
    owner: Owner,
    q: SearchText = "",
    filter: CompanyFilter | None = None,
    sort: Literal["name", "active", "screened_in", "recommended"] = "screened_in",
    order: Literal["asc", "desc"] | None = None,
    page: PageNumber = 1,
    page_size: PageSize = 25,
) -> WatchlistPageRead:
    """A page of the watched companies and those Discovery rejected, removed ones left out, each
    with the counts of its postings: those whose company name or board slug contains `q`, in any
    case, and in one `filter` if given. Every company is in the first filter that fits:
    rejected by Discovery; needs attention (broken, or its last pull failed or could not be
    checked); with matches (a posting screened in); none screened in; nothing active. `counts`
    says how many of those searched for each holds. Sorted by `sort`, in `order`: unless given,
    by name from A, and by a count from the highest. A page past the last gives the last."""
    await watchlist_view.as_of_now(session)
    return await watchlist_view.page_of_companies(
        session,
        owner_id=owner,
        q=q,
        in_filter=filter,
        sort=sort,
        descending=sort != "name" if order is None else order == "desc",
        page=page,
        page_size=page_size,
    )


@router.get("/watchlist/{entry_id}")
async def get_watchlist_company(
    entry_id: int, session: Session, owner: Owner
) -> WatchlistCompanyRead:
    """One company of the Watchlist, with the counts of its postings."""
    await watchlist_view.as_of_now(session)
    return await watchlist_view.company(session, await entry_or_404(session, owner, entry_id))


@router.get("/watchlist/{entry_id}/job-postings")
async def list_company_postings(
    entry_id: int,
    session: Session,
    owner: Owner,
    tab: PostingTab = "screened_in",
    q: SearchText = "",
    page: PageNumber = 1,
    page_size: PostingsPageSize = 50,
) -> CompanyPostingsPageRead:
    """A page of the postings pulled for the company that are on one tab, whose title contains
    `q`, in any case. Every pulled posting is on exactly one: screened in (or sent on with
    Evaluate anyway), best evaluated first; screened out, near misses first, with the questions
    each failed; waiting for Screening, the newest first; or closed, best evaluated first, then
    the latest closed. `counts` says how many of those searched for each tab holds, and `stats`
    how many postings the company has, whatever the search."""
    await watchlist_view.as_of_now(session)
    entry = await entry_or_404(session, owner, entry_id)
    return await watchlist_view.page_of_postings(
        session, entry, tab=tab, q=q, page=page, page_size=page_size
    )
