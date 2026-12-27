"""The OpenAI adapter: OpenAI's Responses API through the `openai` SDK, with structured
output in strict mode, called with the run's model choice and its owner's key. The listing
of OpenAI's models is next to it, in `openai_models`, and the step schemas in OpenAI's
dialect in `openai_schema`.

Prompt caching is automatic on OpenAI: the parts that change rarely are sent first, so
calls share the longest prefix, and each owner's calls for a step carry the same
`prompt_cache_key`, so they reach the same cache. Responses are not stored with OpenAI.
Tested against canned HTTP answers; prompt quality is judged by reading results.
"""

import uuid
from typing import Any, cast

import httpx2
import openai
from openai.types.responses import Response, ResponseUsage
from pydantic import BaseModel, ValidationError

from job_scout.clippings.extraction import ManualEntryExtraction
from job_scout.cover_letters.prompt import CoverLetterPrompt, CoverLetterResult
from job_scout.evaluations.prompt import EvaluationPrompt, EvaluationResult
from job_scout.job_postings.extraction import ExtractedFields
from job_scout.llm import openai_client, openai_schema
from job_scout.llm.decisions import DECISIONS_VERSION, Answers, DecisionRequest
from job_scout.llm.interface import Failure, ModelChoice, Outcome, Step, Usage
from job_scout.llm.openai_models import EFFORTS
from job_scout.prompts import (
    COVER_LETTER,
    EVALUATION,
    LOCATION_SEARCH_WORDS,
    MANUAL_ENTRY_EXTRACTION,
    PIPELINE_EXTRACTION,
    Prompt,
)
from job_scout.screening_rules.search_words import LocationSearchWords

# The client error a retry may fix, reported as `error` for the queue to retry: the request
# timed out. The rate limit (429) is reported as `rate_limited`, also retried; a bad key (401)
# or an account out of quota or past its billing limit, as `account`. Any other client error
# is a request OpenAI refuses as invalid (an effort the model does not take, an unknown model,
# a schema it cannot take), which no retry fixes
TRANSIENT_CLIENT_ERRORS = frozenset({408})
RATE_LIMITED = 429
BAD_KEY = 401

# The error codes OpenAI gives for every call refused because of the account: its quota or
# credit used up, its billing limit reached, or no billing set up
ACCOUNT_CODES = frozenset(
    {"insufficient_quota", "billing_hard_limit_reached", "billing_not_active"}
)


class OpenAiLlm:
    def __init__(
        self,
        choice: ModelChoice,
        api_key: str,
        owner_id: uuid.UUID,
        paid_tier: bool = False,
        *,
        http: httpx2.AsyncClient | None = None,
    ) -> None:
        """`owner_id` names the cache the calls share; `paid_tier` is unused, being Google's;
        `http` replaces the SDK's own HTTP client, as in tests."""
        self._choice = choice
        self._api_key = api_key
        self._owner_id = owner_id
        self._http = http

    async def extract_manual_entry(self, pasted_text: str) -> Outcome[ManualEntryExtraction]:
        # For a manual entry the user part is the pasted text and nothing else
        return await self._complete(
            step="extraction",
            prompt=MANUAL_ENTRY_EXTRACTION,
            parts=[pasted_text],
            schema=ManualEntryExtraction,
        )

    async def extract_pipeline_posting(self, posting: str) -> Outcome[ExtractedFields]:
        # For a Pipeline posting the user part is its Posting Text and nothing else
        return await self._complete(
            step="extraction", prompt=PIPELINE_EXTRACTION, parts=[posting], schema=ExtractedFields
        )

    async def evaluate(self, prompt: EvaluationPrompt) -> Outcome[EvaluationResult]:
        # The user inputs, which change rarely, come before the posting
        return await self._complete(
            step="evaluation", prompt=EVALUATION, parts=prompt.blocks, schema=EvaluationResult
        )

    async def write_cover_letter(self, prompt: CoverLetterPrompt) -> Outcome[CoverLetterResult]:
        # The Career Profile and Writing Guide, which change rarely, come before the request
        return await self._complete(
            step="cover_letter", prompt=COVER_LETTER, parts=prompt.blocks, schema=CoverLetterResult
        )

    async def write_location_search_words(self, location: str) -> Outcome[LocationSearchWords]:
        # The location as the user wrote it, and nothing else
        return await self._complete(
            step="location_search_words",
            prompt=LOCATION_SEARCH_WORDS,
            parts=[location],
            schema=LocationSearchWords,
        )

    async def decide(self, request: DecisionRequest) -> Outcome[Answers]:
        # The Decisions API is Google's alone: Screening never connects here, as it calls
        # Google; refused like a model OpenAI does not have
        reason = "OpenAI has no Decisions API: Screening runs on Google's"
        return Outcome(
            result=Failure("rejected", reason),
            provider="openai",
            model=self._choice.model,
            prompt_version=DECISIONS_VERSION,
        )

    async def _complete[T: BaseModel](
        self, *, step: Step, prompt: Prompt, parts: list[str], schema: type[T]
    ) -> Outcome[T]:
        """The call's outcome, with the model OpenAI reports back, or the one asked for when
        it did not answer."""
        effort = self._choice.effort
        if effort is not None and effort not in EFFORTS:
            # The SDK would send it on regardless
            reason = f"OpenAI has no reasoning effort {effort!r}"
            return self._outcome(Failure("rejected", reason), self._choice.model, prompt)
        try:
            strict = openai_schema.convert(schema)
        except openai_schema.UnsupportedSchema as error:
            # Refused before any call, so no retry fixes it
            reason = f"OpenAI cannot take the step's schema: {error}"
            return self._outcome(Failure("rejected", reason), self._choice.model, prompt)
        try:
            # A client per call, closed after it: the worker connects afresh on every attempt
            async with openai_client.client(self._api_key, self._http) as client:
                response = await client.responses.create(
                    model=self._choice.model,
                    instructions=prompt.text,
                    input=[
                        {
                            "role": "user",
                            "content": [{"type": "input_text", "text": part} for part in parts],
                        }
                    ],
                    text={
                        "format": {
                            "type": "json_schema",
                            "name": schema.__name__,
                            "schema": strict,
                            "strict": True,
                        }
                    },
                    # In OpenAI's own names; a level the model does not take is rejected
                    reasoning={"effort": cast(Any, effort)} if effort is not None else openai.omit,
                    prompt_cache_key=f"{self._owner_id}:{step}",
                    store=False,
                )
        except openai.APIStatusError as error:
            if error.status_code == BAD_KEY or error.code in ACCOUNT_CODES:
                reason = f"OpenAI refuses calls for the account: {openai_client.message(error)}"
                return self._outcome(Failure("account", reason), self._choice.model, prompt)
            if error.status_code == RATE_LIMITED:
                reason = (
                    f"OpenAI put the call off for its rate limit: {openai_client.message(error)}"
                )
                return self._outcome(Failure("rate_limited", reason), self._choice.model, prompt)
            transient = error.status_code in TRANSIENT_CLIENT_ERRORS or error.status_code >= 500
            if transient:
                reason = f"The OpenAI API call failed: {openai_client.message(error)}"
                return self._outcome(Failure("error", reason), self._choice.model, prompt)
            reason = f"OpenAI rejected the request: {openai_client.message(error)}"
            return self._outcome(Failure("rejected", reason), self._choice.model, prompt)
        except openai.APIConnectionError as error:
            # No answer at all: a timeout or a dropped connection
            reason = f"The OpenAI API call failed: {error!r}"
            return self._outcome(Failure("error", reason), self._choice.model, prompt)
        return self._outcome(
            _result(response, schema), response.model, prompt, usage=_usage(response.usage)
        )

    def _outcome[T](
        self, result: T | Failure, model: str, prompt: Prompt, *, usage: Usage | None = None
    ) -> Outcome[T]:
        return Outcome(
            result=result,
            provider="openai",
            model=model,
            prompt_version=prompt.version,
            usage=usage,
        )


def _usage(usage: ResponseUsage | None) -> Usage:
    """OpenAI's input count includes what it read from and wrote to its cache, and its output
    count the reasoning. An older answer may not count cache writes: they are then none we
    know of. An answer without a count used none we know of."""
    if usage is None:
        return Usage(input_tokens=0, cache_read_tokens=0, cache_write_tokens=None, output_tokens=0)
    # Typed as always there, but the SDK does not check answers: a partial one may lack them
    details = getattr(usage, "input_tokens_details", None)
    read: int = getattr(details, "cached_tokens", None) or 0
    # An answer from before OpenAI counted cache writes has none
    written: int | None = getattr(details, "cache_write_tokens", None)
    return Usage(
        input_tokens=max(0, usage.input_tokens - read - (written or 0)),
        cache_read_tokens=read,
        cache_write_tokens=written,
        output_tokens=usage.output_tokens,
    )


def _result[T: BaseModel](response: Response, schema: type[T]) -> T | Failure:
    if response.status == "failed":
        message = response.error.message if response.error else "no reason given"
        return Failure("error", f"The OpenAI API call failed: {message}")
    refusals = [
        content.refusal
        for item in response.output
        if item.type == "message"
        for content in item.content
        if content.type == "refusal"
    ]
    if refusals:
        return Failure("refusal", f"The model declined to answer: {' '.join(refusals)}")
    if response.status == "incomplete":
        reason = response.incomplete_details.reason if response.incomplete_details else None
        if reason == "content_filter":
            return Failure("refusal", "The model declined to answer")
        if reason == "max_output_tokens":
            return Failure("malformed", "The answer was cut off at the model's output limit")
        return Failure("malformed", f"The answer stopped early: {reason}")
    try:
        return schema.model_validate_json(response.output_text)
    except ValidationError as error:
        return Failure("malformed", f"The answer did not have the expected shape: {error}")
