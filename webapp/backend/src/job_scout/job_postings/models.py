import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    String,
    UniqueConstraint,
    false,
    func,
    or_,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, column_property, mapped_column

from job_scout.db import Base
from job_scout.job_postings.extraction import WorkplaceType

# What JavaScript's `trim()` drops: the frontend tells a blank description by it
_BLANK = (
    "\t\n\v\f\r \u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a"
    "\u2028\u2029\u202f\u205f\u3000\ufeff"
)


class JobPosting(Base):
    """A Job Posting from any origin, in two layers.

    The envelope (source, company, title, location, description, dates) is set
    when the posting arrives. The extracted fields are filled by the LLM and
    stay null until extraction has run.

    Change a stored posting's title, location text or description only through
    `job_scout.applications.domain.update_text`, its update path, which keeps the content
    hash in step and applies the re-evaluation rule, or, for what a Pipeline pulled, through
    `job_scout.job_postings.domain.store_pulled`; a new posting's are set with
    `job_scout.job_postings.domain.set_text`.
    """

    __tablename__ = "job_postings"
    __table_args__ = (
        UniqueConstraint("ats", "ats_board", "ats_posting_id"),
        CheckConstraint(
            "(ats IS NULL) = (ats_board IS NULL) AND (ats IS NULL) = (ats_posting_id IS NULL)",
            name="ats_key_complete",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[uuid.UUID] = mapped_column(index=True)

    # Envelope
    source: Mapped[str]  # "manual", or the ATS's name
    source_posting_id: Mapped[str]  # the ATS's; generated for a Manual Entry
    company: Mapped[str]
    title: Mapped[str]
    location_text: Mapped[str | None]
    workplace_type: Mapped[WorkplaceType | None] = mapped_column(String)
    description: Mapped[str] = mapped_column()
    # Whether the description is more than whitespace, told by the database, so that a list can
    # say so without loading it. Loaded only when a query asks for it. Its start nearly always
    # settles it, and is much faster to read than the whole
    has_description: Mapped[bool] = column_property(
        or_(
            func.btrim(func.left(description, 100), _BLANK) != "",
            func.btrim(description, _BLANK) != "",
        ),
        deferred=True,
    )
    url: Mapped[str | None]  # a reference, never fetched
    pasted_text: Mapped[str | None]  # a Manual Entry's whole Clipping, kept next to it
    content_hash: Mapped[str]
    # How many times the content hash changed: work done on an earlier version is not the
    # current text's, even once the text is the same again
    content_version: Mapped[int] = mapped_column(default=0, server_default=text("0"))
    # When the ATS says it was published, unlike `created_at`, when Job Scout first saw it
    ats_published_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    last_seen_at: Mapped[datetime] = mapped_column(server_default=func.now())
    closed_at: Mapped[datetime | None]

    # Extracted fields: an `ExtractedFields`, null until extraction has run
    extracted_fields: Mapped[dict[str, Any] | None] = mapped_column(JSONB)

    # A Pipeline posting's; null for a Manual Entry
    ats: Mapped[str | None]
    ats_board: Mapped[str | None]
    ats_posting_id: Mapped[str | None]
    # As the ATS sent it. Large and only kept, so it is not loaded with the posting
    raw_ats_payload: Mapped[dict[str, Any] | None] = mapped_column(JSONB, deferred=True)
    # A Pipeline posting's latest Screening (see `screening`), null until it is screened: its
    # Screening Scores (a `ScreeningScores`), and the Target Title its title matched best
    screening_scores: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # Null for a Manual Entry, which skips Screening, and for a posting not screened yet
    screened_in: Mapped[bool | None]
    matched_target_title: Mapped[str | None]
    # The version of the Screening Rules that produced the scores, and what the Screening
    # read: the posting's content hash then, and the hash of what it read of those rules
    screening_rules_version_id: Mapped[int | None] = mapped_column(
        ForeignKey("screening_rules_versions.id")
    )
    # How many times what its Screening reads changed: its text, the Screening Rules or the
    # screening model. A Screening begun on an earlier version is not of what it is now, even
    # once all three are the same again
    screening_version: Mapped[int] = mapped_column(default=0, server_default=text("0"))
    screened_content_hash: Mapped[str | None]
    screened_rules_hash: Mapped[str | None]
    # The model that gave the scores, which mean something only by that model's thresholds
    screened_model: Mapped[str | None]
    # Whether it passes title and location only since the thresholds were loosened, so that
    # the Focus check it needs was never made: it is not screened in until it passes it
    focus_check_due: Mapped[bool] = mapped_column(default=False, server_default=false())
    # Whether the user asked to evaluate it whatever its Screening: it then goes on to its
    # extraction and Evaluation as if it screened in, through every later Screening and edit
    evaluate_anyway: Mapped[bool] = mapped_column(default=False, server_default=false())
    # Whether a Pipeline pulled it in the first pull of a company Discovery found during its
    # ATS's First Run: the automatic work on it belongs to that First Run
    in_first_run: Mapped[bool] = mapped_column(default=False, server_default=false())
    repost_of_id: Mapped[int | None] = mapped_column(ForeignKey("job_postings.id"))
    duplicate_of_id: Mapped[int | None] = mapped_column(ForeignKey("job_postings.id"))
