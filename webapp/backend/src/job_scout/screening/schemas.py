from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, Field

from job_scout.job_postings.models import JobPosting
from job_scout.llm_runs.models import RunStatus
from job_scout.llm_runs.schemas import LlmRunFailureRead
from job_scout.screening.domain import Backlog
from job_scout.screening.models import ScreeningRun
from job_scout.screening.questions import ScreeningScores
from job_scout.screening.tuning import Preview
from job_scout.settings.screening import (
    MODELS,
    DiscoveryThresholds,
    PostingThresholds,
    ScreeningSettings,
)

# The score a question must reach, from 0 to 1
Threshold = Annotated[float, Field(ge=0, le=1)]


class PostingThresholdsBody(BaseModel, from_attributes=True):
    """The score each question about a posting must reach to pass; a Focus's, that of the
    best of the Focuses asked."""

    title: Threshold
    location: Threshold
    focus: Threshold

    def thresholds(self) -> PostingThresholds:
        return PostingThresholds(title=self.title, location=self.location, focus=self.focus)


class DiscoveryThresholdsBody(BaseModel, from_attributes=True):
    """The score at which each question about a board Discovery found rejects it: whether it
    is an Aggregator's, or an IT Services Firm's."""

    aggregator: Threshold
    it_services: Threshold

    def thresholds(self) -> DiscoveryThresholds:
        return DiscoveryThresholds(aggregator=self.aggregator, it_services=self.it_services)


class ScreeningModelRead(BaseModel, from_attributes=True):
    """A model Screening may call, with thresholds for its scores."""

    model: str
    posting: PostingThresholdsBody
    discovery: DiscoveryThresholdsBody

    @classmethod
    def of(cls, settings: ScreeningSettings) -> "ScreeningModelRead":
        return cls.model_validate(settings)


class ScreeningRead(BaseModel):
    """How Screening stands: the model it calls on Google's Gemini Decisions API and the
    thresholds of its scores, whether it can run, and the unscreened backlog."""

    model: str
    posting_thresholds: PostingThresholdsBody
    # For the boards Discovery finds from now on
    discovery_thresholds: DiscoveryThresholdsBody
    # Every model it may call, each with the thresholds the app ships for it
    models: list[ScreeningModelRead]
    has_google_key: bool  # without one, nothing is screened: Screening runs on Google
    # Whether that key is on Google's paid tier, whose pace Screening then keeps; false without one
    google_paid_tier: bool
    has_rules: bool  # a Target Title and an Acceptable Location to screen against
    # Open Pipeline postings with no Screening yet, one out of date, or a Focus check due, and
    # of them those with none yet
    waiting: int
    unscreened: int

    @classmethod
    def of(cls, backlog: Backlog) -> "ScreeningRead":
        saved = ScreeningModelRead.of(backlog.settings)
        return cls(
            model=saved.model,
            posting_thresholds=saved.posting,
            discovery_thresholds=saved.discovery,
            models=[ScreeningModelRead.of(each) for each in MODELS.values()],
            has_google_key=backlog.has_google_key,
            google_paid_tier=backlog.google_paid_tier,
            has_rules=backlog.has_rules,
            waiting=backlog.waiting,
            unscreened=backlog.unscreened,
        )


class ScreeningRunRead(BaseModel):
    """One Screening run of a posting, as it was recorded. The thresholds that decided it were
    not, so nothing here says them."""

    id: int
    status: RunStatus
    failure: LlmRunFailureRead | None  # why it failed
    queued_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    model: str | None  # the one that answered, else the one it was queued with
    # Whether it asked the Focuses alone, its title and location scores being an earlier run's
    focus_only: bool
    # Once done
    scores: ScreeningScores | None
    matched_target_title: str | None  # null too when the title matched no Target Title
    # What it came to then; null for a run whose posting, Screening Rules or model changed
    # while it ran, which decided nothing
    screened_in: bool | None

    @classmethod
    def of(cls, run: ScreeningRun, *, focus_only: bool) -> "ScreeningRunRead":
        return cls(
            id=run.id,
            status=run.status,
            failure=LlmRunFailureRead.of(run),
            queued_at=run.queued_at,
            started_at=run.started_at,
            finished_at=run.finished_at,
            model=run.model or run.requested_model,
            focus_only=focus_only,
            scores=None
            if run.screening_scores is None
            else ScreeningScores.model_validate(run.screening_scores),
            matched_target_title=run.matched_target_title,
            screened_in=run.screened_in,
        )


class ScreeningTodayRead(BaseModel):
    """How a posting's Screening stands now, and the thresholds its scores are compared with,
    which may differ from those that decided it."""

    model: str  # that screens now
    thresholds: PostingThresholdsBody  # for the scores of that model
    # The model that gave the scores the posting has, null while it has none: today's
    # thresholds mean nothing for those of another
    scores_model: str | None
    # Whether the posting's text, the Screening Rules or the model changed since those scores
    outdated: bool
    latest_status: RunStatus | None  # of its latest run; null when it was never screened

    @classmethod
    def of(
        cls, posting: JobPosting, settings: ScreeningSettings, latest_status: RunStatus | None
    ) -> "ScreeningTodayRead":
        has_scores = posting.screening_scores is not None
        return cls(
            model=settings.model,
            thresholds=PostingThresholdsBody.model_validate(settings.posting),
            scores_model=posting.screened_model if has_scores else None,
            outdated=has_scores and posting.screened_content_hash != posting.content_hash,
            latest_status=latest_status,
        )


class ScreeningModelSave(BaseModel):
    model: str = Field(examples=["gemini-decision-2"])


class PostingThresholdsSave(PostingThresholdsBody):
    """New posting thresholds, for the model they were chosen for."""

    model: str = Field(examples=["gemini-decision-2"])
    # The postings whose new Focus check the user confirmed: the preview's `focus_checks`
    confirmed_focus_checks: list[int] = []


class DiscoveryThresholdsSave(DiscoveryThresholdsBody):
    """New Discovery thresholds, for the model they were chosen for."""

    model: str = Field(examples=["gemini-decision-2"])


class ThresholdsPreviewRead(BaseModel, from_attributes=True):
    """What saving posting thresholds would do to the open Pipeline postings, from the scores
    they have."""

    model: str
    # Pass title and location, and do not by the saved thresholds
    newly_pass: int
    # Screen in at once, on the scores they have
    screen_in: int
    # Screened in until now
    screen_out: int
    # The postings that need a new Focus check before they can screen in, by id
    focus_checks: list[int]
    # Those that wait for a Focus check already, and still would
    focus_checks_waiting: int
    # Newly pass, but have no description to check a Focus against until it is fetched
    need_description: int
    # To be screened anyway, by the thresholds saved then: counted in none of the others
    to_screen: int
    # Whether the Google key is on Google's paid tier, which the cost goes by
    google_paid_tier: bool
    # About what the new Focus checks would cost, in dollars, their Evaluations apart: 0 on
    # Google's free tier; else null while the model has no price
    focus_checks_cost: float | None

    @classmethod
    def of(cls, preview: Preview) -> "ThresholdsPreviewRead":
        return cls.model_validate(preview)
