import hashlib
import json
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from difflib import SequenceMatcher
from typing import Any

from sqlalchemy import ColumnElement, and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from job_scout.job_postings.extraction import ExtractedFields, WorkplaceType
from job_scout.job_postings.models import JobPosting


def new_manual_entry(
    *,
    owner_id: uuid.UUID,
    company: str,
    title: str,
    location_text: str | None,
    workplace_type: WorkplaceType | None,
    description: str,
    url: str | None,
    pasted_text: str,
    extracted_fields: ExtractedFields,
) -> JobPosting:
    posting = JobPosting(
        owner_id=owner_id,
        source="manual",
        source_posting_id=str(uuid.uuid4()),
        company=company,
        workplace_type=workplace_type,
        url=url,
        pasted_text=pasted_text,
        extracted_fields=extracted_fields.model_dump(mode="json"),
    )
    set_text(posting, title=title, location_text=location_text, description=description)
    return posting


async def job_posting(
    session: AsyncSession, *, owner_id: uuid.UUID, job_posting_id: int
) -> JobPosting | None:
    return await session.scalar(
        select(JobPosting).where(JobPosting.id == job_posting_id, JobPosting.owner_id == owner_id)
    )


async def similar(
    session: AsyncSession, *, owner_id: uuid.UUID, company: str, title: str
) -> list[JobPosting]:
    """Stored postings from the same company, the most similar title first.

    Companies are the same when they differ only in case and whitespace, so all
    whitespace is dropped from both ("Ac me" is "ACME"). Titles are compared with
    runs of whitespace collapsed instead, since their words matter.
    """
    same_company = await session.scalars(
        select(JobPosting)
        .where(
            JobPosting.owner_id == owner_id,
            func.lower(func.regexp_replace(JobPosting.company, r"\s+", "", "g"))
            == "".join(company.split()).lower(),
        )
        .order_by(JobPosting.created_at.desc(), JobPosting.id.desc())
    )
    # A stable sort, so equally similar titles stay newest first
    return sorted(same_company, key=lambda posting: -_title_similarity(posting.title, title))


def _title_similarity(a: str, b: str) -> float:
    def normalise(text: str) -> str:
        return " ".join(text.split()).lower()

    return SequenceMatcher(None, normalise(a), normalise(b)).ratio()


async def lock(session: AsyncSession, posting: JobPosting) -> None:
    """Lock the posting until the transaction ends, reloading it, so what other concepts
    record about it (its Triage, its Application, its next Evaluation) is checked and
    changed by one transaction at a time."""
    await session.refresh(posting, with_for_update=True)


def cleared_for_evaluation() -> ColumnElement[bool]:
    """A Pipeline posting cleared for its extraction and Evaluation, in a query: its current
    text screened in (ADR 0002), or the user asked to evaluate it anyway. No other Pipeline
    posting is extracted or evaluated."""
    return or_(JobPosting.evaluate_anyway.is_(True), screened_in_on_its_text())


def is_cleared_for_evaluation(posting: JobPosting) -> bool:
    """Whether the Pipeline posting is cleared for its extraction and Evaluation (see
    `cleared_for_evaluation`)."""
    return posting.evaluate_anyway or is_screened_in_on_its_text(posting)


def screened_in_on_its_text() -> ColumnElement[bool]:
    """A Pipeline posting whose current text screened in, in a query, whatever the user asked.
    Never null, so that it can be negated: an edit leaves `screened_in` with no hash."""
    return and_(
        JobPosting.screened_in.is_(True),
        JobPosting.screened_content_hash.is_not_distinct_from(JobPosting.content_hash),
    )


def is_screened_in_on_its_text(posting: JobPosting) -> bool:
    """Whether the Pipeline posting's current text screened in (see `screened_in_on_its_text`)."""
    return posting.screened_in is True and posting.screened_content_hash == posting.content_hash


def awaits_screening() -> ColumnElement[bool]:
    """A Pipeline posting that waits for Screening, in a query: not screened on its current
    text yet, or no longer (its text, the Screening Rules or the model changed since, which
    leaves the old answer in `screened_in`), or due the Focus check it was never asked."""
    return or_(
        JobPosting.screened_content_hash.is_distinct_from(JobPosting.content_hash),
        JobPosting.focus_check_due,
    )


def is_awaiting_screening(posting: JobPosting) -> bool:
    """Whether the Pipeline posting waits for Screening (see `awaits_screening`)."""
    return posting.screened_content_hash != posting.content_hash or posting.focus_check_due


async def withdraw_screenings(session: AsyncSession, *, owner_id: uuid.UUID) -> None:
    """Make the Screening of every Pipeline posting of the owner's out of date, what Screening
    reads besides them having changed: none is cleared by it any longer, and the open ones are
    screened again. Closed ones too, so that one that reopens is screened first; what the
    Screening found stays shown meanwhile. A Screening under way is of an earlier version, and
    its result clears nothing. The caller holds the Screening settings locked for change."""
    pulled = and_(JobPosting.owner_id == owner_id, JobPosting.ats.is_not(None))
    # In the order every operation that locks several postings takes them
    await session.execute(
        select(JobPosting.id).where(pulled).order_by(JobPosting.id).with_for_update()
    )
    await session.execute(
        update(JobPosting)
        .where(pulled)
        .values(
            screening_version=JobPosting.screening_version + 1,
            screened_content_hash=None,
            focus_check_due=False,
        )
        .execution_options(synchronize_session=False)
    )


def close(posting: JobPosting, *, at: datetime | None = None) -> None:
    """Mark the posting closed (the role is filled, the posting is gone); it is never
    deleted. It closes now unless `at` says when; closing a closed posting keeps the date
    it first closed on."""
    if posting.closed_at is None:
        posting.closed_at = at or datetime.now(UTC)


def published_at(posting: JobPosting) -> datetime:
    """When the posting was published, as far as is known: when its ATS says, or else when
    Job Scout first saw it."""
    return posting.ats_published_at or posting.created_at


def reopen(posting: JobPosting) -> None:
    posting.closed_at = None


def set_text(
    posting: JobPosting, *, title: str, location_text: str | None, description: str
) -> None:
    """Set the posting's text, recomputing the content hash. A text that changed is a new
    version. A Pipeline posting's facts, read from the earlier text, are gone with it, until
    its text is read again (see `pipeline_extraction`), and its Screening is of no text it
    has, until it is screened again, even if the text is the same as one screened before;
    what the Screening found stays shown meanwhile. A Manual Entry's facts come from its
    Clipping, and stay. A stored posting's text changes only through its update path,
    `applications.update_text`, which calls this and applies the re-evaluation rule, or
    through `store_pulled`."""
    posting.title = title
    posting.location_text = location_text
    posting.description = description
    content_hash = _content_hash(title, location_text, description)
    if content_hash != posting.content_hash:
        posting.content_hash = content_hash
        posting.content_version = (posting.content_version or 0) + 1
        if posting.ats is not None:
            posting.extracted_fields = None
            posting.screening_version = (posting.screening_version or 0) + 1
            posting.screened_content_hash = None
            posting.focus_check_due = False


def _content_hash(title: str, location_text: str | None, description: str) -> str:
    text = json.dumps([title, location_text, description])
    return hashlib.sha256(text.encode()).hexdigest()


async def rename_board_company(
    session: AsyncSession, *, owner_id: uuid.UUID, ats: str, ats_board: str, company: str
) -> None:
    """Give every posting from one board, open or closed, the company name the user chose."""
    await session.execute(
        update(JobPosting)
        .where(
            JobPosting.owner_id == owner_id,
            JobPosting.ats == ats,
            JobPosting.ats_board == ats_board,
        )
        .values(company=company)
    )


@dataclass(frozen=True)
class PulledPosting:
    """A posting as a Pipeline read it from its board."""

    ats_posting_id: str
    title: str
    location_text: str | None
    workplace_type: WorkplaceType | None
    description: str
    url: str | None
    ats_published_at: datetime | None
    raw_payload: dict[str, Any]


@dataclass(frozen=True)
class Stored:
    """What storing a board's pulled postings came to."""

    new: int
    changed: int  # the content hash moved, so the Envelope was overwritten
    unchanged: int
    reopened: int  # closed ones that reappeared, changed or not


async def lock_board(
    session: AsyncSession, *, owner_id: uuid.UUID, ats: str, ats_board: str
) -> list[JobPosting]:
    """Every stored posting of the board, open or closed, locked until the transaction ends;
    in the order of their ids, as every operation that locks several takes them."""
    found = await session.scalars(
        select(JobPosting)
        .where(
            JobPosting.owner_id == owner_id,
            JobPosting.ats == ats,
            JobPosting.ats_board == ats_board,
        )
        .order_by(JobPosting.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return list(found)


def distinct(pulled: Iterable[PulledPosting]) -> list[PulledPosting]:
    """The postings a pull read, each once: the last of any the ATS listed more than once."""
    return list({posting.ats_posting_id: posting for posting in pulled}.values())


def store_pulled(
    session: AsyncSession,
    stored: Iterable[JobPosting],
    pulled: Sequence[PulledPosting],
    *,
    owner_id: uuid.UUID,
    ats: str,
    ats_board: str,
    company: str,
    now: datetime,
    in_first_run: bool = False,
) -> Stored:
    """Store the postings pulled from a board, given those it has `stored`, locked. A new one
    is added, belonging to a First Run when `in_first_run`; one whose content hash changed
    has its Envelope overwritten; an unchanged one is only seen again, with its latest raw
    payload. A closed one that reappears is reopened. None is evaluated: that waits for
    Screening (ADR 0002). The caller commits."""
    by_id = {posting.ats_posting_id: posting for posting in stored}
    new = changed = unchanged = reopened = 0
    for seen in distinct(pulled):
        posting = by_id.get(seen.ats_posting_id)
        if posting is None:
            posting = JobPosting(
                owner_id=owner_id,
                source=ats,
                source_posting_id=seen.ats_posting_id,
                company=company,
                ats=ats,
                ats_board=ats_board,
                ats_posting_id=seen.ats_posting_id,
                created_at=now,
                in_first_run=in_first_run,
            )
            _set_envelope(posting, seen)
            session.add(posting)
            new += 1
        elif posting.content_hash != _content_hash(
            seen.title, seen.location_text, seen.description
        ):
            _set_envelope(posting, seen)
            changed += 1
        else:
            unchanged += 1
        if posting.closed_at is not None:
            reopen(posting)
            reopened += 1
        posting.last_seen_at = now
        posting.raw_ats_payload = seen.raw_payload
    return Stored(new=new, changed=changed, unchanged=unchanged, reopened=reopened)


def _set_envelope(posting: JobPosting, seen: PulledPosting) -> None:
    set_text(
        posting,
        title=seen.title,
        location_text=seen.location_text,
        description=seen.description,
    )
    # The ATS's value or none: never one read out of a description since replaced
    posting.workplace_type = seen.workplace_type
    posting.url = seen.url
    posting.ats_published_at = seen.ats_published_at
