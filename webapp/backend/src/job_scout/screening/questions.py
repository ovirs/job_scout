"""What Screening asks Google's Gemini Decisions API, in the app's fixed wordings, and what
its answers come to.

The wordings are the app's, not the user's: the user writes only the Screening Rules they
name. They were chosen on labelled real postings with gemini-decision-2 (#98, #108), and the
thresholds shipped for each model with them (see `settings.screening`), so they change only
with a new check.

Screening makes one or two requests. The first asks about the posting's title and location:
whether the title is the same role as a Target Title, whether the location is acceptable,
and which Target Title it matches best, which never gates but picks the Focuses that apply.
The second runs only when title and location pass, the posting has a description, and that
Target Title has Focuses: one question per Focus, over the description; one Focus fitting is
enough. A title passing with no Target Title matched (`other`) screens in with no Focus
check, so that a match is never lost to the attribution.

What the scores come to is one rule, `judge`, by whichever thresholds: a posting whose title
and location pass, and whose Target Title has Focuses, never screens in without their scores.
Loosened thresholds can leave one in that place, its Focuses never asked while its title or
location failed; so can a posting with no description to ask them about.
"""

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel

from job_scout.llm.decisions import (
    Answers,
    ChoiceAnswer,
    ChoiceQuestion,
    DecisionRequest,
    NoulAnswer,
    NoulQuestion,
)
from job_scout.settings.screening import PostingThresholds, ScreeningQuestion

# The version of these wordings, recorded on every Screening run
WORDING_VERSION = "screening-v3"

TITLE = "title"
LOCATION = "location"
TARGET_TITLE = "target_title"
OTHER = "other"

# What a posting's scores come to: it screens in or out; or its title and location pass, but
# its Target Title has Focuses that were never asked, for want of the check or of a description
type Verdict = Literal["in", "out", "needs_focus_check", "needs_description"]

# The title question's general wording (v3), which holds for any user's Target Titles
TITLE_TRUE = (
    "The job is the same kind of work as one of the target titles. If a target title names"
    " a level (such as Junior, Senior, Staff, Principal or Lead), the job must be at that"
    " level; if it names no level, any level matches. Words that only add a team, product"
    " area, technology or specialty do not change the role."
)
TITLE_FALSE = (
    "The job is a different kind of work, even if its title shares words with a target"
    " title, or it is at a different level than the target title names."
)
LOCATION_TRUE = (
    "At least one listed place is acceptable to the candidate, or the job is remote and"
    " open to the candidate's accepted regions."
)
LOCATION_FALSE = (
    "Every listed place is outside what the candidate accepts, or the job is remote only"
    " outside the candidate's accepted regions."
)
# The attribution, which never gates: the same rules as the title question's
TARGET_TITLE_INSTRUCTIONS = (
    "Which target title is the job title in `title` the same role as? If a target title"
    " names a level, the job must be at that level; if it names no level, any level"
    " matches. Words that only add a team, product area, technology or specialty do not"
    " change the role."
)
OTHER_DESCRIPTION = "None of the target titles: different work or a different level."


@dataclass(frozen=True)
class Focus:
    centres_on: str
    is_not: str | None


@dataclass(frozen=True)
class TargetTitle:
    title: str
    focuses: Sequence[Focus]


@dataclass(frozen=True)
class Rules:
    """What Screening reads of a version of the Screening Rules: its Target Titles with
    their Focuses, and its Acceptable Locations, in the user's order. Discovery's search
    switches and search words are not among it."""

    target_titles: Sequence[TargetTitle]
    acceptable_locations: Sequence[str]

    def usable(self) -> bool:
        """Whether there is something to screen against: a Target Title and a location."""
        return bool(self.target_titles) and bool(self.acceptable_locations)

    def focuses_of(self, target_title: str | None) -> Sequence[Focus]:
        """The Focuses of the Target Title matched: none when none was."""
        return next((each.focuses for each in self.target_titles if each.title == target_title), ())

    def hash(self) -> str:
        """A hash of what Screening reads, the same for versions that differ only in what
        it does not: a posting screened against one is screened against the other."""
        text = json.dumps(
            [
                [
                    [title.title, [[focus.centres_on, focus.is_not] for focus in title.focuses]]
                    for title in self.target_titles
                ],
                list(self.acceptable_locations),
            ]
        )
        return hashlib.sha256(text.encode()).hexdigest()


@dataclass(frozen=True)
class Posting:
    """What Screening reads of a posting: the ATS's title and location string, alone (its
    workplace fields mislead), and its description, when it has one."""

    title: str
    location_text: str | None
    description: str | None


def first_request(rules: Rules, posting: Posting) -> DecisionRequest:
    """Request 1: title, location and the Target Title matched, over the title and the
    location string."""
    titles = "; ".join(title.title for title in rules.target_titles)
    locations = "; ".join(rules.acceptable_locations)
    # The largest the Focus request can be, whichever Target Title matches
    follow_up_size = max(
        (
            focus_request(posting, title.focuses).size()
            for title in rules.target_titles
            if title.focuses and posting.description
        ),
        default=0,
    )
    return DecisionRequest(
        follow_up_size=follow_up_size,
        input=json.dumps({"title": posting.title, "location": posting.location_text}),
        questions={
            TITLE: NoulQuestion(
                instructions=(
                    "Is the job title in `title` the same role as one of these target titles:"
                    f" {titles}?"
                ),
                true_description=TITLE_TRUE,
                false_description=TITLE_FALSE,
            ),
            LOCATION: NoulQuestion(
                instructions=(
                    f"Is the job in `location` somewhere the candidate accepts: {locations}?"
                    " If several places are listed, answer yes when any one of them is"
                    " acceptable."
                ),
                true_description=LOCATION_TRUE,
                false_description=LOCATION_FALSE,
            ),
            TARGET_TITLE: ChoiceQuestion(
                instructions=TARGET_TITLE_INSTRUCTIONS,
                options={
                    **{
                        _option(position): title.title
                        for position, title in enumerate(rules.target_titles)
                    },
                    OTHER: OTHER_DESCRIPTION,
                },
            ),
        },
    )


def focus_request(posting: Posting, focuses: Sequence[Focus]) -> DecisionRequest:
    """Request 2: one question per Focus of the Target Title matched, over the description,
    with the title it belongs to, as the wording was measured."""
    return DecisionRequest(
        follow_up=True,
        input=json.dumps({"title": posting.title, "description": posting.description}),
        questions={
            _focus_key(position): _focus_question(focus) for position, focus in enumerate(focuses)
        },
    )


def _focus_question(focus: Focus) -> NoulQuestion:
    rather = f", rather than {focus.is_not}" if focus.is_not else ""
    return NoulQuestion(
        instructions=f"Does the job in `description` fit this focus: {focus.centres_on}{rather}?"
    )


def _option(position: int) -> str:
    """A Target Title's option id in the choice: its place, which no wording can clash with
    `other` or break the API's rules on ids."""
    return f"target_{position + 1}"


def _focus_key(position: int) -> str:
    return f"focus_{position + 1}"


class FocusScore(BaseModel):
    centres_on: str
    is_not: str | None
    score: float


class ScreeningScores(BaseModel):
    """Every Screening Score of one Screening, from 0 to 1, as Google gave them: none is
    clipped or assumed to lie in a narrower range."""

    title: float
    location: float
    # The Target Title the title matched best, or `other`, and the probability of each
    target_title: str
    # Whether that is a Target Title, which may be called `other` itself; null on scores
    # stored before this was, where `other` is none of them
    target_title_matched: bool | None = None
    target_title_probabilities: dict[str, float]
    # The Focuses of that Target Title, each with its score; null when they were not asked:
    # the title or location failed, no Target Title matched, it has none, or there was no
    # description
    focuses: list[FocusScore] | None

    def passes_title_and_location(self, thresholds: PostingThresholds) -> bool:
        return self.title >= thresholds.title and self.location >= thresholds.location

    def failed(self, thresholds: PostingThresholds) -> dict[ScreeningQuestion, float]:
        """The score of each question asked that failed, below its threshold, in the order
        asked, the Focuses by the one that scored best; none when the posting screens in, or
        its Focuses are still to be asked."""
        found: dict[ScreeningQuestion, float] = {}
        if self.title < thresholds.title:
            found["title"] = self.title
        if self.location < thresholds.location:
            found["location"] = self.location
        if self.focuses is not None:
            best = max((each.score for each in self.focuses), default=0.0)
            if best < thresholds.focus:
                found["focus"] = best
        return found

    def shortfall(self, thresholds: PostingThresholds) -> float:
        """How far the posting is from screening in: by how much, in all, the questions
        that failed scored below their thresholds; 0 when none did."""
        return sum(
            thresholds.of(question) - score for question, score in self.failed(thresholds).items()
        )

    def matched_target_title(self) -> str | None:
        """The Target Title matched, or None when none was (`other`)."""
        matched = self.target_title_matched
        if matched is None:
            matched = self.target_title != OTHER
        return self.target_title if matched else None


def judge(
    rules: Rules, scores: ScreeningScores, thresholds: PostingThresholds, *, has_description: bool
) -> Verdict:
    """What the scores, given against these rules, come to by the thresholds."""
    if scores.failed(thresholds):
        return "out"
    if scores.focuses is None and rules.focuses_of(scores.matched_target_title()):
        return "needs_focus_check" if has_description else "needs_description"
    return "in"


def first_scores(rules: Rules, answers: Answers) -> ScreeningScores:
    """Request 1's answers as scores, the Focuses not asked yet; the adapter checked each is
    there, and of its kind."""
    title, location, target = answers[TITLE], answers[LOCATION], answers[TARGET_TITLE]
    assert isinstance(title, NoulAnswer) and isinstance(location, NoulAnswer)
    assert isinstance(target, ChoiceAnswer)
    named = {_option(position): each.title for position, each in enumerate(rules.target_titles)}
    if OTHER not in named.values():  # the Target Title's probability is the one shown
        named[OTHER] = OTHER
    return ScreeningScores(
        title=title.noul,
        location=location.noul,
        target_title=named.get(target.choice, OTHER),
        target_title_matched=target.choice != OTHER,
        target_title_probabilities={
            named[option]: probability
            for option, probability in target.probabilities.items()
            if option in named
        },
        focuses=None,
    )


def with_focuses(
    first: ScreeningScores, focuses: Sequence[Focus], answers: Answers
) -> ScreeningScores:
    """Request 1's scores, with those of the Focuses request 2 asked about."""
    return first.model_copy(
        update={
            "focuses": [
                FocusScore(centres_on=focus.centres_on, is_not=focus.is_not, score=score)
                for focus, score in zip(focuses, focus_scores(focuses, answers), strict=True)
            ]
        }
    )


def focus_scores(focuses: Sequence[Focus], answers: Answers) -> list[float]:
    """Request 2's scores, in the Focuses' order."""
    scores = []
    for position in range(len(focuses)):
        answer = answers[_focus_key(position)]
        assert isinstance(answer, NoulAnswer)
        scores.append(answer.noul)
    return scores
