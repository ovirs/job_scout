from pydantic import BaseModel

from job_scout.screening.domain import Backlog


class ScreeningRead(BaseModel):
    """How Screening stands: the model it calls on Google's Gemini Decisions API, whether it
    can run, and the unscreened backlog."""

    model: str
    has_google_key: bool  # without one, nothing is screened: Screening runs on Google
    has_rules: bool  # a Target Title and an Acceptable Location to screen against
    # Open Pipeline postings with no Screening yet, or one out of date, and of them those
    # with none yet
    waiting: int
    unscreened: int

    @classmethod
    def of(cls, backlog: Backlog) -> "ScreeningRead":
        return cls(
            model=backlog.model,
            has_google_key=backlog.has_google_key,
            has_rules=backlog.has_rules,
            waiting=backlog.waiting,
            unscreened=backlog.unscreened,
        )
