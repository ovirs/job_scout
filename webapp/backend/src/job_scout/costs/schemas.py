from datetime import date, datetime

from pydantic import BaseModel

from job_scout.costs.discovery_results import DiscoveryResults, Found, Yield
from job_scout.costs.domain import Costs
from job_scout.costs.posting_costs import PostingCosts
from job_scout.discovery.caps import Usage
from job_scout.discovery.models import RunKind
from job_scout.llm.interface import Provider
from job_scout.llm_usage.models import CallOutcome, CallStep, LlmCall
from job_scout.llm_usage.schemas import SpentRead
from job_scout.search_providers.key_check import SEARCH_PROVIDER_NAMES
from job_scout.search_providers.models import SearchProvider
from job_scout.settings.schemas import FirstRunBudgetRead


class ProviderCostRead(SpentRead):
    """What a Provider's calls cost in the month."""

    provider: Provider
    toward_cap: SpentRead  # those that count toward its Monthly Cap: all but First Runs'
    monthly_cap: float | None  # in dollars, as it is set today, whatever the month; null when off


class StepCostRead(BaseModel):
    step: CallStep
    automatic: SpentRead  # of the work the app started by itself, a First Run's included
    user_started: SpentRead


class DayCostRead(SpentRead):
    day: date  # in UTC


class FirstRunCostRead(BaseModel):
    ats: str
    label: str
    month: SpentRead
    in_all: SpentRead  # a First Run may go on over several months


class SearchProviderCostRead(BaseModel):
    """The requests a Search Provider used in the month, as its Monthly Cap counts them."""

    search_provider: SearchProvider
    name: str
    requests: int
    held: int  # by Search Runs handed out to the ETL that month and not reported
    monthly_cap: int | None  # as it is set today, whatever the month; null when off

    @classmethod
    def of(cls, usage: Usage) -> "SearchProviderCostRead":
        return cls(
            search_provider=usage.search_provider,
            name=SEARCH_PROVIDER_NAMES[usage.search_provider],
            requests=usage.requests,
            held=usage.held,
            monthly_cap=usage.monthly_cap,
        )


class CostsRead(BaseModel):
    """What a calendar month (UTC) cost."""

    month: date  # its first day
    months: list[date]  # those to choose from, by their first day, the newest first
    total: SpentRead
    providers: list[ProviderCostRead]
    steps: list[StepCostRead]
    evaluation_days: list[DayCostRead]
    first_runs: list[FirstRunCostRead]
    first_run_budget: FirstRunBudgetRead  # as it is set today, spent in all, whatever the month
    search_providers: list[SearchProviderCostRead]

    @classmethod
    def of(cls, costs: Costs) -> "CostsRead":
        return cls(
            month=costs.month,
            months=costs.months,
            total=SpentRead.of(costs.total),
            providers=[
                ProviderCostRead(
                    provider=provider,
                    toward_cap=SpentRead.of(costs.cap_uses[provider].spent),
                    monthly_cap=costs.cap_uses[provider].monthly_cap,
                    **vars(SpentRead.of(spent)),
                )
                for provider, spent in costs.providers.items()
            ],
            steps=[
                StepCostRead(
                    step=each.step,
                    automatic=SpentRead.of(each.automatic),
                    user_started=SpentRead.of(each.user_started),
                )
                for each in costs.steps
            ],
            evaluation_days=[
                DayCostRead(day=day, **vars(SpentRead.of(spent)))
                for day, spent in costs.evaluation_days.items()
            ],
            first_runs=[
                FirstRunCostRead(
                    ats=each.ats.name,
                    label=each.ats.label,
                    month=SpentRead.of(each.month),
                    in_all=SpentRead.of(each.in_all),
                )
                for each in costs.first_runs
            ],
            first_run_budget=FirstRunBudgetRead.of(costs.first_run_budget),
            search_providers=[SearchProviderCostRead.of(each) for each in costs.search_providers],
        )


class FoundRead(BaseModel):
    """What some Search Runs found for the requests their Search Provider answered."""

    requests: int
    companies_added: int  # found first by these runs, leaving out those Discovery rejected
    companies_screened_in: int  # of those, the ones with a posting screened in

    @classmethod
    def of(cls, found: Found) -> "FoundRead":
        return cls.model_validate(found, from_attributes=True)


class YieldRead(BaseModel):
    last_30_days: FoundRead  # the runs that ran in them
    all_time: FoundRead

    @classmethod
    def of(cls, found: Yield) -> "YieldRead":
        return cls(last_30_days=FoundRead.of(found.recent), all_time=FoundRead.of(found.in_all))


class AtsYieldRead(YieldRead):
    ats: str
    label: str


class SearchProviderYieldRead(YieldRead):
    search_provider: SearchProvider
    name: str


class KindYieldRead(YieldRead):
    kind: RunKind  # a Fresh Run or a Full Sweep


class DiscoveryResultsRead(BaseModel):
    """What Discovery found for its requests. An ATS, a Search Provider or a kind with no
    Search Run ever is left out."""

    atss: list[AtsYieldRead]  # in the registry's order
    search_providers: list[SearchProviderYieldRead]  # in the order Discovery uses them
    kinds: list[KindYieldRead]  # Fresh Runs, then Full Sweeps

    @classmethod
    def of(cls, results: DiscoveryResults) -> "DiscoveryResultsRead":
        return cls(
            atss=[
                AtsYieldRead(ats=ats.name, label=ats.label, **vars(YieldRead.of(found)))
                for ats, found in results.atss
            ],
            search_providers=[
                SearchProviderYieldRead(
                    search_provider=provider,
                    name=SEARCH_PROVIDER_NAMES[provider],
                    **vars(YieldRead.of(found)),
                )
                for provider, found in results.search_providers
            ],
            kinds=[
                KindYieldRead(kind=kind, **vars(YieldRead.of(found)))
                for kind, found in results.kinds
            ],
        )


class PostingCallRead(BaseModel):
    """One LLM call about a posting, which is not a run: a run may make several."""

    id: int
    called_at: datetime
    provider: Provider
    model: str  # as the Provider reported it
    effort: str | None  # null for the Provider's default, or for a model that takes none
    outcome: CallOutcome
    cost: float | None  # in dollars; null while unknown, its model having no price

    @classmethod
    def of(cls, call: LlmCall) -> "PostingCallRead":
        return cls.model_validate(call, from_attributes=True)


class PostingStepCostRead(BaseModel):
    step: CallStep
    subtotal: SpentRead
    calls: list[PostingCallRead]  # the newest first


class PostingCostsRead(BaseModel):
    """What the app spent on a posting. A step with no calls is left out."""

    total: SpentRead
    steps: list[PostingStepCostRead]  # in the order a posting goes through them

    @classmethod
    def of(cls, costs: PostingCosts) -> "PostingCostsRead":
        return cls(
            total=SpentRead.of(costs.total),
            steps=[
                PostingStepCostRead(
                    step=each.step,
                    subtotal=SpentRead.of(each.subtotal),
                    calls=[PostingCallRead.of(call) for call in each.calls],
                )
                for each in costs.steps
            ],
        )
