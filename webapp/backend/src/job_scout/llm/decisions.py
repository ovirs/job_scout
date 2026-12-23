"""The thin internal interface a Decisions call goes through: Google's Gemini Decisions API,
which scores structured questions about one input with calibrated probabilities, and which
Screening calls.

A `Decisions` asks one request's questions, each keyed by the caller's own id, and returns
an `Outcome`: the answers, keyed the same way, or a typed `Failure`, with the tokens the
request used. It never raises for a failed call. `GeminiDecisions` is the real one, on the
`google-genai` SDK; `FakeDecisions` replaces it in tests. Every `Llm` is one, so that a run
calls it with its model choice and its owner's key like any other step; only Google's
adapter can make the call.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from job_scout.llm.interface import Outcome

# The version of what a Decisions call asks, reported as an outcome's prompt version: the
# questions are worded by the step that asks them, which records its own wording
DECISIONS_VERSION = "decisions-v1beta"

# About how many characters make a token, to count a request's tokens before Google does
CHARS_PER_TOKEN = 4


@dataclass(frozen=True)
class NoulQuestion:
    """A yes-or-no question: the probability that the answer is yes. The descriptions say
    what a yes and a no mean, when given."""

    instructions: str
    true_description: str | None = None
    false_description: str | None = None


@dataclass(frozen=True)
class ChoiceQuestion:
    """A question picking one of several options, each named by an id and described."""

    instructions: str
    options: Mapping[str, str]  # by id, its description


type Question = NoulQuestion | ChoiceQuestion


@dataclass(frozen=True)
class DecisionRequest:
    """One request: its input, as text, and its questions by the caller's own ids.

    A request may be followed by another of the same work, asked because this one was
    answered: `follow_up_size` is what that one sends at most, and it is marked `follow_up`.
    An adapter that paces its calls keeps room for the follow-up when it lets this one
    through, so that the follow-up is rarely put off."""

    input: str
    questions: Mapping[str, Question]
    follow_up: bool = False
    follow_up_size: int = 0

    def size(self) -> int:
        """What the request sends, in characters: its input and every question's text."""
        return len(self.input) + sum(_size(question) for question in self.questions.values())


@dataclass(frozen=True)
class NoulAnswer:
    """The probability, from 0 to 1, that a yes-or-no question's answer is yes. Any value in
    that range can come back: 0 and 1 included."""

    noul: float


@dataclass(frozen=True)
class ChoiceAnswer:
    """The option a choice question picked, and each option's probability."""

    choice: str
    probabilities: Mapping[str, float]


type Answer = NoulAnswer | ChoiceAnswer

# A request's answers, by its questions' ids
type Answers = Mapping[str, Answer]


class Decisions(Protocol):
    async def decide(self, request: DecisionRequest) -> Outcome[Answers]:
        """Ask the request's questions about its input, with the model choice's model."""
        ...


def about_tokens(size: int) -> int:
    """About how many tokens a request of this size, in characters, has."""
    return math.ceil(size / CHARS_PER_TOKEN)


def _size(question: Question) -> int:
    if isinstance(question, ChoiceQuestion):
        return len(question.instructions) + sum(map(len, question.options.values()))
    return sum(
        len(text or "")
        for text in (question.instructions, question.true_description, question.false_description)
    )
