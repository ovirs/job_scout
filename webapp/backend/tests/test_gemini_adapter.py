"""The Gemini adapter, against Google's API answering as its REST docs show: what it asks
for, and how each answer or failure becomes a step's outcome. No real key is used."""

import base64
import json
import uuid
from typing import Any

import httpx2
import pytest

from job_scout.cover_letters.prompt import CoverLetterPrompt, CoverLetterResult
from job_scout.llm.gemini_adapter import GeminiLlm
from job_scout.llm.interface import Failure, ModelChoice, Usage
from job_scout.prompts import PIPELINE_EXTRACTION

PROMPT = CoverLetterPrompt(user_inputs="My Career Profile", request="Write for this posting")

LETTER = {"letter": "Dear hiring team", "unsupported_requirements": ["Rust"]}


def answer(text: str, finish_reason: str = "STOP") -> dict[str, Any]:
    return {
        "candidates": [
            {"content": {"role": "model", "parts": [{"text": text}]}, "finishReason": finish_reason}
        ],
        "modelVersion": "gemini-2.5-pro-002",
    }


def error(code: int, status: str, message: str) -> dict[str, Any]:
    return {"error": {"code": code, "message": message, "status": status}}


class Google:
    """Google's API, answering every request with one response and recording the bodies."""

    def __init__(self, status: int, body: Any) -> None:
        self.requests: list[dict[str, Any]] = []
        self._status = status
        self._body = body

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(json.loads(request.content))
        return httpx2.Response(self._status, json=self._body)


async def write_letter(google: Any, effort: str | None = "low") -> Any:
    llm = GeminiLlm(
        ModelChoice(provider="google", model="gemini-2.5-pro", effort=effort),
        "a-key",
        uuid.uuid4(),
        http=httpx2.AsyncClient(transport=httpx2.MockTransport(google)),
    )
    return await llm.write_cover_letter(PROMPT)


async def test_an_answer_is_checked_and_reported_with_the_model_google_names() -> None:
    outcome = await write_letter(Google(200, answer(json.dumps(LETTER))))

    assert outcome.result == CoverLetterResult.model_validate(LETTER)
    assert (outcome.provider, outcome.model) == ("google", "gemini-2.5-pro-002")


async def test_the_request_carries_the_effort_as_the_thinking_level_and_the_steps_schema() -> None:
    google = Google(200, answer(json.dumps(LETTER)))

    await write_letter(google, effort="low")

    [request] = google.requests
    config = request["generationConfig"]
    assert config["thinkingConfig"] == {"thinking_level": "LOW"}
    assert config["responseMimeType"] == "application/json"
    assert config["responseJsonSchema"]["required"] == ["letter", "unsupported_requirements"]
    # What changes rarely comes first, for Gemini's implicit caching
    assert request["contents"] == [
        {
            "role": "user",
            "parts": [{"text": "My Career Profile"}, {"text": "Write for this posting"}],
        }
    ]


async def test_a_pipeline_extraction_sends_its_prompt_and_the_posting_text_alone() -> None:
    google = Google(200, answer("{}"))
    llm = GeminiLlm(
        ModelChoice(provider="google", model="gemini-2.5-pro", effort=None),
        "a-key",
        uuid.uuid4(),
        http=httpx2.AsyncClient(transport=httpx2.MockTransport(google)),
    )

    await llm.extract_pipeline_posting("Posting text")

    [request] = google.requests
    assert request["systemInstruction"]["parts"] == [{"text": PIPELINE_EXTRACTION.text}]
    assert request["contents"] == [{"role": "user", "parts": [{"text": "Posting text"}]}]
    schema = request["generationConfig"]["responseJsonSchema"]
    assert "salary_ranges" in schema["properties"]
    assert "description_first_line" not in schema["properties"]


async def test_no_thinking_level_is_sent_for_the_providers_default_effort() -> None:
    google = Google(200, answer(json.dumps(LETTER)))

    await write_letter(google, effort=None)

    [request] = google.requests
    assert "thinkingConfig" not in request["generationConfig"]


UNSUPPORTED_LEVEL = "Thinking level MINIMAL is not supported for this model."
BAD_KEY = "API key not valid. Please pass a valid API key."
NO_BILLING = "This API method requires billing to be enabled."


@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        pytest.param(
            400,
            error(400, "INVALID_ARGUMENT", UNSUPPORTED_LEVEL),
            Failure("rejected", f"Google rejected the request: {UNSUPPORTED_LEVEL}"),
            id="an effort the model does not take",
        ),
        pytest.param(
            404,
            error(404, "NOT_FOUND", "models/gemini-9 is not found"),
            Failure("rejected", "Google rejected the request: models/gemini-9 is not found"),
            id="an unknown model",
        ),
        pytest.param(
            429,
            error(429, "RESOURCE_EXHAUSTED", "Quota exceeded"),
            Failure("rate_limited", "Google put the call off for its rate limit: Quota exceeded"),
            id="the rate limit, or prepaid credit used up",
        ),
        pytest.param(
            400,
            {
                "error": {
                    **error(400, "INVALID_ARGUMENT", BAD_KEY)["error"],
                    "details": [{"reason": "API_KEY_INVALID", "domain": "googleapis.com"}],
                }
            },
            Failure("account", f"Google refuses calls for the account: {BAD_KEY}"),
            id="a bad key",
        ),
        pytest.param(
            403,
            error(403, "PERMISSION_DENIED", NO_BILLING),
            Failure("account", f"Google refuses calls for the account: {NO_BILLING}"),
            id="billing refused",
        ),
        pytest.param(
            401,
            error(401, "UNAUTHENTICATED", "Request had invalid authentication credentials."),
            Failure(
                "account",
                "Google refuses calls for the account:"
                " Request had invalid authentication credentials.",
            ),
            id="unauthenticated",
        ),
        pytest.param(
            503,
            error(503, "UNAVAILABLE", "The model is overloaded"),
            Failure("error", "The Gemini API call failed: The model is overloaded"),
            id="a server error",
        ),
        pytest.param(
            200,
            answer("", finish_reason="SAFETY"),
            Failure("refusal", "The model declined to answer"),
            id="an answer withheld as unsafe",
        ),
        pytest.param(
            200,
            {"promptFeedback": {"blockReason": "PROHIBITED_CONTENT"}},
            Failure("refusal", "The model declined to answer"),
            id="a prompt blocked",
        ),
        pytest.param(
            200,
            answer('{"letter": "Dear', finish_reason="MAX_TOKENS"),
            Failure("malformed", "The answer was cut off at the model's output limit"),
            id="an answer cut off",
        ),
    ],
)
async def test_each_failure_becomes_its_kind(status: int, body: Any, expected: Failure) -> None:
    outcome = await write_letter(Google(status, body))

    assert outcome.result == expected
    assert outcome.provider == "google"


async def test_an_answer_without_the_steps_shape_is_malformed() -> None:
    outcome = await write_letter(Google(200, answer('{"letter": "Dear hiring team"}')))

    assert isinstance(outcome.result, Failure)
    assert outcome.result.kind == "malformed"


async def test_a_timeout_is_an_error_to_retry() -> None:
    def timing_out(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("timed out", request=request)

    outcome = await write_letter(timing_out)

    assert isinstance(outcome.result, Failure)
    assert outcome.result.kind == "error"


async def test_an_effort_that_is_not_a_thinking_level_is_rejected_without_a_call() -> None:
    google = Google(200, answer(json.dumps(LETTER)))

    outcome = await write_letter(google, effort="max")

    assert outcome.result == Failure("rejected", "Gemini has no thinking level 'max'")
    assert google.requests == []


# The tokens each call used

USAGE = {
    "promptTokenCount": 3500,
    "cachedContentTokenCount": 3000,
    "candidatesTokenCount": 300,
    "thoughtsTokenCount": 600,
    "totalTokenCount": 4400,
}


async def test_the_tokens_google_reports_come_with_the_answer_thinking_as_output() -> None:
    outcome = await write_letter(
        Google(200, {**answer(json.dumps(LETTER)), "usageMetadata": USAGE})
    )

    assert outcome.usage == Usage(
        input_tokens=500, cache_read_tokens=3000, cache_write_tokens=None, output_tokens=900
    )


async def test_a_malformed_answer_still_reports_its_tokens() -> None:
    outcome = await write_letter(
        Google(200, {**answer('{"letter": "Dear hiring team"}'), "usageMetadata": USAGE})
    )

    assert isinstance(outcome.result, Failure)
    assert outcome.result.kind == "malformed"
    assert outcome.usage is not None
    assert outcome.usage.input_tokens == 500


async def test_a_request_google_refused_used_no_tokens() -> None:
    outcome = await write_letter(Google(400, error(400, "INVALID_ARGUMENT", "Bad request")))

    assert isinstance(outcome.result, Failure)
    assert outcome.usage is None


def unfinished(text: str, token: str) -> dict[str, Any]:
    """An answer the model stopped before finishing, to be continued with the token."""
    stopped = answer(text, finish_reason="CONTINUATION")
    stopped["candidates"][0]["continuationToken"] = token
    return stopped


class GoogleInTurn:
    """Google's API, answering each request with the next of the answers, and recording the
    bodies."""

    def __init__(self, *answers: tuple[int, Any]) -> None:
        self.requests: list[dict[str, Any]] = []
        self._answers = list(answers)

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(json.loads(request.content))
        status, body = self._answers.pop(0)
        return httpx2.Response(status, json=body)


TOKEN = base64.b64encode(b"go on").decode()


async def test_an_answer_continued_is_whole_and_counts_the_tokens_of_every_request() -> None:
    letter = json.dumps(LETTER)
    google = GoogleInTurn(
        (200, {**unfinished(letter[:10], TOKEN), "usageMetadata": USAGE}),
        (200, {**answer(letter[10:]), "usageMetadata": USAGE}),
    )

    outcome = await write_letter(google)

    assert outcome.result == CoverLetterResult.model_validate(LETTER)
    assert outcome.usage == Usage(
        input_tokens=1000, cache_read_tokens=6000, cache_write_tokens=None, output_tokens=1800
    )
    assert "continuationToken" not in str(google.requests[0])
    assert TOKEN in str(google.requests[1])


async def test_a_continuation_that_fails_keeps_the_tokens_already_used() -> None:
    google = GoogleInTurn(
        (200, {**unfinished('{"letter": "Dear', TOKEN), "usageMetadata": USAGE}),
        (503, error(503, "UNAVAILABLE", "Overloaded")),
    )

    outcome = await write_letter(google)

    assert isinstance(outcome.result, Failure)
    assert outcome.result.kind == "error"
    assert outcome.model == "gemini-2.5-pro-002"  # as the answered request named it
    assert outcome.usage == Usage(
        input_tokens=500, cache_read_tokens=3000, cache_write_tokens=None, output_tokens=900
    )


async def test_an_empty_continuation_token_ends_the_answer() -> None:
    letter = json.dumps(LETTER)
    google = GoogleInTurn((200, unfinished(letter, "")))

    outcome = await write_letter(google)

    assert len(google.requests) == 1
    assert isinstance(outcome.result, Failure)  # stopped early, not continued
