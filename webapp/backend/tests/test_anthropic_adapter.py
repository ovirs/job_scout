"""The Anthropic adapter, against Anthropic's Messages API answering as its API reference
shows: what it asks for. No real key is used."""

import json
import uuid
from typing import Any

import httpx2

from job_scout.evaluations.prompt import EvaluationPrompt
from job_scout.llm.anthropic_adapter import AnthropicLlm
from job_scout.llm.interface import ModelChoice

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
