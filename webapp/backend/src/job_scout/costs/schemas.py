from datetime import date

from pydantic import BaseModel

from job_scout.costs.domain import Costs
from job_scout.discovery.caps import Usage
from job_scout.llm.interface import Provider
from job_scout.llm_usage.domain import Spent
from job_scout.llm_usage.models import CallStep
from job_scout.search_providers.key_check import SEARCH_PROVIDER_NAMES
from job_scout.search_providers.models import SearchProvider


class SpentRead(BaseModel):
    """What a number of calls cost. `cost`, in dollars, is that of the calls whose cost is
    known, null when there were calls and none is: an unknown cost, of a call of a model with
    no price, is not 0."""

    calls: int
    cost: float | None
    unknown_cost_calls: int

    @classmethod
    def of(cls, spent: Spent) -> "SpentRead":
        return cls.model_validate(spent, from_attributes=True)


class ProviderCostRead(SpentRead):
    provider: Provider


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
    search_providers: list[SearchProviderCostRead]

    @classmethod
    def of(cls, costs: Costs) -> "CostsRead":
        return cls(
            month=costs.month,
            months=costs.months,
            total=SpentRead.of(costs.total),
            providers=[
                ProviderCostRead(provider=provider, **vars(SpentRead.of(spent)))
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
            search_providers=[SearchProviderCostRead.of(each) for each in costs.search_providers],
        )
