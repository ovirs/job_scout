"""The Gemini Decisions adapter, against Google's Decisions API answering in the shape the
`google-genai` SDK reads: what it asks for, how each answer or failure becomes an outcome,
and how the worker paces its calls. No real key is used."""

import json
import uuid
from dataclasses import replace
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
from job_scout.llm.gemini_decisions import BACK_OFF_SECONDS, FREE_TIER, PAID_TIER, Limits, Pacer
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
    """A clock that moves only when told to."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def a_pacer(clock: Clock | None = None) -> Pacer:
    return Pacer(clock=clock or Clock())


def connect(google: Any, pacer: Pacer | None = None, paid_tier: bool = False) -> GeminiLlm:
    """One attempt's connection to Google, with a key on the free tier unless told otherwise."""
    return GeminiLlm(
        CHOICE,
        "a-key",
        uuid.uuid4(),
        paid_tier,
        http=httpx2.AsyncClient(transport=httpx2.MockTransport(google)),
        pacer=pacer or a_pacer(),
    )


async def decide(
    google: Any,
    pacer: Pacer | None = None,
    request: DecisionRequest = REQUEST,
    *,
    paid_tier: bool = False,
) -> Any:
    return await connect(google, pacer, paid_tier).decide(request)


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
        {
            **ANSWERS,
            "target_title": {
                "type": "choice",
                "choice": "target_1",
                "probabilities": {"target_1": "bad", "other": 0.2},
            },
        },  # a probability that is not a number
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


async def test_feedback_not_of_its_shape_blocks_nothing_and_raises_nothing() -> None:
    outcome = await decide(Google((200, answer(prompt_feedback=["bad"]))))

    assert outcome.result["title"] == NoulAnswer(noul=0.93)
    assert outcome.usage is not None


async def test_answers_not_keyed_by_question_are_malformed_with_their_tokens() -> None:
    outcome = await decide(Google((200, answer(["bad"]))))  # type: ignore[arg-type]

    assert outcome.result == Failure("malformed", "The answers were not keyed by question")
    assert outcome.usage is not None


# Pacing

PUT_OFF = "The worker put the call off to keep within Google's rate limit"


def counted(tokens: int) -> dict[str, Any]:
    return answer(usage={"total_input_tokens": tokens})


async def test_calls_go_at_once_until_the_minute_has_no_room_left_for_another_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(gemini_decisions, "FREE_TIER", Limits(requests=2, tokens=45_000))
    clock = Clock()
    pacer = a_pacer(clock)
    google = Google((200, counted(10)))

    await decide(google, pacer)
    clock.now += 15
    await decide(google, pacer)
    put_off = await decide(google, pacer)

    # Not made, nor waited for: put off until the first call leaves the minute
    assert put_off.result == Failure("rate_limited", PUT_OFF, put_off_for=45.0)
    assert put_off.usage is None
    assert len(google.requests) == 2

    clock.now += 45
    assert (await decide(google, pacer)).result["title"] == NoulAnswer(noul=0.93)


async def test_the_tokens_google_counted_are_kept_within_the_tokens_a_minute(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(gemini_decisions, "FREE_TIER", Limits(requests=180, tokens=1000))
    clock = Clock()
    pacer = a_pacer(clock)
    google = Google((200, counted(600)))

    await decide(google, pacer)
    clock.now += 10
    await decide(google, pacer)  # in the room left by the first one's estimate
    clock.now += 10
    put_off = await decide(google, pacer)

    # 1,200 tokens counted: room again once the first call's 600 leave the minute
    assert put_off.result.put_off_for == 40.0
    assert len(google.requests) == 2


def test_each_tiers_limits_are_googles_with_a_margin_of_a_tenth() -> None:
    assert FREE_TIER == Limits(requests=180, tokens=45_000)
    assert PAID_TIER == Limits(requests=4_050, tokens=2_700_000)


@pytest.mark.parametrize(("paid_tier", "limits"), [(False, FREE_TIER), (True, PAID_TIER)])
async def test_a_minute_holds_as_many_requests_as_the_keys_tier_allows(
    paid_tier: bool, limits: Limits
) -> None:
    pacer = a_pacer()
    # Made straight on the pacer, but for the last two: thousands of HTTP calls prove no more
    for _ in range(limits.requests - 1):
        made = pacer.let_through(replace(REQUEST, input="", questions={}), None, limits)
        assert not isinstance(made, float)
    google = Google((200, counted(10)))

    last = await decide(google, pacer, paid_tier=paid_tier)
    put_off = await decide(google, pacer, paid_tier=paid_tier)

    assert not isinstance(last.result, Failure)
    assert put_off.result == Failure("rate_limited", PUT_OFF, put_off_for=60.0)


@pytest.mark.parametrize(("paid_tier", "limits"), [(False, FREE_TIER), (True, PAID_TIER)])
async def test_a_minute_holds_as_many_tokens_as_the_keys_tier_allows(
    paid_tier: bool, limits: Limits
) -> None:
    pacer = a_pacer()
    google = Google((200, counted(limits.tokens - 200)), (200, counted(200)))

    await decide(google, pacer, paid_tier=paid_tier)
    last = await decide(google, pacer, paid_tier=paid_tier)
    put_off = await decide(google, pacer, paid_tier=paid_tier)

    assert not isinstance(last.result, Failure)
    assert put_off.result.put_off_for == 60.0


async def test_moving_to_the_paid_tier_lets_the_next_call_through_and_counts_those_before() -> None:
    clock = Clock()
    pacer = a_pacer(clock)
    google = Google(
        (200, counted(45_000)), (200, counted(PAID_TIER.tokens - 45_000)), (200, counted(10))
    )
    await decide(google, pacer)
    assert (await decide(google, pacer)).result.put_off_for == 60.0

    clock.now += 10
    assert not isinstance((await decide(google, pacer, paid_tier=True)).result, Failure)

    # Full with the free tier's call among them, until that one leaves the minute
    assert (await decide(google, pacer, paid_tier=True)).result.put_off_for == 50.0
    clock.now += 50
    assert not isinstance((await decide(google, pacer, paid_tier=True)).result, Failure)


async def test_moving_to_the_free_tier_counts_the_paid_tiers_calls_for_their_minute() -> None:
    clock = Clock()
    pacer = a_pacer(clock)
    google = Google((200, counted(100_000)), (200, counted(40_000)), (200, counted(10)))
    await decide(google, pacer, paid_tier=True)
    clock.now += 20
    await decide(google, pacer, paid_tier=True)

    # 140,000 tokens in the minute: room on the free tier once the first 100,000 leave it
    assert (await decide(google, pacer)).result.put_off_for == 40.0
    clock.now += 40
    assert not isinstance((await decide(google, pacer)).result, Failure)


async def test_a_call_says_whether_it_was_made_on_the_free_tier() -> None:
    malformed = answer({})

    assert (await decide(Google((200, answer())))).free_tier is True
    assert (await decide(Google((200, malformed)))).free_tier is True
    assert (await decide(Google((200, answer())), paid_tier=True)).free_tier is False


@pytest.mark.parametrize("then_paid", [False, True])
@pytest.mark.parametrize("paid_tier", [False, True])
async def test_after_google_puts_a_call_off_none_is_made_for_a_minute_nor_waited_for(
    paid_tier: bool, then_paid: bool
) -> None:
    clock = Clock()
    pacer = a_pacer(clock)
    google = Google((429, error(429, "RESOURCE_EXHAUSTED", "Quota exceeded.")), (200, answer()))

    first = await decide(google, pacer, paid_tier=paid_tier)
    held_back = await decide(google, pacer, paid_tier=then_paid)  # whatever the tier then

    # Google's own putting off is a failure for the queue to retry
    assert (first.result.kind, first.result.put_off_for) == ("rate_limited", None)
    assert held_back.result == Failure("rate_limited", PUT_OFF, put_off_for=BACK_OFF_SECONDS)
    assert len(google.requests) == 1

    clock.now += BACK_OFF_SECONDS
    assert (await decide(google, pacer, paid_tier=then_paid)).result["title"] == NoulAnswer(
        noul=0.93
    )


async def test_a_follow_up_goes_in_the_room_kept_for_it_when_the_call_before_went(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(gemini_decisions, "FREE_TIER", Limits(requests=3, tokens=45_000))
    pacer = a_pacer()
    google = Google((200, counted(10)))
    may_follow = replace(REQUEST, follow_up_size=2_000)
    follow_up = replace(REQUEST, follow_up=True)

    attempt = connect(google, pacer)
    assert not isinstance((await attempt.decide(may_follow)).result, Failure)
    # Its follow-up's request kept: one other request has room, the next none
    assert not isinstance((await decide(google, pacer)).result, Failure)
    assert (await decide(google, pacer)).result.put_off_for is not None

    assert not isinstance((await attempt.decide(follow_up)).result, Failure)
    assert len(google.requests) == 3


async def test_a_call_that_may_be_followed_up_waits_for_room_for_both(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(gemini_decisions, "FREE_TIER", Limits(requests=180, tokens=1000))
    pacer = a_pacer()
    google = Google((200, counted(500)))
    await decide(google, pacer)

    # 2,000 characters, about 500 tokens, may follow: no room for both until the minute is up
    outcome = await decide(google, pacer, replace(REQUEST, follow_up_size=2_000))

    assert outcome.result.put_off_for == 60.0
    assert len(google.requests) == 1


async def test_no_follow_up_is_made_while_google_puts_calls_off_either() -> None:
    clock = Clock()
    pacer = a_pacer(clock)
    google = Google((200, counted(10)), (429, error(429, "RESOURCE_EXHAUSTED", "Quota.")))
    attempt = connect(google, pacer)
    await attempt.decide(replace(REQUEST, follow_up_size=2_000))
    await decide(google, pacer)  # another run's call, which Google puts off

    clock.now += 1
    outcome = await attempt.decide(replace(REQUEST, follow_up=True))

    assert isinstance(outcome.result, Failure)
    assert outcome.result.put_off_for == BACK_OFF_SECONDS - 1
    assert len(google.requests) == 2
