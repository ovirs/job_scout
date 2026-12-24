"""What the board check asks Google's Gemini Decisions API, in the app's fixed wordings: two
yes-or-no questions in one request, over a summary of the board as JSON.

The summary's shape and the wordings are those measured on labelled real boards (#102), as the
thresholds shipped for each model were (see `settings.screening`), so they change only with a
new check.
"""

import json
import random
import re
from collections import Counter
from collections.abc import Sequence
from typing import Any

from job_scout.job_postings.domain import PulledPosting
from job_scout.llm.decisions import Answers, DecisionRequest, NoulAnswer, NoulQuestion

# The version of these wordings and of the summary, recorded on every check
WORDING_VERSION = "board-check-v1"

AGGREGATOR = "aggregator"
IT_SERVICES = "it_services"

QUESTIONS = {
    AGGREGATOR: NoulQuestion(
        instructions=(
            "The input summarizes one careers board read from an applicant tracking system."
            " Is this board run by an intermediary that lists jobs at other companies, such as"
            " a job aggregator, a job reposting site, a staffing agency or a recruiting agency,"
            " rather than by a company hiring its own employees?"
        ),
        true_description=(
            "The jobs belong to other companies: descriptions speak of a client or of posting"
            " on behalf of another company, the same job is copied across many cities, or"
            " titles span unrelated employers."
        ),
        false_description=(
            "The company hires for itself: descriptions describe its own product, team and"
            " mission, even if it is a consultancy or contractor whose employees work on client"
            " projects."
        ),
    ),
    IT_SERVICES: NoulQuestion(
        instructions=(
            "The input summarizes one careers board read from an applicant tracking system."
            " Is this board run by an IT services, IT consulting, software development"
            " outsourcing or staff augmentation firm, whose employees build software or run"
            " technology for client organizations?"
        ),
        true_description=(
            "The firm sells engineering or consulting work: descriptions mention clients,"
            " client projects, engagements, delivery, nearshore or offshore teams, or placing"
            " engineers with customers."
        ),
        false_description=(
            "The company builds and sells its own product or runs its own service, and its"
            " engineers work on that product."
        ),
    ),
}

TOP_TITLES = 12
SAMPLE_LOCATIONS = 10
SAMPLED_DESCRIPTIONS = 5
OPENING_LENGTH = 400

# A place at the end of a title, which copies of one job differ by
_TITLES_PLACE = re.compile(
    r"\s*[-–|,(]\s*(remote|hybrid|on[- ]?site|us|usa|united states|[a-z .]+,\s*[a-z]{2})\)?\s*$"
)


def summary(ats: str, ats_board: str, board_name: str, postings: Sequence[PulledPosting]) -> str:
    """The board, which has postings, as the questions read it. The descriptions sampled are
    picked at random, the same ones each time the board is the same. They are left out on a
    board that gives none."""
    copies = Counter(_without_place(posting.title) for posting in postings)
    departments = {_department(ats, posting.raw_payload) for posting in postings} - {""}
    locations = {posting.location_text for posting in postings if posting.location_text}
    titles = Counter(posting.title for posting in postings)
    read: dict[str, Any] = {
        "board_name": board_name,
        "posting_count": len(postings),
        "distinct_title_share": round(len(copies) / len(postings), 3),
        "most_copied_title_count": max(copies.values()),
        "department_count": len(departments),
        "top_titles": [f"{title} (x{count})" for title, count in titles.most_common(TOP_TITLES)],
        "sample_locations": sorted(locations)[:SAMPLE_LOCATIONS],
    }
    descriptions = [posting.description for posting in postings if posting.description]
    if descriptions:
        picked = random.Random(f"{ats}/{ats_board}").sample(
            descriptions, min(SAMPLED_DESCRIPTIONS, len(descriptions))
        )
        read["description_openings"] = [each[:OPENING_LENGTH] for each in picked]
    return json.dumps(read, ensure_ascii=False)


def _without_place(title: str) -> str:
    """The title as its copies share it: without the place it ends in, what is in brackets, or
    punctuation."""
    text = _TITLES_PLACE.sub("", title.lower())
    text = re.sub(r"\(.*?\)|\[.*?\]", " ", text)
    return re.sub(r"[^a-z0-9+#]+", " ", text).strip()


def _department(ats: str, raw: dict[str, Any]) -> str:
    """The posting's department as its ATS sent it; empty when it gives none."""
    names: list[Any] = []
    if ats == "greenhouse":
        given = raw.get("departments")
        if isinstance(given, list):
            names = [each.get("name") for each in given if isinstance(each, dict)]
    elif ats == "ashby":
        names = [raw.get("department"), raw.get("team")]
    elif ats == "lever":
        categories = raw.get("categories")
        if isinstance(categories, dict):
            names = [categories.get("department"), categories.get("team")]
    return " / ".join(name for name in names if isinstance(name, str) and name)


def request(board_summary: str) -> DecisionRequest:
    return DecisionRequest(input=board_summary, questions=QUESTIONS)


def score(answers: Answers, question: str) -> float:
    """The question's score; the adapter checked it is there, and of its kind."""
    answer = answers[question]
    assert isinstance(answer, NoulAnswer)
    return answer.noul
