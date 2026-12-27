"""The real LLM adapter: the Anthropic API, with structured output, called with the run's
model choice and its owner's key. The listing of Anthropic's models is next to it, in
`anthropic_models`.

Tested against canned HTTP answers for what it asks for; prompt quality is judged by
reading results.
"""

import uuid
from typing import Any, cast

import anthropic
import httpx2
from anthropic.types import OutputConfigParam, TextBlockParam
from pydantic import BaseModel, ValidationError

from job_scout.clippings.extraction import ManualEntryExtraction
from job_scout.cover_letters.prompt import CoverLetterPrompt, CoverLetterResult
from job_scout.evaluations.prompt import EvaluationPrompt, EvaluationResult
from job_scout.job_postings.extraction import ExtractedFields
from job_scout.llm.decisions import DECISIONS_VERSION, Answers, DecisionRequest
from job_scout.llm.interface import Failure, ModelChoice, Outcome, Usage
from job_scout.prompts import (
    COVER_LETTER,
    EVALUATION,
    LOCATION_SEARCH_WORDS,
    MANUAL_ENTRY_EXTRACTION,
    PIPELINE_EXTRACTION,
    Prompt,
)
from job_scout.screening_rules.search_words import LocationSearchWords

MAX_TOKENS = 8192

# A user message: plain text, or blocks of text sent in order
type Content = str | list[TextBlockParam]

# The errors for a request Anthropic refuses as invalid, which a retry would not fix: a bad
# request (an effort the model does not take, say), a key without access, or an unknown model
REJECTED = (
    anthropic.BadRequestError,  # 400
    anthropic.PermissionDeniedError,  # 403
    anthropic.NotFoundError,  # 404
)

# The errors for every call refused because of the account: a bad key, or no credit
ACCOUNT_REFUSED = (
    anthropic.AuthenticationError,  # 401
    anthropic.PaymentRequiredError,  # 402
)

# What Anthropic says, in a bad request, when the account has no credit left or reached the
# spending limit set on it: every call is refused alike until the user sees to it
ACCOUNT_WORDS = ("credit balance", "usage limit", "spend limit", "billing")


class AnthropicLlm:
    def __init__(
        self,
        choice: ModelChoice,
        api_key: str,
        owner_id: uuid.UUID,
        paid_tier: bool = False,
        *,
        http: httpx2.AsyncClient | None = None,
    ) -> None:
        """`owner_id` is unused: Anthropic's cache needs no key. So is `paid_tier`, which is
        Google's. `http` replaces the SDK's own HTTP client, as in tests."""
        self._choice = choice
        self._api_key = api_key
        self._http = http

    async def extract_manual_entry(self, pasted_text: str) -> Outcome[ManualEntryExtraction]:
        # For a manual entry the user block is the pasted text and nothing else
        return await self._complete(
            prompt=MANUAL_ENTRY_EXTRACTION, content=pasted_text, schema=ManualEntryExtraction
        )

    async def extract_pipeline_posting(self, posting: str) -> Outcome[ExtractedFields]:
        # For a Pipeline posting the user block is its Posting Text and nothing else
        return await self._complete(
            prompt=PIPELINE_EXTRACTION, content=posting, schema=ExtractedFields
        )

    async def evaluate(self, prompt: EvaluationPrompt) -> Outcome[EvaluationResult]:
        # The user inputs change rarely, so the instructions and they are cached together;
        # the posting comes last
        content: list[TextBlockParam] = [
            {"type": "text", "text": prompt.user_inputs, "cache_control": {"type": "ephemeral"}},
            {"type": "text", "text": prompt.posting},
        ]
        return await self._complete(prompt=EVALUATION, content=content, schema=EvaluationResult)

    async def write_cover_letter(self, prompt: CoverLetterPrompt) -> Outcome[CoverLetterResult]:
        # The Career Profile and Writing Guide change rarely, so they are cached with the
        # instructions; the posting, flags and the letter's own instruction come after
        content: list[TextBlockParam] = [
            {"type": "text", "text": prompt.user_inputs, "cache_control": {"type": "ephemeral"}},
            {"type": "text", "text": prompt.request},
        ]
        return await self._complete(prompt=COVER_LETTER, content=content, schema=CoverLetterResult)

    async def write_location_search_words(self, location: str) -> Outcome[LocationSearchWords]:
        # The location as the user wrote it, and nothing else
        return await self._complete(
            prompt=LOCATION_SEARCH_WORDS, content=location, schema=LocationSearchWords
        )

    async def decide(self, request: DecisionRequest) -> Outcome[Answers]:
        # The Decisions API is Google's alone: Screening never connects here, as it calls
        # Google; refused like a model Anthropic does not have
        reason = "Anthropic has no Decisions API: Screening runs on Google's"
        return Outcome(
            result=Failure("rejected", reason),
            provider="anthropic",
            model=self._choice.model,
            prompt_version=DECISIONS_VERSION,
        )

    async def _complete[T: BaseModel](
        self, *, prompt: Prompt, content: Content, schema: type[T]
    ) -> Outcome[T]:
        """The call's outcome, with the model Anthropic reports back, or the one asked for
        when it did not answer."""
        output_config: OutputConfigParam = {
            "format": {"type": "json_schema", "schema": anthropic.transform_schema(schema)}
        }
        if self._choice.effort is not None:
            # Stored in Anthropic's own names; a level the model does not take is rejected
            output_config["effort"] = cast(Any, self._choice.effort)
        try:
            # A client per call, closed after it: the worker connects afresh on every attempt.
            # It never retries: the run's queue does, and tries one call for a waiting Provider
            async with anthropic.AsyncAnthropic(
                api_key=self._api_key, http_client=self._http, max_retries=0
            ) as client:
                response = await client.messages.create(
                    model=self._choice.model,
                    max_tokens=MAX_TOKENS,
                    system=prompt.text,
                    messages=[{"role": "user", "content": content}],
                    output_config=output_config,
                )
        except (*ACCOUNT_REFUSED, *REJECTED) as error:
            if _refused_for_the_account(error):
                reason = f"Anthropic refuses calls for the account: {error}"
                return self._outcome(Failure("account", reason), self._choice.model, prompt)
            reason = f"Anthropic rejected the request: {error}"
            return self._outcome(Failure("rejected", reason), self._choice.model, prompt)
        except anthropic.RateLimitError as error:
            reason = f"Anthropic put the call off for its rate limit: {error}"
            return self._outcome(Failure("rate_limited", reason), self._choice.model, prompt)
        except anthropic.APIError as error:
            reason = f"The Anthropic API call failed: {error}"
            return self._outcome(Failure("error", reason), self._choice.model, prompt)
        return self._outcome(
            _result(response, schema), response.model, prompt, usage=_usage(response.usage)
        )

    def _outcome[T](
        self, result: T | Failure, model: str, prompt: Prompt, *, usage: Usage | None = None
    ) -> Outcome[T]:
        return Outcome(
            result=result,
            provider="anthropic",
            model=model,
            prompt_version=prompt.version,
            usage=usage,
        )


def _refused_for_the_account(error: anthropic.APIStatusError) -> bool:
    """Whether Anthropic refused the call because of the account rather than the request."""
    if isinstance(error, ACCOUNT_REFUSED):
        return True
    return isinstance(error, anthropic.BadRequestError) and any(
        words in str(error).lower() for words in ACCOUNT_WORDS
    )


def _usage(usage: anthropic.types.Usage) -> Usage:
    """Anthropic counts the input read from and written to the cache apart from the rest."""
    return Usage(
        input_tokens=usage.input_tokens,
        cache_read_tokens=usage.cache_read_input_tokens or 0,
        cache_write_tokens=usage.cache_creation_input_tokens or 0,
        output_tokens=usage.output_tokens,
    )


def _result[T: BaseModel](response: anthropic.types.Message, schema: type[T]) -> T | Failure:
    if response.stop_reason == "refusal":
        return Failure("refusal", "The model declined to answer")
    if response.stop_reason == "max_tokens":
        return Failure("malformed", f"The answer was cut off at {MAX_TOKENS} tokens")
    text = "".join(block.text for block in response.content if block.type == "text")
    try:
        return schema.model_validate_json(text)
    except ValidationError as error:
        return Failure("malformed", f"The answer did not have the expected shape: {error}")
