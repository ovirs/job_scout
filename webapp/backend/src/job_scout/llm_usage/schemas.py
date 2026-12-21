from datetime import datetime

from pydantic import BaseModel

from job_scout.llm.interface import Provider
from job_scout.llm_usage.domain import TokensUsed
from job_scout.llm_usage.models import CallStep


class TokensUsedRead(BaseModel):
    """The tokens one Provider's model used for one step this month, and in how many calls.
    `cache_write_tokens` is null when the Provider reports none, as OpenAI and Gemini do."""

    provider: Provider
    model: str
    step: CallStep
    calls: int
    input_tokens: int  # without what was read from the cache
    cache_read_tokens: int
    cache_write_tokens: int | None
    output_tokens: int


class LlmUsageRead(BaseModel):
    """This calendar month's tokens in UTC, from its start, per Provider, model and step."""

    since: datetime
    tokens: list[TokensUsedRead]

    @classmethod
    def of(cls, since: datetime, tokens: list[TokensUsed]) -> "LlmUsageRead":
        return cls(
            since=since,
            tokens=[TokensUsedRead.model_validate(each, from_attributes=True) for each in tokens],
        )
