"""The Gemini Decisions adapter: Google's Gemini Decisions API (`POST /v1beta/decisions`)
through the `google-genai` SDK's `client.aio.decisions.create`, with a run's model and its
owner's key.

The worker paces its calls itself (see `Pacer`), so that a first run of tens of thousands
of postings stays within the limits a minute of the key's tier, as its owner set it (see
`FREE_TIER` and `PAID_TIER`), and makes none for a while once Google puts one off for its rate
limit. A call the pacing holds back is never made, nor waited for: it is put off (see
`Failure.put_off_for`), and its run queued again for later. One Google puts off is reported as
`rate_limited`, which the run's queue retries. A call on the free tier costs nothing, which its
outcome says (see `Outcome.free_tier`). Whatever Google answers is read without raising, so that
the tokens of every call it answered are reported. Tested against canned HTTP answers.
"""

import math
import time
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import Any

import httpx2
from google import genai
from google.genai import _interactions, types

from job_scout.llm.decisions import (
    DECISIONS_VERSION,
    Answer,
    Answers,
    ChoiceAnswer,
    ChoiceQuestion,
    DecisionRequest,
    NoulAnswer,
    Question,
    about_tokens,
)
from job_scout.llm.gemini_client import TIMEOUT_MS
from job_scout.llm.interface import Failure, ModelChoice, Outcome, Usage

API_VERSION = "v1beta"


@dataclass(frozen=True)
class Limits:
    """The most Decisions calls let through in a minute: their requests, and their tokens."""

    requests: int
    tokens: int


# Google's limits a minute for the Decisions models, with a margin of 10%: 200 requests and 50,000
# tokens on the free tier, 4,500 requests and 3 million tokens on Tier 1. The higher paid tiers
# allow more, but keep to Tier 1's
FREE_TIER = Limits(requests=180, tokens=45_000)
PAID_TIER = Limits(requests=4_050, tokens=2_700_000)

# How long no call is let through once Google put one off for its rate limit: its limits
# count by the minute
BACK_OFF_SECONDS = 60.0

# The minute the limits count over, and the shortest a call is put off for
WINDOW_SECONDS = 60.0
SHORTEST_PUT_OFF_SECONDS = 1.0

# What Google answers when it refuses every call because of the key or the project's billing,
# as for the Gemini API (see `gemini_adapter`)
ACCOUNT_REFUSALS = frozenset({400, 401, 403})
ACCOUNT_WORDS = ("api key", "api_key", "billing", "credit")
RATE_LIMITED = 429
TRANSIENT = frozenset({408})


@dataclass
class Made:
    """A call let through in the last minute: its tokens (estimated until Google counts
    them), and the room kept for its follow-up, if it may have one."""

    at: float
    tokens: int
    kept_tokens: int = 0
    kept_requests: int = 0

    @property
    def requests(self) -> int:
        return 1 + self.kept_requests

    @property
    def all_tokens(self) -> int:
        return self.tokens + self.kept_tokens


class Pacer:
    """Keeps one worker's Decisions calls within the limits given with each, its tier's,
    counting the requests and tokens of the calls let through in the last minute, whatever the
    tier they were made on: so a tier changed applies from the next call. A call is let through
    at once if the minute has room for it, and for its follow-up if it may have one;
    otherwise it is put off, unmade, for when the minute will have room (see
    `Failure.put_off_for`). None is let through for `BACK_OFF_SECONDS` after Google puts one
    off for its rate limit, a follow-up included; outside that, a follow-up of a call let
    through is let through in the room kept for it.

    No call ever waits for its turn, so that none holds a worker's slot: a run whose call is
    put off is queued again for later. One per worker process, shared by every call it
    makes."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._made: deque[Made] = deque()
        self._backing_off_until = -math.inf

    def let_through(
        self, request: DecisionRequest, following: Made | None, limits: Limits
    ) -> Made | float:
        """The call, let through within the limits and counted; or how many seconds it is put
        off for. `following` is the call the request follows up, if it was let through."""
        now = self._clock()
        while self._made and self._made[0].at <= now - WINDOW_SECONDS:
            self._made.popleft()
        if now < self._backing_off_until:  # no call at all, a follow-up included
            return max(self._backing_off_until - now, SHORTEST_PUT_OFF_SECONDS)
        tokens = about_tokens(request.size())
        if request.follow_up and following is not None and following.kept_requests:
            # In the room kept for it, which is now its own
            following.kept_tokens = following.kept_requests = 0
            return self._count(Made(now, tokens))
        kept = 0 if request.follow_up else about_tokens(request.follow_up_size)
        made = Made(now, tokens, kept_tokens=kept, kept_requests=1 if kept else 0)
        wait = self._until_room_for(now, made, limits)
        if wait > 0:
            return max(wait, SHORTEST_PUT_OFF_SECONDS)
        return self._count(made)

    def counted(self, made: Made, tokens: int) -> None:
        """Count the tokens Google counted for the call."""
        made.tokens = tokens

    def put_off_by_google(self) -> None:
        """Google put a call off for its rate limit: let none through for a while."""
        self._backing_off_until = self._clock() + BACK_OFF_SECONDS

    def _count(self, made: Made) -> Made:
        self._made.append(made)
        return made

    def _until_room_for(self, now: float, made: Made, limits: Limits) -> float:
        """How long until the calls of the last minute leave room for this one; none, if
        they do now. One too big for any minute is let through once the minute is empty."""
        requests = sum(each.requests for each in self._made) + made.requests
        tokens = sum(each.all_tokens for each in self._made) + made.all_tokens
        room_at = now
        for each in self._made:
            if requests <= limits.requests and tokens <= limits.tokens:
                break
            requests -= each.requests
            tokens -= each.all_tokens
            room_at = each.at + WINDOW_SECONDS
        return room_at - now


# The worker's pacer: every Decisions call the process makes shares it
PACER = Pacer()


async def decide(
    choice: ModelChoice,
    api_key: str,
    request: DecisionRequest,
    *,
    paid_tier: bool,
    http: httpx2.AsyncClient | None = None,
    pacer: Pacer = PACER,
    following: Made | None = None,
) -> tuple[Outcome[Answers], Made | None]:
    """Ask the request's questions with the choice's model, if the pacer lets the call
    through: the outcome, and the call as the pacer counted it. `paid_tier` says whether the key
    is on Google's paid tier, by which the call is paced, and costs its model's price or
    nothing. `following` is the call the request follows up; `http` replaces the SDK's own HTTP
    client, as in tests. The SDK never retries: the run's queue does."""
    made = pacer.let_through(request, following, PAID_TIER if paid_tier else FREE_TIER)
    if not isinstance(made, Made):
        reason = "The worker put the call off to keep within Google's rate limit"
        return _outcome(choice, Failure("rate_limited", reason, put_off_for=made)), None
    options = types.HttpOptions(
        timeout=TIMEOUT_MS,
        httpx_async_client=http,
        retry_options=types.HttpRetryOptions(attempts=1),  # the first try only
    )
    try:
        # A client per call, closed after it: the worker connects afresh on every attempt
        async with genai.Client(api_key=api_key, http_options=options).aio as client:
            response = await client.decisions.create(
                model=choice.model,
                input=request.input,
                questions=_questions(request.questions),
                api_version=API_VERSION,
            )
    except _interactions.APIStatusError as error:
        if error.status_code == RATE_LIMITED:
            pacer.put_off_by_google()
        return _outcome(choice, _failure(error)), made
    except _interactions.APIResponseValidationError as error:
        reason = f"Google's answer was not of the Decisions API's shape: {error.message}"
        return _outcome(choice, Failure("malformed", reason)), made
    except _interactions.APIError as error:  # no connection, a timeout, or anything else
        failure = Failure("error", f"The Decisions API call failed: {error!r}")
        return _outcome(choice, failure), made
    usage = _usage(getattr(response, "usage", None))
    pacer.counted(made, usage.input_tokens + usage.cache_read_tokens)
    outcome = _outcome(choice, _answers(response, request), usage)
    return replace(outcome, free_tier=not paid_tier), made


def _questions(questions: Mapping[str, Question]) -> dict[str, Any]:
    """The questions in the API's shape."""
    return {key: _question(question) for key, question in questions.items()}


def _question(question: Question) -> dict[str, Any]:
    if isinstance(question, ChoiceQuestion):
        return {
            "type": "choice",
            "instructions": question.instructions,
            "criteria": dict(question.options),
        }
    criteria = {
        name: value
        for name, value in (
            ("true_description", question.true_description),
            ("false_description", question.false_description),
        )
        if value is not None
    }
    shaped: dict[str, Any] = {"type": "noul", "instructions": question.instructions}
    if criteria:
        shaped["criteria"] = criteria
    return shaped


def _answers(response: Any, request: DecisionRequest) -> Answers | Failure:
    """Every question's answer, in the range Google promises; or why the answer is not
    one: Google blocked the input, or the answer, or an answer in it, is not of the shape
    asked for. Never raises, whatever came back, so that the call's tokens are reported."""
    try:
        return _read_answers(response, request)
    except Exception as error:
        return Failure("malformed", f"Google's answer could not be read: {error!r}")


def _read_answers(response: Any, request: DecisionRequest) -> Answers | Failure:
    feedback = getattr(response, "prompt_feedback", None)
    block_reason = getattr(feedback, "block_reason", None)
    if block_reason:
        detail = getattr(feedback, "block_reason_message", None) or block_reason
        return Failure("refusal", f"Google blocked the input: {detail}")
    given = getattr(response, "answers", None) or {}
    if not isinstance(given, Mapping):
        return Failure("malformed", "The answers were not keyed by question")
    answers: dict[str, Answer] = {}
    for key, question in request.questions.items():
        answer = _answer(given.get(key), question)
        if answer is None:
            return Failure("malformed", f"The answer to {key!r} was missing or of the wrong kind")
        answers[key] = answer
    return answers


def _answer(given: Any, question: Question) -> Answer | None:
    if isinstance(question, ChoiceQuestion):
        choice = getattr(given, "choice", None)
        probabilities = getattr(given, "probabilities", None)
        if not isinstance(choice, str) or choice not in question.options:
            return None
        if not isinstance(probabilities, Mapping) or not all(
            option in question.options and _probability(value)
            for option, value in probabilities.items()
        ):
            return None
        return ChoiceAnswer(
            choice=choice,
            probabilities={option: float(value) for option, value in probabilities.items()},
        )
    noul: Any = getattr(given, "noul", None)
    if not _probability(noul):
        return None
    return NoulAnswer(noul=float(noul))


def _probability(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and 0.0 <= value <= 1.0


def _usage(usage: Any) -> Usage:
    """The tokens Google counted: its input count includes what it read from its cache,
    which it writes on its own. A count missing, or not a count, is none we know of."""
    total = _count(usage, "total_input_tokens")
    cached = min(_count(usage, "total_cached_tokens"), total)
    return Usage(
        input_tokens=total - cached,
        cache_read_tokens=cached,
        cache_write_tokens=None,
        output_tokens=_count(usage, "total_output_tokens"),
    )


def _count(usage: Any, name: str) -> int:
    value = getattr(usage, name, None)
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _failure(error: _interactions.APIStatusError) -> Failure:
    """The kind of failure Google's error answer is, as for the Gemini API."""
    code: int = error.status_code or 0
    words = f"{error.message} {error.body}".lower()
    if code == 401 or (code in ACCOUNT_REFUSALS and any(each in words for each in ACCOUNT_WORDS)):
        return Failure("account", f"Google refuses calls for the account: {error.message}")
    if code == RATE_LIMITED:
        return Failure(
            "rate_limited", f"Google put the call off for its rate limit: {error.message}"
        )
    if code in TRANSIENT or code >= 500:
        return Failure("error", f"The Decisions API call failed: {error.message}")
    return Failure("rejected", f"Google rejected the request: {error.message}")


def _outcome(
    choice: ModelChoice, result: Answers | Failure, usage: Usage | None = None
) -> Outcome[Answers]:
    """The call's outcome, with the model asked for: the API names none back."""
    return Outcome(
        result=result,
        provider="google",
        model=choice.model,
        prompt_version=DECISIONS_VERSION,
        usage=usage,
    )
