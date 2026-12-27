from datetime import date, datetime
from decimal import Decimal
from typing import Annotated

from pydantic import BaseModel, Field, StringConstraints

from job_scout.llm.interface import ListedModel, ModelChoice, Provider, Step
from job_scout.llm_usage.schemas import SpentRead
from job_scout.model_prices.shipped import CHECKED_ON, SOURCES, Price
from job_scout.settings import domain as settings
from job_scout.settings.caps import BudgetUse, CapUse
from job_scout.settings.models import ProviderKey
from job_scout.settings.prices import ListedPrice
from job_scout.settings.switches import SwitchedStage


class ProviderKeySave(BaseModel):
    # Surrounding whitespace, as a paste often brings, is dropped
    api_key: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class PaidTierSave(BaseModel):
    paid_tier: bool


class ProviderKeyRead(BaseModel):
    """A stored key, never in full."""

    masked: str = Field(examples=["sk-…a1b2"])
    saved_at: datetime

    @classmethod
    def of(cls, key: ProviderKey) -> "ProviderKeyRead":
        return cls(masked=settings.masked(key.api_key), saved_at=key.saved_at)


class ProviderRead(BaseModel):
    """A Provider: whether it can be set up yet (it has an adapter), the owner's key, and what
    it used of its Monthly Cap this month."""

    provider: Provider
    name: str
    available: bool
    key: ProviderKeyRead | None
    # Whether the Google key is on Google's paid tier, as the owner says; null without a key, and
    # for every other Provider
    paid_tier: bool | None
    # The most it may cost in a calendar month (UTC) before automatic work on it waits, in
    # dollars; null when off
    monthly_cap: float | None
    toward_cap: SpentRead  # what this month's calls cost, less a First Run's, which do not count
    # When automatic work resumes, on the first of the next month, while the cap is reached;
    # null while it is not
    cap_resumes_on: date | None

    @classmethod
    def of(
        cls, provider: Provider, key: ProviderKey | None, use: CapUse, *, available: bool
    ) -> "ProviderRead":
        return cls(
            provider=provider,
            name=settings.PROVIDER_NAMES[provider],
            available=available,
            key=None if key is None else ProviderKeyRead.of(key),
            paid_tier=key.paid_tier
            if key is not None and provider == settings.TIERED_PROVIDER
            else None,
            monthly_cap=use.monthly_cap,
            toward_cap=SpentRead.of(use.spent),
            cap_resumes_on=use.resumes_on,
        )


# A limit on what calls cost, in dollars and whole cents
Limit = Annotated[Decimal, Field(ge=Decimal("0.01"), le=1_000_000, decimal_places=2, examples=[25])]


class ProviderCapSave(BaseModel):
    """The most a Provider may cost in a calendar month (UTC), in dollars and whole cents; null
    turns the cap off."""

    monthly_cap: Limit | None


class FirstRunBudgetSave(BaseModel):
    """The most First Runs may cost, all together, in dollars and whole cents; null turns the
    budget off."""

    budget: Limit | None


class FirstRunBudgetRead(BaseModel):
    """The First Run Budget, and what First Runs spent of it in all, on every Provider."""

    budget: float | None  # in dollars; null when off
    spent: SpentRead
    reached: bool  # whether First Runs' work waits, until the budget is raised or turned off

    @classmethod
    def of(cls, use: BudgetUse) -> "FirstRunBudgetRead":
        return cls(budget=use.budget, spent=SpentRead.of(use.spent), reached=use.reached)


class StageSwitchesRead(BaseModel):
    """Whether each automatic stage is switched on. One that is off is paused: its automatic work
    waits until it is on again, while work the user starts goes ahead."""

    screening: bool
    extraction: bool
    evaluation: bool

    @classmethod
    def of(cls, switched_off: frozenset[SwitchedStage]) -> "StageSwitchesRead":
        return cls(
            screening="screening" not in switched_off,
            extraction="extraction" not in switched_off,
            evaluation="evaluation" not in switched_off,
        )


class StageSwitchSave(BaseModel):
    on: bool


class SetupRead(BaseModel):
    """Whether the app is set up: until the owner has a Provider and a default model for
    every step, the UI shows only the setup screen."""

    has_provider: bool
    has_defaults: bool


class OfferedModelRead(BaseModel):
    """A model a picker offers: the owner's Provider lists it for their key, and the owner
    has not hidden it."""

    provider: Provider
    id: str = Field(examples=["claude-opus-5-5"])
    display_name: str
    # Pinned to one release by a date or version in its name
    snapshot: bool
    # The effort levels it accepts, in the Provider's own names; none without an effort control
    efforts: list[str]

    @classmethod
    def of(cls, model: ListedModel) -> "OfferedModelRead":
        return cls(
            provider=model.provider,
            id=model.id,
            display_name=model.display_name,
            snapshot=model.snapshot,
            efforts=list(model.efforts),
        )


class ModelRead(OfferedModelRead):
    """A model as Settings lists it: hidden ones are listed too, to offer again."""

    hidden: bool


class ProviderModelsRead(BaseModel):
    """One Provider's models, as its listing for the owner's key holds them."""

    provider: Provider
    name: str
    # When the Provider last listed them; null if it never has
    fetched_at: datetime | None
    # Why the Provider refused to list them just now; the list from before is kept
    refused: str | None
    models: list[ModelRead]


class ModelsRead(BaseModel):
    """The models of every Provider the owner has set up, and whether dated snapshots are
    offered."""

    show_snapshots: bool
    providers: list[ProviderModelsRead]

    @classmethod
    def of(cls, models: settings.Models) -> "ModelsRead":
        return cls(
            show_snapshots=models.show_snapshots,
            providers=[
                ProviderModelsRead(
                    provider=provider.provider,
                    name=settings.PROVIDER_NAMES[provider.provider],
                    fetched_at=provider.fetched_at,
                    refused=provider.refused,
                    models=[
                        ModelRead(
                            **OfferedModelRead.of(model).model_dump(),
                            hidden=models.is_hidden(model),
                        )
                        for model in provider.models
                    ],
                )
                for provider in models.providers
            ],
        )


class ShowSnapshotsSave(BaseModel):
    show_snapshots: bool


class ModelChoiceBody(BaseModel):
    """A Provider's model, and its effort level in the Provider's own names; a null effort
    leaves it to the Provider's default."""

    provider: Provider
    model: str = Field(examples=["claude-opus-5-5"])
    effort: str | None = Field(default=None, examples=["high"])

    def choice(self) -> ModelChoice:
        return ModelChoice(provider=self.provider, model=self.model, effort=self.effort)

    @classmethod
    def of(cls, choice: ModelChoice) -> "ModelChoiceBody":
        return cls(provider=choice.provider, model=choice.model, effort=choice.effort)


class DefaultsSave(BaseModel):
    """The new default of each step given; a step left out keeps its own."""

    extraction: ModelChoiceBody | None = None
    evaluation: ModelChoiceBody | None = None
    cover_letter: ModelChoiceBody | None = None
    location_search_words: ModelChoiceBody | None = None

    def choices(self) -> dict[Step, ModelChoice]:
        given: dict[Step, ModelChoiceBody | None] = {
            "extraction": self.extraction,
            "evaluation": self.evaluation,
            "cover_letter": self.cover_letter,
            "location_search_words": self.location_search_words,
        }
        return {step: body.choice() for step, body in given.items() if body is not None}


class DefaultRead(BaseModel):
    """A step's default model choice, why a run cannot take it now, if it cannot, and the
    choice recommended for the step. `unpriced` when the model has no price and the step runs
    automatically too: its automatic work waits until the model has one."""

    step: Step
    name: str
    choice: ModelChoiceBody | None  # null until one is chosen
    problem: str | None
    unpriced: bool
    # null when the step has no recommendation, or the owner is not offered it
    recommended: ModelChoiceBody | None

    @classmethod
    def of(cls, default: settings.Default) -> "DefaultRead":
        return cls(
            step=default.step,
            name=settings.STEP_NAMES[default.step],
            choice=None if default.choice is None else ModelChoiceBody.of(default.choice),
            problem=default.problem,
            unpriced=default.unpriced,
            recommended=None
            if default.recommended is None
            else ModelChoiceBody.of(default.recommended),
        )


# Dollars per million tokens. Far above any model's price, and finer than any is given in
Dollars = Annotated[Decimal, Field(ge=0, le=100_000, decimal_places=6)]


class ModelPriceSave(BaseModel):
    """What a model charges, in dollars per million tokens. All four are needed, so that no
    call's cost leaves any of its tokens out."""

    input: Dollars
    cache_read: Dollars
    cache_write: Dollars
    output: Dollars

    def price(self) -> Price:
        return Price(self.input, self.cache_read, self.cache_write, self.output)


class PriceRead(BaseModel, from_attributes=True):
    """What a model charges, in dollars per million tokens: `input` for those neither read
    from its cache nor written to it."""

    input: float
    cache_read: float
    cache_write: float
    output: float


class PriceChangeRead(BaseModel, from_attributes=True):
    """A change of price a Provider has announced."""

    starts_at: datetime
    price: PriceRead


class ModelPriceRead(BaseModel):
    """A model and what it charges now; a null price is unknown, not free."""

    provider: Provider
    model: str
    price: PriceRead | None
    # Whether the price is the owner's own, rather than shipped with the app
    own: bool
    # The price it would have without the owner's own; null when it has no other
    reset_to: PriceRead | None
    next: PriceChangeRead | None

    @classmethod
    def of(cls, listed: ListedPrice) -> "ModelPriceRead":
        return cls.model_validate(listed, from_attributes=True)


class PriceSourceRead(BaseModel):
    """A Provider's price page."""

    provider: Provider
    name: str
    url: str


class ModelPricesRead(BaseModel):
    """Every model's price, and when the shipped ones were last checked, against which
    pages."""

    checked_on: date
    sources: list[PriceSourceRead]
    prices: list[ModelPriceRead]

    @classmethod
    def of(cls, listed: list[ListedPrice]) -> "ModelPricesRead":
        return cls(
            checked_on=CHECKED_ON,
            sources=[
                PriceSourceRead(provider=provider, name=settings.PROVIDER_NAMES[provider], url=url)
                for provider, url in SOURCES.items()
            ],
            prices=[ModelPriceRead.of(each) for each in listed],
        )
