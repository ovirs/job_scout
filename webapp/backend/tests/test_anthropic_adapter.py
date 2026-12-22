"""The Anthropic adapter, against Anthropic's Messages API answering as its API reference
shows: what it asks for. No real key is used."""

import json
import uuid
from typing import Any

import httpx2
import pytest

from job_scout.evaluations.prompt import EvaluationPrompt
from job_scout.llm.anthropic_adapter import AnthropicLlm
from job_scout.llm.interface import Failure, ModelChoice, Usage
from job_scout.prompts import PIPELINE_EXTRACTION

OWNER = uuid.UUID("0f0e0d0c-0b0a-0908-0706-050403020100")

MESSAGE = {
    "id": "msg_1",
    "type": "message",
    "role": "assistant",
    "model": "claude-sonnet-5-5",
    "content": [{"type": "text", "text": "{}"}],
    "stop_reason": "end_turn",
    "stop_sequence": None,
    "usage": {"input_tokens": 10, "output_tokens": 2},
}


class Anthropic:
    """Anthropic's API, answering every request with one message and recording the bodies."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(json.loads(request.content))
        return httpx2.Response(200, json=MESSAGE)


async def evaluate(effort: str | None) -> dict[str, Any]:
    """The request body of one Evaluation on Claude Sonnet 5.5 at the effort."""
    anthropic = Anthropic()
    llm = AnthropicLlm(
        ModelChoice(provider="anthropic", model="claude-sonnet-5-5", effort=effort),
        "a-key",
        OWNER,
        http=httpx2.AsyncClient(transport=httpx2.MockTransport(anthropic)),
    )
    await llm.evaluate(EvaluationPrompt(user_inputs="Inputs", posting="Posting"))
    [request] = anthropic.requests
    return request


async def test_an_evaluation_at_medium_effort_asks_for_medium_effort() -> None:
    request = await evaluate("medium")

    assert request["model"] == "claude-sonnet-5-5"
    assert request["output_config"]["effort"] == "medium"


async def test_an_evaluation_at_the_providers_default_effort_names_none() -> None:
    request = await evaluate(None)

    assert "effort" not in request["output_config"]


async def test_a_pipeline_extraction_sends_its_prompt_and_the_posting_text_alone() -> None:
    anthropic = Anthropic()
    llm = AnthropicLlm(
        ModelChoice(provider="anthropic", model="claude-sonnet-5-5", effort=None),
        "a-key",
        OWNER,
        http=httpx2.AsyncClient(transport=httpx2.MockTransport(anthropic)),
    )

    await llm.extract_pipeline_posting("<job_posting>\nTitle: Data Engineer\n</job_posting>")

    [request] = anthropic.requests
    assert request["system"] == PIPELINE_EXTRACTION.text
    assert request["messages"] == [
        {"role": "user", "content": "<job_posting>\nTitle: Data Engineer\n</job_posting>"}
    ]
    schema = request["output_config"]["format"]["schema"]
    assert "salary_ranges" in schema["properties"]
    assert "description_first_line" not in schema["properties"]


# The tokens each call used


async def answer(message: dict[str, Any], status: int = 200) -> Any:
    def answering(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(status, json=message)

    llm = AnthropicLlm(
        ModelChoice(provider="anthropic", model="claude-sonnet-5-5", effort=None),
        "a-key",
        OWNER,
        http=httpx2.AsyncClient(transport=httpx2.MockTransport(answering)),
    )
    return await llm.write_location_search_words("remote in US")


async def test_the_tokens_anthropic_reports_come_with_the_answer() -> None:
    outcome = await answer(
        {
            **MESSAGE,
            "content": [{"type": "text", "text": '{"search_words": ["remote"]}'}],
            "usage": {
                "input_tokens": 12,
                "cache_read_input_tokens": 3000,
                "cache_creation_input_tokens": 400,
                "output_tokens": 30,
            },
        }
    )

    assert outcome.usage == Usage(
        input_tokens=12, cache_read_tokens=3000, cache_write_tokens=400, output_tokens=30
    )


async def test_a_refused_answer_still_reports_its_tokens() -> None:
    outcome = await answer({**MESSAGE, "content": [], "stop_reason": "refusal"})

    assert outcome.result == Failure("refusal", "The model declined to answer")
    assert outcome.usage == Usage(
        input_tokens=10, cache_read_tokens=0, cache_write_tokens=0, output_tokens=2
    )


async def test_a_request_anthropic_refused_used_no_tokens() -> None:
    outcome = await answer(
        {"type": "error", "error": {"type": "invalid_request_error", "message": "No"}}, status=400
    )

    assert isinstance(outcome.result, Failure)
    assert outcome.usage is None


# What Anthropic refuses: the request, or every call because of the account


def anthropic_error(kind: str, message: str) -> dict[str, Any]:
    return {"type": "error", "error": {"type": kind, "message": message}}


NO_CREDIT = (
    "Your credit balance is too low to access the Anthropic API."
    " Please go to Plans & Billing to upgrade or purchase credits."
)
SPENDING_LIMIT = (
    "You have reached your specified API usage limits."
    " You will regain access on 2027-01-01 at 00:00 UTC."
)


@pytest.mark.parametrize(
    ("status", "body", "kind"),
    [
        pytest.param(
            400, anthropic_error("invalid_request_error", NO_CREDIT), "account", id="no credit"
        ),
        pytest.param(
            400,
            anthropic_error("invalid_request_error", SPENDING_LIMIT),
            "account",
            id="the spending limit",
        ),
        pytest.param(
            402,
            anthropic_error("billing_error", "Payment is required"),
            "account",
            id="a billing error",
        ),
        pytest.param(
            401,
            anthropic_error("authentication_error", "invalid x-api-key"),
            "account",
            id="a bad key",
        ),
        pytest.param(
            400,
            anthropic_error("invalid_request_error", "effort: Input should be 'low' or 'high'"),
            "rejected",
            id="a bad request",
        ),
        pytest.param(
            429,
            anthropic_error("rate_limit_error", "Number of requests has exceeded your rate limit"),
            "rate_limited",
            id="the rate limit",
        ),
    ],
)
async def test_each_refusal_becomes_its_kind(status: int, body: Any, kind: str) -> None:
    requests: list[httpx2.Request] = []

    def answering(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return httpx2.Response(status, json=body)

    llm = AnthropicLlm(
        ModelChoice(provider="anthropic", model="claude-sonnet-5-5", effort=None),
        "a-key",
        OWNER,
        http=httpx2.AsyncClient(transport=httpx2.MockTransport(answering)),
    )
    outcome = await llm.write_location_search_words("remote in US")

    assert isinstance(outcome.result, Failure)
    assert outcome.result.kind == kind
    assert body["error"]["message"] in outcome.result.reason
    assert outcome.usage is None
    assert len(requests) == 1  # the SDK never retries: the run's queue does
