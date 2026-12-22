"""The Gemini Decisions adapter, against Google's Decisions API answering in the shape the
`google-genai` SDK reads: what it asks for, how each answer or failure becomes an outcome,
and how the worker paces its calls. No real key is used."""

import asyncio
import json
import uuid
from typing import Any

import httpx2
import pytest

from job_scout.llm import gemini_decisions
from job_scout.llm.decisions import (
    DECISIONS_VERSION,
    ChoiceAnswer,
    ChoiceQuestion,
    DecisionRequest,
    NoulAnswer,
    NoulQuestion,
)
from job_scout.llm.gemini_adapter import GeminiLlm
from job_scout.llm.gemini_decisions import BACK_OFF_SECONDS, Pacer
from job_scout.llm.interface import Failure, ModelChoice, Usage

CHOICE = ModelChoice(provider="google", model="gemini-decision-2", effort=None)

REQUEST = DecisionRequest(
    input=json.dumps({"title": "Data Engineer", "location": "Remote, US"}),
    questions={
        "title": NoulQuestion(
            instructions="Is the job title the same role?",
            true_description="The same kind of work.",
            false_description="Different work.",
        ),
        "focus_1": NoulQuestion(instructions="Does the job fit this focus?"),
        "target_title": ChoiceQuestion(
            instructions="Which target title?",
            options={"target_1": "Data Engineer", "other": "None of the target titles."},
        ),
    },
)

ANSWERS = {
    "title": {"type": "noul", "noul": 0.93, "confidence": 0.86},
    "focus_1": {"type": "noul", "noul": 0.0, "confidence": 1.0},
    "target_title": {
        "type": "choice",
        "choice": "target_1",
        "probabilities": {"target_1": 0.8, "other": 0.2},
    },
}

USAGE = {"total_input_tokens": 520, "total_cached_tokens": 120, "total_tokens": 520}


def answer(answers: dict[str, Any] = ANSWERS, **fields: Any) -> dict[str, Any]:
    return {"answers": answers, "usage": USAGE, **fields}


def error(code: int, status: str, message: str) -> dict[str, Any]:
    return {"error": {"code": code, "message": message, "status": status}}


class Google:
    """Google's API, answering every request in turn with the next response (the last one
    repeating) and recording each request."""

    def __init__(self, *responses: tuple[int, Any]) -> None:
        self.requests: list[httpx2.Request] = []
        self._responses = list(responses)

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        status, body = self._responses[0] if len(self._responses) == 1 else self._responses.pop(0)
        return httpx2.Response(status, json=body)

    def bodies(self) -> list[dict[str, Any]]:
        return [json.loads(request.content) for request in self.requests]


class Clock:
    """A clock that moves only when slept on."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.slept.append(round(seconds, 3))
        self.now += seconds


def a_pacer(clock: Clock | None = None) -> Pacer:
    clock = clock or Clock()
    return Pacer(clock=clock, sleep=clock.sleep)


async def decide(google: Google, pacer: Pacer | None = None) -> Any:
    llm = GeminiLlm(
        CHOICE,
        "a-key",
        uuid.uuid4(),
        http=httpx2.AsyncClient(transport=httpx2.MockTransport(google)),
        pacer=pacer or a_pacer(),
    )
    return await llm.decide(REQUEST)


async def test_the_questions_go_to_the_v1beta_decisions_endpoint_with_the_model() -> None:
    google = Google((200, answer()))

    await decide(google)

    [request] = google.requests
    assert request.method == "POST"
    assert request.url.path == "/v1beta/decisions"
    assert request.headers["x-goog-api-key"] == "a-key"
    assert google.bodies() == [
        {
            "model": "gemini-decision-2",
            "input": REQUEST.input,
            "questions": {
                "title": {
                    "type": "noul",
                    "instructions": "Is the job title the same role?",
                    "criteria": {
                        "true_description": "The same kind of work.",
                        "false_description": "Different work.",
                    },
                },
                # Without descriptions of yes and no, when it has none
                "focus_1": {"type": "noul", "instructions": "Does the job fit this focus?"},
                "target_title": {
                    "type": "choice",
                    "instructions": "Which target title?",
                    "criteria": {
                        "target_1": "Data Engineer",
                        "other": "None of the target titles.",
                    },
                },
            },
        }
    ]


async def test_every_answer_is_returned_with_the_tokens_google_counted() -> None:
    outcome = await decide(Google((200, answer())))

    assert outcome.result == {
        "title": NoulAnswer(noul=0.93),
        "focus_1": NoulAnswer(noul=0.0),
        "target_title": ChoiceAnswer(
            choice="target_1", probabilities={"target_1": 0.8, "other": 0.2}
        ),
    }
    assert (outcome.provider, outcome.model, outcome.prompt_version) == (
        "google",
        "gemini-decision-2",
        DECISIONS_VERSION,
    )
    # Its input count includes what it read from its cache
    assert outcome.usage == Usage(
        input_tokens=400, cache_read_tokens=120, cache_write_tokens=None, output_tokens=0
    )


@pytest.mark.parametrize(
    "answers",
    [
        {key: value for key, value in ANSWERS.items() if key != "title"},  # one missing
        {**ANSWERS, "title": {"type": "noul", "noul": 1.2, "confidence": 0.9}},  # out of range
        {**ANSWERS, "title": ANSWERS["target_title"]},  # a choice for a noul
        {
            **ANSWERS,
            "target_title": {"type": "choice", "choice": "target_9", "probabilities": {}},
        },  # an option not offered
    ],
)
async def test_an_answer_missing_or_not_as_asked_is_malformed(answers: dict[str, Any]) -> None:
    outcome = await decide(Google((200, answer(answers))))

    assert isinstance(outcome.result, Failure)
    assert outcome.result.kind == "malformed"
    assert outcome.usage is not None  # the call was made, and its tokens counted


async def test_input_google_blocked_is_a_refusal() -> None:
    blocked = {"prompt_feedback": {"block_reason": "safety"}, "usage": USAGE}

    outcome = await decide(Google((200, blocked)))

    assert outcome.result == Failure("refusal", "Google blocked the input: safety")


@pytest.mark.parametrize(
    ("status", "body", "kind"),
    [
        (401, error(401, "UNAUTHENTICATED", "Request had invalid credentials."), "account"),
        (400, error(400, "INVALID_ARGUMENT", "API key not valid."), "account"),
        (403, error(403, "PERMISSION_DENIED", "Billing is not enabled."), "account"),
        (429, error(429, "RESOURCE_EXHAUSTED", "Quota exceeded."), "rate_limited"),
        (500, error(500, "INTERNAL", "Internal error."), "error"),
        (503, error(503, "UNAVAILABLE", "The model is overloaded."), "error"),
        (404, error(404, "NOT_FOUND", "models/gemini-decision-9 is not found."), "rejected"),
        (400, error(400, "INVALID_ARGUMENT", "Too many questions."), "rejected"),
    ],
)
async def test_each_error_google_answers_is_a_kind_of_failure_and_never_retried_here(
    status: int, body: dict[str, Any], kind: str
) -> None:
    google = Google((status, body))

    outcome = await decide(google)

    assert isinstance(outcome.result, Failure)
    assert outcome.result.kind == kind
    assert outcome.usage is None
    # The SDK's own retries are off: the run's queue retries
    assert len(google.requests) == 1


async def test_a_connection_that_fails_is_an_error() -> None:
    def unreachable(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("no route to host", request=request)

    llm = GeminiLlm(
        CHOICE,
        "a-key",
        uuid.uuid4(),
        http=httpx2.AsyncClient(transport=httpx2.MockTransport(unreachable)),
        pacer=a_pacer(),
    )
    outcome = await llm.decide(REQUEST)

    assert isinstance(outcome.result, Failure)
    assert outcome.result.kind == "error"


async def test_an_answer_that_is_not_json_is_a_failure_not_an_exception() -> None:
    def gateway(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200, text="<html>Bad gateway</html>", headers={"content-type": "text/html"}
        )

    llm = GeminiLlm(
        CHOICE,
        "a-key",
        uuid.uuid4(),
        http=httpx2.AsyncClient(transport=httpx2.MockTransport(gateway)),
        pacer=a_pacer(),
    )
    outcome = await llm.decide(REQUEST)

    assert isinstance(outcome.result, Failure)
    assert outcome.result.kind in ("malformed", "error")


async def test_answers_not_keyed_by_question_are_malformed_with_their_tokens() -> None:
    outcome = await decide(Google((200, answer(["bad"]))))  # type: ignore[arg-type]

    assert outcome.result == Failure("malformed", "The answers were not keyed by question")
    assert outcome.usage is not None


# Pacing


async def test_calls_are_spaced_to_keep_within_the_free_tiers_requests_a_minute() -> None:
    clock = Clock()
    pacer = a_pacer(clock)
    google = Google((200, answer(usage={"total_input_tokens": 10})))

    for _ in range(3):
        await decide(google, pacer)

    # The first goes at once; the others each a third of a second after the one before
    spacing = round(60 / gemini_decisions.REQUESTS_PER_MINUTE, 3)
    assert clock.slept == [spacing, spacing]


async def test_calls_are_spaced_by_the_tokens_each_used_within_the_tokens_a_minute() -> None:
    clock = Clock()
    pacer = a_pacer(clock)
    google = Google((200, answer()))

    await decide(google, pacer)
    await decide(google, pacer)

    # 520 tokens, of the 45,000 a minute it keeps to
    assert clock.slept == [round(520 * 60 / gemini_decisions.TOKENS_PER_MINUTE, 3)]


async def test_after_google_puts_a_call_off_none_is_made_for_a_minute_nor_waits_for_it() -> None:
    clock = Clock()
    pacer = a_pacer(clock)
    google = Google((429, error(429, "RESOURCE_EXHAUSTED", "Quota exceeded.")), (200, answer()))

    first = await decide(google, pacer)
    held_back = await decide(google, pacer)

    assert first.result.kind == "rate_limited"
    # Put off without a call, for when the minute is up, rather than held for it
    assert held_back.result.put_off_for == BACK_OFF_SECONDS
    assert held_back.usage is None
    assert len(google.requests) == 1
    assert clock.slept == []

    clock.now += BACK_OFF_SECONDS
    after = await decide(google, pacer)

    assert after.result["title"] == NoulAnswer(noul=0.93)


async def test_a_call_kept_waiting_by_one_under_way_gives_up_its_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(gemini_decisions, "LONGEST_TURN_WAIT_SECONDS", 0.05)
    pacer = a_pacer()
    released = asyncio.Event()

    async def slow(request: httpx2.Request) -> httpx2.Response:
        await released.wait()
        return httpx2.Response(200, json=answer())

    under_way = asyncio.create_task(decide(slow, pacer))  # type: ignore[arg-type]
    await asyncio.sleep(0.01)

    waiting = await decide(Google((200, answer())), pacer)
    released.set()

    # Put off, unmade, for its run to be queued again
    assert waiting.result == Failure(
        "rate_limited",
        "The worker held the call back to keep within Google's rate limit",
        put_off_for=0.05,
    )
    assert (await under_way).result["title"] == NoulAnswer(noul=0.93)
