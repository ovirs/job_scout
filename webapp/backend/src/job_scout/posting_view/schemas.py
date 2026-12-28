from datetime import datetime
from typing import Any, Literal, Self

from pydantic import BaseModel

from job_scout.applications.models import Application
from job_scout.applications.schemas import ApplicationBriefRead
from job_scout.evaluations import domain as evaluations
from job_scout.evaluations.models import Evaluation
from job_scout.evaluations.prompt import Recommendation
from job_scout.job_postings.extraction import ExtractedFields, WorkplaceType
from job_scout.job_postings.models import JobPosting
from job_scout.llm_runs.models import RunStatus
from job_scout.llm_runs.schemas import LlmRunFailureRead
from job_scout.screening.questions import ScreeningScores
from job_scout.screening.schemas import ScreeningTodayRead
from job_scout.settings.screening import PostingThresholds, ScreeningQuestion
from job_scout.triage.models import Triage
from job_scout.triage.schemas import TriageRead


class ViolatedDealBreakerRead(BaseModel):
    deal_breaker_id: int
    deal_breaker_text: str
    evidence: list[str]


class EvaluationBriefRead(BaseModel):
    """What a list row shows of a posting's current (latest done) Evaluation."""

    id: int
    score: int
    recommendation: Recommendation  # skip whenever a Deal Breaker is violated
    llm_recommendation: Recommendation  # the LLM's own
    summary: str
    disqualified_but_recommended: bool
    violated_deal_breakers: list[ViolatedDealBreakerRead]
    outdated: bool  # the posting's text changed since
    # Whether it quotes a name the company no longer has: renaming it on the Watchlist outdates
    # no Evaluation
    quotes_former_company: bool

    @classmethod
    def of(cls, run: Evaluation, posting: JobPosting) -> "EvaluationBriefRead":
        result = evaluations.checked_result(run)
        assert result is not None and run.recommendation and run.llm_recommendation
        texts = evaluations.deal_breaker_texts(run.deal_breaker_set_version)
        return cls(
            id=run.id,
            score=result.score,
            recommendation=run.recommendation,
            llm_recommendation=run.llm_recommendation,
            summary=result.summary,
            disqualified_but_recommended=bool(run.disqualified_but_recommended),
            violated_deal_breakers=[
                ViolatedDealBreakerRead(
                    deal_breaker_id=verdict.deal_breaker_id,
                    deal_breaker_text=texts[verdict.deal_breaker_id],
                    evidence=verdict.evidence,
                )
                for verdict in result.deal_breaker_verdicts
                if verdict.verdict == "violated"
            ],
            outdated=bool(evaluations.outdated(run, posting)),
            quotes_former_company=evaluations.quotes_former_company(result, posting),
        )


class ScreeningFailureRead(BaseModel):
    """A Screening question the posting failed: its score, below the threshold it needed;
    a Focus's, the best of the Focuses asked."""

    question: ScreeningQuestion
    score: float
    threshold: float

    @classmethod
    def all_of(
        cls, scores: ScreeningScores | None, thresholds: PostingThresholds | None
    ) -> "list[ScreeningFailureRead]":
        """The questions these scores fail by the thresholds, in the order asked."""
        if scores is None or thresholds is None:
            return []
        return [
            cls(question=question, score=score, threshold=thresholds.of(question))
            for question, score in scores.failed(thresholds).items()
        ]


# The step of its automatic work a posting waits for, on its way to its Evaluation
WaitingStep = Literal["screening", "extraction", "evaluation"]


class JobPostingCommonRead(BaseModel):
    """What a posting shows wherever it appears: everything but its long texts."""

    id: int
    source: str
    title: str
    company: str
    location_text: str | None
    workplace_type: WorkplaceType | None
    url: str | None
    ats_published_at: datetime | None  # when the ATS says it was published
    created_at: datetime  # when Job Scout first saw it
    last_seen_at: datetime
    closed_at: datetime | None
    extracted_fields: ExtractedFields | None
    # A Pipeline posting's latest Screening; null for a Manual Entry, and until it is screened
    screened_in: bool | None
    screening_scores: ScreeningScores | None
    matched_target_title: str | None  # null too when the title matched no Target Title
    screening_rules_version_id: int | None
    # The questions its latest Screening failed, by the owner's thresholds, in the order
    # asked; none when it screened in, or is not screened
    screening_failed: list[ScreeningFailureRead]
    # Whether it waits for a Focus check, its title and location passing only since the
    # thresholds were loosened: screened out until it passes it
    focus_check_due: bool
    # Whether the user asked to evaluate it whatever its Screening
    evaluate_anyway: bool
    # The step of its way to an Evaluation of its current text that waits off the queue, for a
    # Monthly Cap say (see `waits`), which the user can go past by asking to evaluate it now;
    # null when none does
    waits_for: WaitingStep | None
    evaluation_status: RunStatus | None  # the latest Evaluation's; null before any
    evaluation_failure: LlmRunFailureRead | None  # why the latest was not evaluated
    evaluation: EvaluationBriefRead | None  # the current one; null until one is done
    triage: TriageRead | None  # null while untriaged
    application: ApplicationBriefRead | None  # the live one; null while there is none

    @classmethod
    def of(
        cls,
        posting: JobPosting,
        latest_evaluation: Evaluation | None,
        *,
        current_evaluation: Evaluation | None = None,
        triage: Triage | None = None,
        application: Application | None = None,
        thresholds: PostingThresholds | None = None,
        waits_for: WaitingStep | None = None,
    ) -> Self:
        latest = latest_evaluation
        scores = (
            None
            if posting.screening_scores is None
            else ScreeningScores.model_validate(posting.screening_scores)
        )
        return cls(
            id=posting.id,
            source=posting.source,
            title=posting.title,
            company=posting.company,
            location_text=posting.location_text,
            workplace_type=posting.workplace_type,
            url=posting.url,
            ats_published_at=posting.ats_published_at,
            created_at=posting.created_at,
            last_seen_at=posting.last_seen_at,
            closed_at=posting.closed_at,
            extracted_fields=posting.extracted_fields,
            screened_in=posting.screened_in,
            screening_scores=scores,
            matched_target_title=posting.matched_target_title,
            screening_rules_version_id=posting.screening_rules_version_id,
            screening_failed=ScreeningFailureRead.all_of(scores, thresholds),
            focus_check_due=posting.focus_check_due,
            evaluate_anyway=posting.evaluate_anyway,
            waits_for=waits_for,
            evaluation_status=None if latest is None else latest.status,
            evaluation_failure=None if latest is None else LlmRunFailureRead.of(latest),
            evaluation=None
            if current_evaluation is None
            else EvaluationBriefRead.of(current_evaluation, posting),
            triage=None if triage is None else TriageRead.of(triage),
            application=None if application is None else ApplicationBriefRead.of(application),
            **cls._of_its_texts(posting),
        )

    @classmethod
    def _of_its_texts(cls, posting: JobPosting) -> dict[str, Any]:
        """The fields a schema adds to the common ones, from the posting's long texts."""
        return {}


class JobPostingListItemRead(JobPostingCommonRead):
    """A posting on a list, which its long texts would only weigh down."""

    has_description: bool  # false while its description is blank

    @classmethod
    def _of_its_texts(cls, posting: JobPosting) -> dict[str, Any]:
        return {"has_description": posting.has_description}


class JobPostingRead(JobPostingCommonRead):
    """A posting with its full text."""

    description: str
    pasted_text: str | None  # a Manual Entry's whole Clipping

    @classmethod
    def _of_its_texts(cls, posting: JobPosting) -> dict[str, Any]:
        return {"description": posting.description, "pasted_text": posting.pasted_text}


class JobPostingDetailRead(JobPostingRead):
    """A posting by itself, as its own page shows it."""

    # Where the browser gets the logo of its company on the Watchlist, by the posting's board;
    # null for a Manual Entry, and when the company is not on it or has no logo
    company_logo_url: str | None
    screening_today: ScreeningTodayRead  # beside the scores it has, if any
