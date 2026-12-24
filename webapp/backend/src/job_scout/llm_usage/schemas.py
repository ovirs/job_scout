from datetime import datetime

from pydantic import BaseModel

from job_scout.llm.interface import Provider
from job_scout.llm_usage.domain import Spent, TokensUsed
from job_scout.llm_usage.models import CallStep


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


class TokensUsedRead(BaseModel):
    """The tokens one Provider's model used for one step this month, and in how many calls.
    `cache_write_tokens` is null when the Provider counts none, as Gemini does not. `cost`, in
    dollars, is that of the calls whose cost is known, null when none is: an unknown cost, of a
    call of a model with no price, is not 0."""

    provider: Provider
    model: str
    step: CallStep
    calls: int
    input_tokens: int  # without what was read from the cache
    cache_read_tokens: int
    cache_write_tokens: int | None
    output_tokens: int
    cost: float | None
    unknown_cost_calls: int


class LlmUsageRead(BaseModel):
    """This calendar month's tokens in UTC, from its start, and their cost, per Provider,
    model and step."""

    since: datetime
    tokens: list[TokensUsedRead]

    @classmethod
    def of(cls, since: datetime, tokens: list[TokensUsed]) -> "LlmUsageRead":
        return cls(
            since=since,
            tokens=[TokensUsedRead.model_validate(each, from_attributes=True) for each in tokens],
        )
