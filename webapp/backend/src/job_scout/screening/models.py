from typing import Any

from sqlalchemy import ForeignKey, String, false
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from job_scout.db import Base
from job_scout.llm_runs.models import LlmRun, RunStatus, failure_complete


class ScreeningRun(Base, LlmRun):
    """One Screening of a Pipeline posting on Google's Gemini Decisions API: an LLM run (see
    `llm_runs`), always automatic, a row per run, kept as history.

    What it screens is recorded as it is queued, and again as it starts, when it reads the
    posting and the current Screening Rules afresh. Once done, its scores are stored on the
    posting as its latest Screening, unless what it read has changed since.
    """

    __tablename__ = "screening_runs"
    __table_args__ = (failure_complete(),)

    task_name = "screen_job_posting"

    job_posting_id: Mapped[int] = mapped_column(ForeignKey("job_postings.id"), index=True)
    status: Mapped[RunStatus] = mapped_column(String)

    # What it screens: the posting's content hash, the Screening Rules version and the hash
    # of what Screening reads of it
    content_hash: Mapped[str]
    # The posting's; null on a run from before it was kept, and on a failed one that no longer
    # holds back the Focus check the user confirmed since
    screening_version: Mapped[int | None]
    screening_rules_version_id: Mapped[int] = mapped_column(
        ForeignKey("screening_rules_versions.id")
    )
    rules_hash: Mapped[str]
    # Whether it has only the Focuses to ask, the title and location scores the posting has
    # being still good: a Focus check that loosened thresholds called for, or its own first
    # request answered
    focus_only: Mapped[bool] = mapped_column(default=False, server_default=false())
    # Whether it asked the Focuses alone, its title and location scores being an earlier run's,
    # which `focus_only` does not tell from its own; null before it starts, and on a run from
    # before this was kept
    focuses_alone: Mapped[bool | None]

    # Once done: its Screening Scores (a `ScreeningScores`), and what they came to
    screening_scores: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    screened_in: Mapped[bool | None]
    matched_target_title: Mapped[str | None]
