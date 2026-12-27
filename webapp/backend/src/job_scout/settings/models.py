import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy import String, UniqueConstraint, false
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from job_scout.db import Base
from job_scout.llm.interface import Provider, Step


class ProviderKey(Base):
    """The owner's API key for one Provider, as plain text (ADR 0006). It never leaves the
    backend in full. Replacing it overwrites the row."""

    __tablename__ = "provider_keys"
    __table_args__ = (UniqueConstraint("owner_id", "provider"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[uuid.UUID] = mapped_column(index=True)
    provider: Mapped[Provider] = mapped_column(String)
    api_key: Mapped[str]
    saved_at: Mapped[datetime]
    # Whether the project behind the key is on Google's paid tier, as the owner says: it sets the
    # pace of Decisions calls, and whether they cost anything. Kept when the key is replaced;
    # means nothing for another Provider
    paid_tier: Mapped[bool] = mapped_column(default=False, server_default=false())


# The most each Provider may cost in a calendar month (UTC), in dollars, unless the owner says
DEFAULT_MONTHLY_CAP = Decimal(25)


class ProviderCap(Base):
    """The owner's Monthly Cap on a Provider, in dollars, when they chose one: null turns it
    off. Without a row, `DEFAULT_MONTHLY_CAP`."""

    __tablename__ = "provider_caps"
    __table_args__ = (UniqueConstraint("owner_id", "provider"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[uuid.UUID] = mapped_column(index=True)
    provider: Mapped[Provider] = mapped_column(String)
    monthly_cap: Mapped[Decimal | None]


# The most First Runs may cost, all together, in dollars, unless the owner says
DEFAULT_FIRST_RUN_BUDGET = Decimal(75)


class FirstRunBudget(Base):
    """The owner's First Run Budget, in dollars, when they chose one: null turns it off.
    Without a row, `DEFAULT_FIRST_RUN_BUDGET`."""

    __tablename__ = "first_run_budgets"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[uuid.UUID] = mapped_column(unique=True)
    budget: Mapped[Decimal | None]


class StageSwitch(Base):
    """Whether an automatic stage is switched on (see `settings.switches`), once the owner set it;
    without a row, it is."""

    __tablename__ = "stage_switches"
    __table_args__ = (UniqueConstraint("owner_id", "stage"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[uuid.UUID] = mapped_column(index=True)
    stage: Mapped[Literal["screening", "extraction", "evaluation"]] = mapped_column(String)
    switched_on: Mapped[bool]


class ModelListing(Base):
    """The models one Provider listed for the owner's key, as its filtering rules kept them:
    the cache every picker offers from, refetched once it is a day old. Each model is
    stored as `ListedModel`'s fields, less the Provider."""

    __tablename__ = "model_listings"
    __table_args__ = (UniqueConstraint("owner_id", "provider"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[uuid.UUID] = mapped_column(index=True)
    provider: Mapped[Provider] = mapped_column(String)
    fetched_at: Mapped[datetime]
    models: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)


class HiddenModel(Base):
    """A model the owner hid: it is not offered, whether or not its Provider lists it."""

    __tablename__ = "hidden_models"
    __table_args__ = (UniqueConstraint("owner_id", "provider", "model_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[uuid.UUID] = mapped_column(index=True)
    provider: Mapped[Provider] = mapped_column(String)
    model_id: Mapped[str]


class ModelOptions(Base):
    """How the owner wants models offered. Without a row, dated snapshots are left out."""

    __tablename__ = "model_options"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[uuid.UUID] = mapped_column(unique=True)
    show_snapshots: Mapped[bool]


class StepDefault(Base):
    """The model choice a step's runs take when queued, unless one is given: a Provider's
    model, and its effort in the Provider's own names, null for the Provider's default.
    Kept when it can no longer be used, so Settings can warn about it."""

    __tablename__ = "step_defaults"
    __table_args__ = (UniqueConstraint("owner_id", "step"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[uuid.UUID] = mapped_column(index=True)
    step: Mapped[Step] = mapped_column(String)
    provider: Mapped[Provider] = mapped_column(String)
    model_id: Mapped[str]
    effort: Mapped[str | None]


class ScreeningModel(Base):
    """The model Screening and the Discovery board check call on Google's Gemini Decisions
    API, and the owner's thresholds for its scores (see `settings.screening`), once the owner
    changed either; without a row, the app's defaults."""

    __tablename__ = "screening_models"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[uuid.UUID] = mapped_column(unique=True)
    model: Mapped[str]
    # Posting Screening
    title_threshold: Mapped[float]
    location_threshold: Mapped[float]
    focus_threshold: Mapped[float]
    # Discovery filtering
    aggregator_threshold: Mapped[float]
    it_services_threshold: Mapped[float]
