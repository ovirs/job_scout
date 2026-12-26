"""Discovery's rejection gate, as a Watchlist entry keeps it: whether the entry's board is
still to be checked, and what was decided on it. How a board is checked is in `board_checks`.

Only a company Discovery found is checked, on its first pull, before anything of its board is
stored. Its board is decided once: whatever Settings, the Screening Rules or the user change
later, the decision stays as it was made, with the evidence it was made on. The user's word
goes before it: a company they pasted, or added anyway, is never checked.

`applies` is the one rule on that, and `still_to_check` the same in SQL. Whoever acts on it holds
the entry locked.
"""

from datetime import datetime
from typing import Literal

from pydantic import AwareDatetime, BaseModel
from sqlalchemy import ColumnElement, and_

from job_scout.watchlist.models import WatchlistEntry

# The rules a board can break without the screening model being asked
type Rule = Literal["test_board", "agency_wording"]


class BoardScores(BaseModel):
    """What the screening model gave a board, from 0 to 1, and the thresholds that decided on
    it, which Settings held as its check began. A score that reaches its threshold rejects."""

    model: str
    aggregator_score: float
    aggregator_threshold: float
    it_services_score: float
    it_services_threshold: float

    @property
    def aggregator(self) -> bool:
        return self.aggregator_score >= self.aggregator_threshold

    @property
    def it_services(self) -> bool:
        return self.it_services_score >= self.it_services_threshold


class BoardDecision(BaseModel):
    """What was decided on a board: by a rule it broke, or by its scores."""

    outcome: Literal["accepted", "rejected"]
    decided_at: AwareDatetime
    pull_id: str  # the pull it was decided on
    # The rule it broke, and what broke it; null when the screening model's scores decided
    rule: Rule | None = None
    finding: str | None = None
    scores: BoardScores | None = None

    @classmethod
    def by_rule(
        cls, rule: Rule, finding: str, *, pull_id: str, decided_at: datetime
    ) -> "BoardDecision":
        return cls(
            outcome="rejected",
            decided_at=decided_at,
            pull_id=pull_id,
            rule=rule,
            finding=finding,
        )

    @classmethod
    def by_scores(
        cls, scores: BoardScores, *, pull_id: str, decided_at: datetime
    ) -> "BoardDecision":
        return cls(
            outcome="rejected" if scores.aggregator or scores.it_services else "accepted",
            decided_at=decided_at,
            pull_id=pull_id,
            scores=scores,
        )

    def reason(self) -> str | None:
        """Why the board was rejected, as the user reads it; None when it was accepted."""
        if self.outcome == "accepted":
            return None
        if self.scores is None:
            label = "Test board" if self.rule == "test_board" else "Agency wording"
            return f"{label}: {self.finding}."
        scores = self.scores
        reached = [
            f"{label}: scored {score:.2f}, and {threshold:g} or more is rejected."
            for label, broken, score, threshold in (
                (
                    "Aggregator",
                    scores.aggregator,
                    scores.aggregator_score,
                    scores.aggregator_threshold,
                ),
                (
                    "IT Services Firm",
                    scores.it_services,
                    scores.it_services_score,
                    scores.it_services_threshold,
                ),
            )
            if broken
        ]
        return " ".join(reached)


def applies(entry: WatchlistEntry) -> bool:
    """Whether the entry's board is still to be checked, and nothing of it to be stored before
    it is: Discovery found the company, no pull of it was ingested, nothing is decided, and
    the user neither removed it nor asked for it by themselves."""
    return (
        entry.origin == "discovery"
        and entry.last_snapshot_pull_id is None
        and entry.board_decision is None
        and not entry.gate_waived
        and entry.deleted_at is None
    )


def still_to_check() -> ColumnElement[bool]:
    """`applies`, of the entries a query reads."""
    return and_(
        WatchlistEntry.origin == "discovery",
        WatchlistEntry.last_snapshot_pull_id.is_(None),
        WatchlistEntry.board_decision.is_(None),
        ~WatchlistEntry.gate_waived,
        WatchlistEntry.deleted_at.is_(None),
    )


def decision(entry: WatchlistEntry) -> BoardDecision | None:
    if entry.board_decision is None:
        return None
    return BoardDecision.model_validate(entry.board_decision)


def decide(entry: WatchlistEntry, made: BoardDecision) -> None:
    """Keep the decision on the entry, and its company off the Watchlist if it is rejected;
    nothing when its board is no longer to be checked: decided already, or the user pasted or
    removed the company meanwhile. The caller holds the entry locked, and commits."""
    if not applies(entry):
        return
    entry.board_decision = made.model_dump(mode="json")
    if made.outcome == "rejected":
        entry.status = "rejected_by_discovery"


def rejected_on(entry: WatchlistEntry, pull_id: str) -> bool:
    """Whether the company was rejected on this pull, so that nothing of it is ever stored:
    not even when it is sent again after the user added the company anyway, which is for the
    pulls that follow."""
    made = decision(entry)
    return made is not None and made.outcome == "rejected" and made.pull_id == pull_id
