"""The Gemini Decisions adapter: Google's Gemini Decisions API (`POST /v1beta/decisions`)
through the `google-genai` SDK's `client.aio.decisions.create`, with a run's model and its
owner's key.

The worker paces its calls itself (see `Pacer`), so that a first run of tens of thousands
of postings stays within the free tier's limits, and makes none for a while once Google puts
one off for its rate limit. A call whose turn is too far off is not made but put off (see
`Failure.put_off_for`), so that no call waits long in one of the worker's slots; one Google
puts off is reported as `rate_limited`, which the run's queue retries. Tested against canned
HTTP answers.
"""

import asyncio
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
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
)
from job_scout.llm.gemini_client import TIMEOUT_MS
from job_scout.llm.interface import Failure, ModelChoice, Outcome, Usage

API_VERSION = "v1beta"

# The free tier's limits for the Decisions models, with a margin: 200 requests and 50,000
# tokens a minute. The paid tiers allow far more, but the app has no tier Setting, so it
# keeps to the free one's.
REQUESTS_PER_MINUTE = 180
TOKENS_PER_MINUTE = 45_000

# How long every call waits once Google put one off for its rate limit: its limits count
# by the minute
BACK_OFF_SECONDS = 60.0

# The longest a call waits for its turn while holding one of the worker's slots. A call that
# would wait longer is put off, unmade, and its run queued again for later: Screening must
# never keep the user's own work from a slot.
LONGEST_TURN_WAIT_SECONDS = 10.0

# What Google answers when it refuses every call because of the key or the project's billing,
# as for the Gemini API (see `gemini_adapter`)
ACCOUNT_REFUSALS = frozenset({400, 401, 403})
ACCOUNT_WORDS = ("api key", "api_key", "billing", "credit")
RATE_LIMITED = 429
TRANSIENT = frozenset({408})


class NotYourTurn(Exception):
    """The call's turn would come too late to wait for it: try again in `retry_in`
    seconds."""

    def __init__(self, retry_in: float) -> None:
        super().__init__(retry_in)
        self.retry_in = retry_in


class Pacer:
    """Keeps one worker's Decisions calls within the free tier: one at a time, each spaced
    from the last by the tokens it used, and none for `BACK_OFF_SECONDS` after Google puts
    one off for its rate limit. A call whose turn is further off than
    `LONGEST_TURN_WAIT_SECONDS` is not made (`NotYourTurn`), so that the calls waiting never
    take every slot of the worker. One per worker process, shared by every call it makes."""

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._clock = clock
        self._sleep = sleep
        self._ready_at = 0.0
        # Made for the event loop in use, which a lock is bound to
        self._lock: asyncio.Lock | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    @asynccontextmanager
    async def turn(self) -> AsyncIterator["Turn"]:
        """Wait for this call's turn, holding it until the call is done; or raise
        `NotYourTurn` when it is too far off."""
        lock = self._the_lock()
        try:
            async with asyncio.timeout(LONGEST_TURN_WAIT_SECONDS):
                await lock.acquire()
        except TimeoutError:
            # Others before it: by then, one of them will have had its turn
            raise NotYourTurn(LONGEST_TURN_WAIT_SECONDS) from None
        try:
            wait = self._ready_at - self._clock()
            if wait > LONGEST_TURN_WAIT_SECONDS:
                raise NotYourTurn(wait)
            if wait > 0:
                await self._sleep(wait)
            turn = Turn()
            try:
                yield turn
            finally:
                self._ready_at = self._clock() + turn.spacing()
        finally:
            lock.release()

    def _the_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if self._lock is None or self._loop is not loop:
            self._lock, self._loop = asyncio.Lock(), loop
        return self._lock


class Turn:
    """What one call did, which sets how long the next waits."""

    def __init__(self) -> None:
        self.tokens = 0
        self.rate_limited = False

    def spacing(self) -> float:
        if self.rate_limited:
            return BACK_OFF_SECONDS
        return max(60 / REQUESTS_PER_MINUTE, self.tokens * 60 / TOKENS_PER_MINUTE)


# The worker's pacer: every Decisions call the process makes shares it
PACER = Pacer()


async def decide(
    choice: ModelChoice,
    api_key: str,
    request: DecisionRequest,
    *,
    http: httpx2.AsyncClient | None = None,
    pacer: Pacer = PACER,
) -> Outcome[Answers]:
    """Ask the request's questions with the choice's model; `http` replaces the SDK's own
    HTTP client, as in tests. The SDK never retries: the run's queue does."""
    options = types.HttpOptions(
        timeout=TIMEOUT_MS,
        httpx_async_client=http,
        retry_options=types.HttpRetryOptions(attempts=1),  # the first try only
    )
    try:
        async with pacer.turn() as turn:
            return await _call(choice, api_key, request, options, turn)
    except NotYourTurn as not_yet:
        reason = "The worker held the call back to keep within Google's rate limit"
        return _outcome(choice, Failure("rate_limited", reason, put_off_for=not_yet.retry_in))


async def _call(
    choice: ModelChoice,
    api_key: str,
    request: DecisionRequest,
    options: types.HttpOptions,
    turn: "Turn",
) -> Outcome[Answers]:
    """Make the call in its turn, telling the turn what the call did."""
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
        turn.rate_limited = error.status_code == RATE_LIMITED
        return _outcome(choice, _failure(error))
    except _interactions.APIResponseValidationError as error:
        reason = f"Google's answer was not of the Decisions API's shape: {error.message}"
        return _outcome(choice, Failure("malformed", reason))
    except _interactions.APIError as error:  # no connection, a timeout, or anything else
        return _outcome(choice, Failure("error", f"The Decisions API call failed: {error!r}"))
    usage = _usage(response.usage)
    turn.tokens = usage.input_tokens + usage.cache_read_tokens
    return _outcome(choice, _answers(response, request), usage)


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
    one: Google blocked the input, or an answer is missing or of the wrong kind."""
    feedback = response.prompt_feedback
    if feedback is not None and feedback.block_reason:
        detail = feedback.block_reason_message or feedback.block_reason
        return Failure("refusal", f"Google blocked the input: {detail}")
    given = response.answers or {}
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
        if not isinstance(probabilities, dict):
            return None
        return ChoiceAnswer(choice=choice, probabilities=dict(probabilities))
    noul = getattr(given, "noul", None)
    if not isinstance(noul, int | float) or not 0.0 <= noul <= 1.0:
        return None
    return NoulAnswer(noul=float(noul))


def _usage(usage: Any) -> Usage:
    """The tokens Google counted: its input count includes what it read from its cache,
    which it writes on its own. An answer without a count used none we know of."""
    total = (None if usage is None else usage.total_input_tokens) or 0
    cached = (None if usage is None else usage.total_cached_tokens) or 0
    output = (None if usage is None else usage.total_output_tokens) or 0
    return Usage(
        input_tokens=max(0, total - cached),
        cache_read_tokens=cached,
        cache_write_tokens=None,
        output_tokens=output,
    )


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
