"""The model Screening and the Discovery board check share on Google's Gemini Decisions API,
and the threshold each of their questions' scores must reach.

A threshold means something only for the model it was measured on, so the two are saved
together: switching the model puts every threshold back to those shipped with the app for the
new one. Without a choice of the owner's, both are the app's default.

Whoever acts on them (a Screening run as it starts, and as it stores its result) reads them
locked, and whoever changes them locks them for change, with what the change does to the
postings, so that no result is judged by settings from before a change: see `read` and
`lock_for_change`. That lock comes after any on a price, a wait or a run, and before any on a
posting.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from job_scout.settings.models import ScreeningModel

# The questions that gate a posting: it screens in when it passes each that applies to it
type ScreeningQuestion = Literal["title", "location", "focus"]


@dataclass(frozen=True)
class PostingThresholds:
    """The score each question about a posting must reach to pass."""

    title: float
    location: float
    focus: float

    def of(self, question: ScreeningQuestion) -> float:
        match question:
            case "title":
                return self.title
            case "location":
                return self.location
            case "focus":
                return self.focus


@dataclass(frozen=True)
class DiscoveryThresholds:
    """The score at which each question about a board Discovery found rejects it. They apply
    to the boards checked from then on: a board is decided once."""

    aggregator: float
    it_services: float


@dataclass(frozen=True)
class ScreeningSettings:
    model: str
    posting: PostingThresholds
    discovery: DiscoveryThresholds
    model_chosen_at: datetime | None = None  # None while it was never switched


# The models the owner may choose, each with its shipped thresholds, measured on the same
# labelled postings and boards: gemini-decision-2's in #108, gemini-decision-1's in #98 (for
# the title wording the app asks) and #102. A model comes in only with its own
MODELS: dict[str, ScreeningSettings] = {
    each.model: each
    for each in (
        ScreeningSettings(
            model="gemini-decision-2",
            posting=PostingThresholds(title=0.5, location=0.4, focus=0.2),
            discovery=DiscoveryThresholds(aggregator=0.4, it_services=0.7),
        ),
        ScreeningSettings(
            model="gemini-decision-1",
            posting=PostingThresholds(title=0.3, location=0.4, focus=0.1),
            discovery=DiscoveryThresholds(aggregator=0.4, it_services=0.7),
        ),
    )
}

# Unless the owner chose another: chosen over gemini-decision-1 on the same labelled postings
# (#108)
SCREENING_MODEL = "gemini-decision-2"


async def read(
    session: AsyncSession, *, owner_id: uuid.UUID, lock: bool = False
) -> ScreeningSettings:
    """The owner's screening model and thresholds as they are now. With `lock`, they do not
    change until the transaction ends, though others may read them."""
    if lock:
        await session.execute(select(func.pg_advisory_xact_lock_shared(_lock_key(owner_id))))
    row = await _row(session, owner_id)
    if row is None:
        return MODELS[SCREENING_MODEL]
    return ScreeningSettings(
        model=row.model,
        posting=PostingThresholds(
            title=row.title_threshold, location=row.location_threshold, focus=row.focus_threshold
        ),
        discovery=DiscoveryThresholds(
            aggregator=row.aggregator_threshold, it_services=row.it_services_threshold
        ),
        model_chosen_at=row.model_chosen_at,
    )


async def lock_for_change(session: AsyncSession, *, owner_id: uuid.UUID) -> None:
    """Wait for whoever reads the settings with a lock, and keep others from doing so until
    the transaction ends."""
    await session.execute(select(func.pg_advisory_xact_lock(_lock_key(owner_id))))


async def save(session: AsyncSession, settings: ScreeningSettings, *, owner_id: uuid.UUID) -> None:
    """Make these the owner's; uncommitted, the settings locked for change by the caller."""
    row = await _row(session, owner_id)
    if row is None:
        row = ScreeningModel(owner_id=owner_id)
        session.add(row)
    row.model = settings.model
    row.model_chosen_at = settings.model_chosen_at
    row.title_threshold = settings.posting.title
    row.location_threshold = settings.posting.location
    row.focus_threshold = settings.posting.focus
    row.aggregator_threshold = settings.discovery.aggregator
    row.it_services_threshold = settings.discovery.it_services


async def _row(session: AsyncSession, owner_id: uuid.UUID) -> ScreeningModel | None:
    return await session.scalar(
        select(ScreeningModel)
        .where(ScreeningModel.owner_id == owner_id)
        .execution_options(populate_existing=True)
    )


def _lock_key(owner_id: uuid.UUID) -> ColumnElement[int]:
    return func.hashtextextended(f"screening-settings:{owner_id}", 0)
