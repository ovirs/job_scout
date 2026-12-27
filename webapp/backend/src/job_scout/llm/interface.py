"""The thin internal interface every LLM call goes through, one method per step.

An `Llm` calls one model choice (Provider, model and effort) with one API key. Each
method takes a step's inputs and returns an `Outcome`: the validated result, or a
typed `Failure`, with the Provider, model and prompt version that produced it. It
never raises for a failed call. Each Provider's adapter (`AnthropicLlm`,
`OpenAiLlm`, `GeminiLlm`) is a real one; `FakeLlm` replaces them in tests.

Every `Llm` is also a `Decisions` (see `decisions`), so that Screening's calls to Google's
Gemini Decisions API run like any step's; only Google's adapter makes them.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Literal, Protocol

from job_scout.llm.decisions import Decisions

if TYPE_CHECKING:
    # Only named in the signatures: the steps' packages sit above this interface
    from job_scout.clippings.extraction import ManualEntryExtraction
    from job_scout.cover_letters.prompt import CoverLetterPrompt, CoverLetterResult
    from job_scout.evaluations.prompt import EvaluationPrompt, EvaluationResult
    from job_scout.job_postings.extraction import ExtractedFields
    from job_scout.screening_rules.search_words import LocationSearchWords

# The call failed (retried); the Provider put it off for its rate limit (retried); the model
# refused; its answer did not have the step's shape; the Provider refused the request as
# invalid: an unsupported effort or an unknown model, which no retry fixes; or the Provider
# refuses every call because of the account: no credit, a spending limit or a bad key, which
# no retry fixes until the user sees to the account
FailureKind = Literal["error", "rate_limited", "refusal", "malformed", "rejected", "account"]

# A company whose models the app can call
type Provider = Literal["anthropic", "openai", "google"]

PROVIDERS: tuple[Provider, ...] = ("anthropic", "openai", "google")

# Each step that calls the LLM: reading a Clipping or a Pipeline posting, evaluating a Job
# Posting, writing a Cover Letter (generating and revising share it), and writing an
# Acceptable Location's search words
type Step = Literal["extraction", "evaluation", "cover_letter", "location_search_words"]

STEPS: tuple[Step, ...] = ("extraction", "evaluation", "cover_letter", "location_search_words")


@dataclass(frozen=True)
class ModelChoice:
    """What a run calls: a Provider's model, and its effort level in the Provider's own
    names; None leaves the effort to the Provider's default."""

    provider: Provider
    model: str
    effort: str | None


@dataclass(frozen=True)
class Failure:
    """Why a call produced no result: the call failed, the model refused, or
    its answer did not have the step's shape."""

    kind: FailureKind
    reason: str
    # Set when the call was never made: the adapter put it off for this many seconds, for
    # its own pacing. The run is queued again for then as it was, its attempt not counted,
    # and no Provider is taken to have refused anything.
    put_off_for: float | None = None


@dataclass(frozen=True)
class Usage:
    """The tokens one call used, as its Provider reported them. `input_tokens` counts only
    the input read without the cache, so the four never overlap. Cache writes are None when
    the Provider does not count them: Gemini, which caches on its own, or OpenAI in an answer
    from before it counted them."""

    input_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int | None
    output_tokens: int


@dataclass(frozen=True)
class Outcome[T]:
    """What one LLM call produced, and with what Provider, model and prompt version; the
    model is the id the Provider reports back. `usage` is the tokens the call used, when the
    Provider answered: a refused or malformed answer has some; a call that failed before any
    answer, or was never sent, has none.

    `free_tier` says that the call was made on its Provider's free tier, so that it cost nothing,
    whatever its model's price: only a Decisions call, by the tier its owner set.

    `earlier_answered` says that the Provider answered a call made before this one for the same
    result, recorded already as a call of its own: a Screening's first Decisions request, when
    a second may follow. `called_at` is then when this one was sent, None for a call sent as
    its attempt began."""

    result: T | Failure
    provider: Provider
    model: str
    prompt_version: str
    usage: Usage | None = None
    free_tier: bool = False
    earlier_answered: bool = False
    called_at: datetime | None = None

    def with_result[U](self, result: U | Failure) -> Outcome[U]:
        """The same call, with its result replaced: by a check in code, say."""
        return Outcome(
            result=result,
            provider=self.provider,
            model=self.model,
            prompt_version=self.prompt_version,
            usage=self.usage,
            free_tier=self.free_tier,
            earlier_answered=self.earlier_answered,
            called_at=self.called_at,
        )


class Llm(Decisions, Protocol):
    async def extract_manual_entry(self, pasted_text: str) -> Outcome[ManualEntryExtraction]:
        """Read a Clipping's pasted text."""
        ...

    async def extract_pipeline_posting(self, posting: str) -> Outcome[ExtractedFields]:
        """Read a Pipeline posting, laid out as its Posting Text (see `posting_text`)."""
        ...

    async def evaluate(self, prompt: EvaluationPrompt) -> Outcome[EvaluationResult]:
        """Judge one Job Posting against the user's inputs, as laid out in `prompt`."""
        ...

    async def write_cover_letter(self, prompt: CoverLetterPrompt) -> Outcome[CoverLetterResult]:
        """Write a Cover Letter draft for one Job Posting, as laid out in `prompt`."""
        ...

    async def write_location_search_words(self, location: str) -> Outcome[LocationSearchWords]:
        """Write the search words for one Acceptable Location, as the user wrote it."""
        ...


# An `Llm` calling the model choice with the given API key, for the run's owner; last, whether the
# key is on Google's paid tier, which means nothing for another Provider's
type Connect = Callable[[ModelChoice, str, uuid.UUID, bool], Llm]


@dataclass(frozen=True)
class KeyRefused:
    """Why a Provider would not list its models for an API key, in its own words."""

    reason: str


@dataclass(frozen=True)
class ListedModel:
    """A model a Provider lists for a key that the app can use: a text model, kept by that
    Provider's filtering rules."""

    provider: Provider
    id: str
    display_name: str
    # A dated or versioned name, pinned to one release, rather than a moving name such as
    # `gpt-5` that follows the family's latest
    snapshot: bool
    # The effort levels it accepts, in the Provider's own names; none without an effort control
    efforts: tuple[str, ...]


class ModelLister(Protocol):
    @property
    def available(self) -> tuple[Provider, ...]:
        """The Providers with an adapter: only these can be set up."""
        ...

    async def list_models(self, provider: Provider, api_key: str) -> list[ListedModel] | KeyRefused:
        """The models the Provider lists for the key that the app can use; or why it
        refused the key."""
        ...
