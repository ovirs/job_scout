"""The Gemini adapter: Google's Gemini API through the `google-genai` SDK, with structured
output, called with the run's model choice and its owner's key. The listing of Gemini's
models is next to it, in `gemini_models`, and the step schemas in Gemini's dialect in
`gemini_schema`.

Prompt caching is implicit on Gemini: the parts that change rarely are sent first, so
calls share the longest prefix. Tested against canned HTTP answers; prompt quality is
judged by reading results.
"""

import uuid

import httpx2
from google import genai
from google.genai import types
from pydantic import BaseModel, ValidationError

from job_scout.clippings.extraction import ManualEntryExtraction
from job_scout.cover_letters.prompt import CoverLetterPrompt, CoverLetterResult
from job_scout.evaluations.prompt import EvaluationPrompt, EvaluationResult
from job_scout.job_postings.extraction import ExtractedFields
from job_scout.llm import gemini_decisions, gemini_schema
from job_scout.llm.decisions import Answers, DecisionRequest
from job_scout.llm.gemini_client import TRANSPORT_ERRORS, http_options
from job_scout.llm.gemini_models import EFFORTS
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

# The client error a retry may fix, reported as `error` for the queue to retry: the request
# timed out. The rate limit, which Google also answers when prepaid credit runs out (429), is
# reported as `rate_limited`, also retried; a bad key, or a project whose billing refuses the
# call, as `account`. Any other client error is a request Google refuses as invalid (an
# effort the model does not take, an unknown model, a schema it cannot take), which no retry
# fixes
TRANSIENT_CLIENT_ERRORS = frozenset({408})
RATE_LIMITED = 429

# What Google says when it refuses every call because of the key or the project's billing,
# in a bad request (400), unauthenticated (401) or permission denied (403) answer
ACCOUNT_REFUSALS = frozenset({400, 401, 403})
ACCOUNT_WORDS = ("api key", "api_key", "billing", "credit")

# The finish reasons for an answer the model withheld as unsafe or prohibited
REFUSALS = frozenset(
    {
        types.FinishReason.SAFETY,
        types.FinishReason.PROHIBITED_CONTENT,
        types.FinishReason.BLOCKLIST,
        types.FinishReason.SPII,
    }
)


class GeminiLlm:
    def __init__(
        self,
        choice: ModelChoice,
        api_key: str,
        owner_id: uuid.UUID,
        paid_tier: bool = False,
        *,
        http: httpx2.AsyncClient | None = None,
        pacer: gemini_decisions.Pacer = gemini_decisions.PACER,
    ) -> None:
        """`owner_id` is unused: Gemini's caching is implicit. `paid_tier` is the key's tier, which
        only Decisions calls go by. `http` replaces the SDK's own HTTP client, as in tests, and
        `pacer` the worker's pacing of Decisions calls."""
        self._choice = choice
        self._api_key = api_key
        self._paid_tier = paid_tier
        self._http = http
        self._pacer = pacer
        self._last_decision: gemini_decisions.Made | None = None

    async def extract_manual_entry(self, pasted_text: str) -> Outcome[ManualEntryExtraction]:
        # For a manual entry the user part is the pasted text and nothing else
        return await self._complete(
            prompt=MANUAL_ENTRY_EXTRACTION, parts=[pasted_text], schema=ManualEntryExtraction
        )

    async def extract_pipeline_posting(self, posting: str) -> Outcome[ExtractedFields]:
        # For a Pipeline posting the user part is its Posting Text and nothing else
        return await self._complete(
            prompt=PIPELINE_EXTRACTION, parts=[posting], schema=ExtractedFields
        )

    async def evaluate(self, prompt: EvaluationPrompt) -> Outcome[EvaluationResult]:
        # The user inputs, which change rarely, come before the posting
        return await self._complete(prompt=EVALUATION, parts=prompt.blocks, schema=EvaluationResult)

    async def write_cover_letter(self, prompt: CoverLetterPrompt) -> Outcome[CoverLetterResult]:
        # The Career Profile and Writing Guide, which change rarely, come before the request
        return await self._complete(
            prompt=COVER_LETTER, parts=prompt.blocks, schema=CoverLetterResult
        )

    async def write_location_search_words(self, location: str) -> Outcome[LocationSearchWords]:
        # The location as the user wrote it, and nothing else
        return await self._complete(
            prompt=LOCATION_SEARCH_WORDS, parts=[location], schema=LocationSearchWords
        )

    async def decide(self, request: DecisionRequest) -> Outcome[Answers]:
        # On the Gemini Decisions API, paced by the worker. A connection is one attempt's,
        # so a follow-up asked through it follows up the call it made last
        outcome, made = await gemini_decisions.decide(
            self._choice,
            self._api_key,
            request,
            paid_tier=self._paid_tier,
            http=self._http,
            pacer=self._pacer,
            following=self._last_decision,
        )
        self._last_decision = made
        return outcome

    async def _complete[T: BaseModel](
        self, *, prompt: Prompt, parts: list[str], schema: type[T]
    ) -> Outcome[T]:
        """The call's outcome, with the model Google reports back, or the one asked for when
        it did not answer."""
        effort = self._choice.effort
        if effort is not None and effort not in EFFORTS:
            # The SDK would send it on regardless
            reason = f"Gemini has no thinking level {effort!r}"
            return self._outcome(Failure("rejected", reason), self._choice.model, prompt)
        try:
            config = _config(prompt, schema, effort)
        except gemini_schema.UnsupportedSchema as error:
            reason = f"Gemini cannot take the step's schema: {error}"
            return self._outcome(Failure("malformed", reason), self._choice.model, prompt)
        contents = types.Content(role="user", parts=[types.Part(text=part) for part in parts])
        # Each request the answer took: one, unless the model stopped to be continued
        hops: list[types.GenerateContentResponse] = []
        try:
            # A client per call, closed after it: the worker connects afresh on every attempt
            async with genai.Client(
                api_key=self._api_key, http_options=http_options(self._http)
            ).aio as client:
                continuation: bytes | None = None
                while not hops or continuation is not None:
                    response = await client.models.generate_content(
                        model=self._choice.model,
                        contents=contents,
                        config=config.model_copy(update={"continuation_token": continuation}),
                    )
                    hops.append(response)
                    continuation = _continuation(response)
        except genai.errors.ClientError as error:
            # The requests answered before it used tokens all the same, on the model they named
            model, usage = self._answered_by(hops), _usage(hops)
            if _refused_for_the_account(error):
                reason = f"Google refuses calls for the account: {error.message or error}"
                return self._outcome(Failure("account", reason), model, prompt, usage=usage)
            if error.code == RATE_LIMITED:
                reason = f"Google put the call off for its rate limit: {error.message or error}"
                return self._outcome(Failure("rate_limited", reason), model, prompt, usage=usage)
            if error.code in TRANSIENT_CLIENT_ERRORS:
                reason = f"The Gemini API call failed: {error.message or error}"
                return self._outcome(Failure("error", reason), model, prompt, usage=usage)
            reason = f"Google rejected the request: {error.message or error}"
            return self._outcome(Failure("rejected", reason), model, prompt, usage=usage)
        except genai.errors.APIError as error:
            reason = f"The Gemini API call failed: {error.message or error}"
            return self._outcome(
                Failure("error", reason), self._answered_by(hops), prompt, usage=_usage(hops)
            )
        except TRANSPORT_ERRORS as error:
            reason = f"The Gemini API call failed: {error!r}"
            return self._outcome(
                Failure("error", reason), self._answered_by(hops), prompt, usage=_usage(hops)
            )
        text = "".join(hop.text or "" for hop in hops)
        return self._outcome(
            _result(hops[-1], text, schema), self._answered_by(hops), prompt, usage=_usage(hops)
        )

    def _answered_by(self, hops: list[types.GenerateContentResponse]) -> str:
        """The model the latest request that named one reported; the one asked for when none
        did."""
        named = [hop.model_version for hop in hops if hop.model_version]
        return named[-1] if named else self._choice.model

    def _outcome[T](
        self, result: T | Failure, model: str, prompt: Prompt, *, usage: Usage | None = None
    ) -> Outcome[T]:
        return Outcome(
            result=result,
            provider="google",
            model=model,
            prompt_version=prompt.version,
            usage=usage,
        )


def _continuation(response: types.GenerateContentResponse) -> bytes | None:
    """The token to continue the answer with, when the model stopped before finishing it."""
    if not response.candidates:
        return None
    candidate = response.candidates[0]
    unfinished = candidate.finish_reason in (types.FinishReason.CONTINUATION, None)
    # An empty token continues nothing
    return candidate.continuation_token if unfinished and candidate.continuation_token else None


def _usage(hops: list[types.GenerateContentResponse]) -> Usage | None:
    """The tokens of every request answered, each billed on its own; None without one.

    Gemini's prompt count includes what it read from its cache, which it writes on its own;
    its thinking is billed as output. An answer without a count used none we know of."""
    if not hops:
        return None
    input_tokens = cache_read_tokens = output_tokens = 0
    for hop in hops:
        usage = hop.usage_metadata or types.GenerateContentResponseUsageMetadata()
        cached = usage.cached_content_token_count or 0
        input_tokens += max(0, (usage.prompt_token_count or 0) - cached)
        cache_read_tokens += cached
        output_tokens += (usage.candidates_token_count or 0) + (usage.thoughts_token_count or 0)
    return Usage(
        input_tokens=input_tokens,
        cache_read_tokens=cache_read_tokens,
        cache_write_tokens=None,
        output_tokens=output_tokens,
    )


def _config(
    prompt: Prompt, schema: type[BaseModel], effort: str | None
) -> types.GenerateContentConfig:
    """The call's configuration, with the effort as the thinking level, in Gemini's own
    names: a level the model does not take is rejected by Google. Raises
    `UnsupportedSchema`."""
    thinking = None
    if effort is not None:
        thinking = types.ThinkingConfig(thinking_level=types.ThinkingLevel(effort.upper()))
    return types.GenerateContentConfig(
        system_instruction=prompt.text,
        response_mime_type="application/json",
        response_json_schema=gemini_schema.convert(schema),
        thinking_config=thinking,
        # Continued by the adapter, which counts the tokens of every request
        automatic_continuation=False,
    )


def _result[T: BaseModel](
    response: types.GenerateContentResponse, text: str, schema: type[T]
) -> T | Failure:
    """The answer, from the last request's verdict and the text of every request."""
    if response.prompt_feedback is not None and response.prompt_feedback.block_reason:
        return Failure("refusal", "The model declined to answer")
    if not response.candidates:
        return Failure("malformed", "The answer had no content")
    finish_reason = response.candidates[0].finish_reason
    if finish_reason in REFUSALS:
        return Failure("refusal", "The model declined to answer")
    if finish_reason == types.FinishReason.MAX_TOKENS:
        return Failure("malformed", "The answer was cut off at the model's output limit")
    if finish_reason not in (types.FinishReason.STOP, None):
        return Failure("malformed", f"The answer stopped early: {finish_reason}")
    try:
        return schema.model_validate_json(text)
    except ValidationError as error:
        return Failure("malformed", f"The answer did not have the expected shape: {error}")


def _refused_for_the_account(error: genai.errors.ClientError) -> bool:
    """Whether Google refused the call because of the key or the project's billing, rather
    than the request."""
    if error.code == 401:
        return True
    words = f"{error.message} {error.status} {error.details}".lower()
    return error.code in ACCOUNT_REFUSALS and any(each in words for each in ACCOUNT_WORDS)
