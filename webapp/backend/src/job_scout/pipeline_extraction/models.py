from typing import Any

from sqlalchemy import ForeignKey, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from job_scout.db import Base
from job_scout.llm_runs.models import LlmRun, RunStatus, failure_complete


class PipelineExtraction(Base, LlmRun):
    """One Pipeline Extraction of a Pipeline posting that screened in: an LLM run (see
    `llm_runs`), automatic unless the user asked to evaluate the posting anyway, a row per run,
    kept as history.

    The text it reads is recorded as it is queued, and again as it starts, when it reads the
    posting afresh. Once done, the facts it read are stored on the posting too, as long as
    its text is still the one read.
    """

    __tablename__ = "pipeline_extractions"
    __table_args__ = (failure_complete(),)

    task_name = "extract_pipeline_posting"

    job_posting_id: Mapped[int] = mapped_column(ForeignKey("job_postings.id"), index=True)
    status: Mapped[RunStatus] = mapped_column(String)
    content_hash: Mapped[str]  # the posting's, when it was read
    content_version: Mapped[int]  # the posting's text version, when it was queued and read

    # Once done: the facts read (an `ExtractedFields`)
    extracted_fields: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
