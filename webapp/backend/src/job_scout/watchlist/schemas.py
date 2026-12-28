from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints

from job_scout.ats_registry.registry import BY_NAME
from job_scout.searches.models import Search
from job_scout.watchlist import gate, logos
from job_scout.watchlist.gate import BoardDecision, BoardScores, Rule
from job_scout.watchlist.models import Origin, PullStatus, Status, WatchlistEntry


class WatchlistAdd(BaseModel):
    url: Annotated[str, Field(min_length=1, pattern=r"\S")]  # a board's URL or a posting's


class WatchlistRename(BaseModel):
    company_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class DiscoveringSearchRead(BaseModel):
    """The Search that found an entry Discovery added."""

    id: int
    target_title: str
    location_word: str


class BoardDecisionRead(BaseModel):
    """What Discovery's rejection gate decided on the company's board, once, and by what: kept
    as it was made, whatever changed since."""

    outcome: Literal["accepted", "rejected"]
    decided_at: datetime
    reason: str | None  # why it was rejected, as the user reads it
    rule: Rule | None  # the rule the board broke; null when its scores decided
    scores: BoardScores | None  # with the model and the thresholds used; null for a rule

    @classmethod
    def of(cls, made: BoardDecision) -> "BoardDecisionRead":
        return cls(
            outcome=made.outcome,
            decided_at=made.decided_at,
            reason=made.reason(),
            rule=made.rule,
            scores=made.scores,
        )


class WatchlistEntryRead(BaseModel):
    id: int
    ats: str
    ats_label: str  # the ATS as the user reads it
    ats_board: str
    company_name: str
    user_renamed: bool
    origin: Origin
    added_at: datetime
    # The Search that found it, and when; null unless Discovery added it
    discovered_by: DiscoveringSearchRead | None
    discovered_at: datetime | None
    verified: bool
    status: Status
    # Null when its board is still to be checked, or never is, as the user pasted the company
    board_decision: BoardDecisionRead | None
    last_pull_at: datetime | None  # null before the first pull
    last_pull_status: PullStatus | None
    # Why it failed, what the ATS said when it put it off, or why the board was not checked
    last_pull_error: str | None
    # Where its logo is, another URL once the image changed; null when it has none
    logo_url: str | None

    @classmethod
    def of(
        cls, entry: WatchlistEntry, found_by: dict[int, Search], logo_versions: dict[int, str]
    ) -> "WatchlistEntryRead":
        """The entry; `found_by` holds the Search that found it, by id, if one did, and
        `logo_versions` the version of its logo, by the entry's id, if it has one."""
        search = (
            None
            if entry.discovered_by_search_id is None
            else found_by.get(entry.discovered_by_search_id)
        )
        made = gate.decision(entry)
        return cls(
            id=entry.id,
            ats=entry.ats,
            ats_label=BY_NAME[entry.ats].label if entry.ats in BY_NAME else entry.ats,
            ats_board=entry.ats_board,
            company_name=entry.company_name,
            user_renamed=entry.user_renamed,
            origin=entry.origin,
            added_at=entry.added_at,
            discovered_by=None
            if search is None
            else DiscoveringSearchRead(
                id=search.id, target_title=search.target_title, location_word=search.location_word
            ),
            discovered_at=entry.discovered_at,
            verified=entry.verified,
            status=entry.status,
            board_decision=None if made is None else BoardDecisionRead.of(made),
            last_pull_at=entry.last_pull_at,
            last_pull_status=entry.last_pull_status,
            last_pull_error=entry.last_pull_error,
            logo_url=None
            if (version := logo_versions.get(entry.id)) is None
            else logos.url(entry.id, version),
        )
