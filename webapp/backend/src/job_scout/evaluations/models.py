from datetime import datetime
from typing import Any

from sqlalchemy import ForeignKey, String, false, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from job_scout.db import Base
from job_scout.evaluations.prompt import Recommendation
from job_scout.llm_runs.models import LlmRun, RunStatus, failure_complete
from job_scout.user_inputs.models import DealBreakerSetVersion, DocumentVersion


class Evaluation(Base, LlmRun):
    """One Evaluation of a Job Posting: a row per run, kept as history.

    Each is an LLM run (see `llm_runs`): queued, running while the worker calls
    the LLM, then done with the checked result, or failed (not evaluated) with the
    reason. The current Evaluation of a posting is its latest done one. What it
    was made with (model, prompt and input versions, the posting's content hash)
    is recorded when it runs.
    """

    __tablename__ = "evaluations"
    __table_args__ = (failure_complete(),)

    task_name = "evaluate"

    job_posting_id: Mapped[int] = mapped_column(ForeignKey("job_postings.id"), index=True)
    status: Mapped[RunStatus] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())

    # What it was made with, besides the model and prompt
    career_profile_version_id: Mapped[int | None] = mapped_column(
        ForeignKey("document_versions.id")
    )
    career_profile_version: Mapped[DocumentVersion | None] = relationship(
        foreign_keys=[career_profile_version_id], lazy="selectin"
    )
    preferences_version_id: Mapped[int | None] = mapped_column(ForeignKey("document_versions.id"))
    preferences_version: Mapped[DocumentVersion | None] = relationship(
        foreign_keys=[preferences_version_id], lazy="selectin"
    )
    deal_breaker_set_version_id: Mapped[int | None] = mapped_column(
        ForeignKey("deal_breaker_set_versions.id")
    )
    deal_breaker_set_version: Mapped[DealBreakerSetVersion | None] = relationship(lazy="selectin")
    content_hash: Mapped[str | None]  # the posting's, when it was evaluated
    content_version: Mapped[int | None]  # the posting's text version, when it was evaluated
    # Whether it was asked for only as the Evaluation of a Pipeline posting's text that
    # screened in: wanted only while that text is the posting's and still screens in (see
    # `applications.rerun_unacted`); one the user asks for of the posting itself is not
    for_screened_text: Mapped[bool] = mapped_column(default=False, server_default=false())

    # Once done: the checked result, with where each quote was found, and the hard gate
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    recommendation: Mapped[Recommendation | None] = mapped_column(String)  # gated
    llm_recommendation: Mapped[Recommendation | None] = mapped_column(String)
    disqualified_but_recommended: Mapped[bool | None]
