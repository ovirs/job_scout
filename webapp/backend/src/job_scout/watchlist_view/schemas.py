from datetime import datetime
from typing import Literal

from pydantic import BaseModel

from job_scout.evaluations.prompt import Recommendation
from job_scout.posting_view.schemas import ScreeningFailureRead
from job_scout.watchlist.schemas import WatchlistEntryRead

# Where a pulled posting stands: every one is in exactly one place
Standing = Literal[
    "closed",
    "waiting_for_screening",
    "screened_out",
    # The rest screened in, or were sent on with Evaluate anyway
    "evaluated",
    "evaluation_failed",
    "triaged_first",  # acted on before its Evaluation, so that it gets none by itself
    "application_first",
    "evaluation_queued",
    "evaluation_running",
    "evaluation_waiting",  # held by a wait, off the queue
    "evaluation_due",  # still to be queued
]

# The parts of a company's pulled postings: every one is in exactly one
PostingTab = Literal["screened_in", "screened_out", "waiting_for_screening", "closed"]

# The parts of the Watchlist: every company is in exactly one, the first that fits, from the last
CompanyFilter = Literal[
    "with_matches", "none_screened_in", "nothing_active", "needs_attention", "rejected"
]


class CompanyStats(BaseModel):
    """How many of a company's pulled postings stand where. All but `closed` count active ones
    only, and they add up: active = waiting for Screening + screened out + screened in, and
    screened in = evaluated + failed + acted on first + waiting for Evaluation."""

    active: int  # not closed
    waiting_for_screening: int  # on their current text and Screening Rules, or for a Focus check
    screened_out: int
    screened_in: int  # or sent on with Evaluate anyway
    evaluated: int  # with a finished Evaluation, even of an earlier text
    evaluation_failed: int  # with none finished, the latest having failed
    acted_on_first: int  # triaged, or with an Application, before an Evaluation
    waiting_for_evaluation: int  # with the Evaluation still to come, under way or not
    recommended: int  # evaluated, and recommended to apply, or maybe
    closed: int


class EvaluationsUnderWay(BaseModel):
    """Whether a company's numbers and postings are about to change by themselves."""

    evaluating: bool  # an Evaluation of one of its postings is queued or running
    evaluation_waiting: bool  # one is held by a wait


class WatchlistCompanyRead(WatchlistEntryRead, EvaluationsUnderWay):
    """A Watchlist entry with what its company brings in."""

    filter: CompanyFilter  # the one it is in
    stats: CompanyStats


class CompanyFilterCounts(BaseModel):
    all: int
    with_matches: int
    none_screened_in: int
    nothing_active: int
    needs_attention: int
    rejected: int


class WatchlistPageRead(BaseModel):
    items: list[WatchlistCompanyRead]
    total: int  # of the companies searched for, in the filter asked for
    page: int  # the one returned: the last, when one past it was asked for
    page_size: int
    counts: CompanyFilterCounts  # of the companies searched for


class CompanyPostingRead(BaseModel):
    """What the company view shows of a pulled posting."""

    id: int
    title: str
    location_text: str | None
    closed_at: datetime | None
    standing: Standing
    # The current Evaluation's, of a posting that is evaluated or closed; skip whenever a Deal
    # Breaker is violated
    recommendation: Recommendation | None
    # The questions a screened-out posting failed, in the order asked
    screening_failed: list[ScreeningFailureRead]


class PostingTabCounts(BaseModel):
    screened_in: int
    screened_out: int
    waiting_for_screening: int
    closed: int


class CompanyPostingsPageRead(EvaluationsUnderWay):
    items: list[CompanyPostingRead]
    total: int  # of the postings searched for, in the tab asked for
    page: int
    page_size: int
    counts: PostingTabCounts  # of the postings searched for
    stats: CompanyStats  # of all the company's postings, as read with these
