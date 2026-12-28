"""The lists of Job Postings are narrowed in the database first (`may_be_in_list`), which must
change nothing but how much is loaded: checked through the webapp's HTTP API against a real
Postgres, over postings in every state the lists tell apart."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from itertools import product
from typing import Any, get_args

import httpx
import pytest
from sqlalchemy import event, select

from job_scout.evaluations.models import Evaluation
from job_scout.job_postings.models import JobPosting
from job_scout.owners import LOCAL_USER_ID
from job_scout.posting_view import domain as posting_view
from job_scout.posting_view.domain import ListName, Sort
from job_scout.runtime import Runtime
from job_scout.settings.screening import ScreeningQuestion
from job_scout.triage.models import Triage, TriageValue

LISTS: tuple[ListName, ...] = get_args(ListName)
SORTS: tuple[Sort | None, ...] = (None, *get_args(Sort))
FAILING: tuple[ScreeningQuestion | None, ...] = (None, "title", "location", "focus")
SEEN = datetime(2026, 12, 1, tzinfo=UTC)


def scored(title: float, location: float, focus: float | None = None) -> dict[str, Any]:
    """Screening Scores, against thresholds of 0.5 (title), 0.4 (location) and 0.2 (focus)."""
    focuses = [{"centres_on": "Pipelines", "is_not": None, "score": focus}]
    return {
        "title": title,
        "location": location,
        "target_title": "Data Engineer",
        "target_title_matched": True,
        "target_title_probabilities": {"Data Engineer": 1.0},
        "focuses": None if focus is None else focuses,
    }


PIPELINE = {"source": "lever", "ats": "lever", "ats_board": "acme"}
MANUAL_ENTRY: dict[str, Any] = {"source": "manual"}
UNSCREENED: dict[str, Any] = {**PIPELINE}
SCREENED_IN = {**PIPELINE, "screened_in": True, "screening_scores": scored(0.9, 0.9)}
FAILED_TITLE = {**PIPELINE, "screened_in": False, "screening_scores": scored(0.45, 0.9)}
FAILED_BOTH = {**PIPELINE, "screened_in": False, "screening_scores": scored(0.1, 0.1)}
FAILED_FOCUS = {**PIPELINE, "screened_in": False, "screening_scores": scored(0.9, 0.9, 0.1)}
# Fails every question, so that each list has postings that fail each
EVALUATE_ANYWAY = {
    **PIPELINE,
    "screened_in": False,
    "screening_scores": scored(0.1, 0.1, 0.1),
    "evaluate_anyway": True,
}
ORIGINS = [
    MANUAL_ENTRY,
    UNSCREENED,
    SCREENED_IN,
    FAILED_TITLE,
    FAILED_BOTH,
    FAILED_FOCUS,
    EVALUATE_ANYWAY,
]


def done(score: int, recommendation: str, *, llm: str | None = None) -> dict[str, Any]:
    """A done Evaluation; the LLM's own recommendation is `llm`, if the hard gate changed it."""
    llm_recommendation = llm or recommendation
    return {
        "status": "done",
        "result": {
            "deal_breaker_verdicts": [],
            "red_flags": [],
            "green_flags": [],
            "score": score,
            "recommendation": llm_recommendation,
            "summary": "A data engineering role.",
        },
        "recommendation": recommendation,
        "llm_recommendation": llm_recommendation,
        "disqualified_but_recommended": llm_recommendation != recommendation,
    }


QUEUED = {"status": "queued"}
FAILED = {"status": "failed", "failure_kind": "error", "failure_reason": "Overloaded"}
APPLY, SKIP = done(8, "apply"), done(2, "skip")
# The Evaluations of a posting, the first run first
HISTORIES: list[list[dict[str, Any]]] = [
    [],
    [QUEUED],
    [FAILED],
    [APPLY],
    [done(5, "maybe")],
    [SKIP],
    [done(7, "skip", llm="apply")],  # disqualified but recommended
    [APPLY, SKIP],
    [SKIP, FAILED],
    [APPLY, QUEUED],
]


class Postings:
    """Stores postings directly, in any state."""

    def __init__(self, runtime: Runtime) -> None:
        self._runtime = runtime
        self._stored: list[JobPosting] = []

    async def store(
        self,
        title: str,
        origin: dict[str, Any] = MANUAL_ENTRY,
        *,
        triage: TriageValue | None = None,
        closed: bool = False,
        history: list[dict[str, Any]] | None = None,
        times: int = 1,
    ) -> None:
        async with self._runtime.sessions() as session:
            for _ in range(times):
                n = len(self._stored)
                posting = JobPosting(
                    owner_id=LOCAL_USER_ID,
                    source_posting_id=f"p{n}",
                    ats_posting_id=f"p{n}" if "ats" in origin else None,
                    company="Acme",
                    title=title,
                    description="Build pipelines.",
                    content_hash="hash",
                    # Out of step with the ids, and some at the same moment
                    created_at=SEEN + timedelta(hours=n * 5 % 7),
                    closed_at=SEEN + timedelta(days=1) if closed else None,
                    **origin,
                )
                self._stored.append(posting)
                session.add(posting)
                await session.flush()
                if triage is not None:
                    session.add(
                        Triage(
                            owner_id=LOCAL_USER_ID,
                            job_posting_id=posting.id,
                            value=triage,
                            origin="user",
                        )
                    )
                for run in history or []:
                    session.add(
                        Evaluation(
                            owner_id=LOCAL_USER_ID,
                            job_posting_id=posting.id,
                            content_hash="hash",
                            content_version=0,
                            **run,
                        )
                    )
                    await session.flush()  # in turn, as the latest has the highest id
            await session.commit()


@pytest.fixture
def postings(runtime: Runtime) -> Postings:
    return Postings(runtime)


async def listed(client: httpx.AsyncClient, **params: str | None) -> list[dict[str, Any]]:
    given = {name: value for name, value in params.items() if value is not None}
    response = await client.get("/api/job-postings", params=given)
    assert response.status_code == 200, response.text
    found: list[dict[str, Any]] = response.json()
    return found


@pytest.mark.parametrize("name", LISTS)
async def test_a_list_is_what_it_would_be_with_every_posting_loaded(
    client: httpx.AsyncClient, runtime: Runtime, postings: Postings, name: ListName
) -> None:
    triages: tuple[TriageValue | None, ...] = (None, *get_args(TriageValue))
    for n, (triage, closed, origin, history) in enumerate(
        product(triages, (False, True), ORIGINS, HISTORIES)
    ):
        await postings.store(f"Posting {n}", origin, triage=triage, closed=closed, history=history)

    async with runtime.sessions() as session:
        every = [*await session.scalars(select(JobPosting))]
        entries = await posting_view.entries(session, owner_id=LOCAL_USER_ID, postings=every)
    assert len(entries) == 4 * 2 * len(ORIGINS) * len(HISTORIES)

    for sort, failing in product(SORTS, FAILING):
        expected = [
            posting_view.read_of(entry).model_dump(mode="json")
            for entry in posting_view.listing(entries, name, sort, failing)
        ]
        assert expected, "the postings cover the list, whatever they are filtered by"
        assert await listed(client, list=name, sort=sort, failing=failing) == expected


@pytest.fixture
def loaded() -> Iterator[list[str]]:
    """The titles of the postings loaded from the database, as they are."""
    titles: list[str] = []

    def record(posting: JobPosting, _context: object) -> None:
        titles.append(posting.title)

    event.listen(JobPosting, "load", record)
    yield titles
    event.remove(JobPosting, "load", record)


@pytest.mark.parametrize(
    ("name", "candidates"),
    [
        ("shortlist", {"interested", "interested, closed"}),
        ("later", {"maybe"}),
        ("ignored", {"ignored"}),
        ("inbox", {"apply", "skip"}),
        ("skip", {"apply", "skip"}),
        ("screened-out", {"screened out"}),
        ("not-evaluated", {"unscreened", "screened out", "evaluate anyway", "apply", "skip"}),
    ],
)
async def test_only_the_postings_that_can_be_on_a_list_are_loaded_for_it(
    client: httpx.AsyncClient,
    postings: Postings,
    loaded: list[str],
    name: ListName,
    candidates: set[str],
) -> None:
    await postings.store("unscreened", UNSCREENED, times=200)
    await postings.store("screened out", FAILED_TITLE)
    await postings.store("evaluate anyway", EVALUATE_ANYWAY)
    await postings.store("apply", history=[APPLY])
    await postings.store("skip", history=[SKIP])
    await postings.store("closed", history=[APPLY], closed=True)
    for value in get_args(TriageValue):
        await postings.store(value, triage=value, history=[APPLY])
        await postings.store(f"{value}, closed", triage=value, closed=True)
    loaded.clear()

    await listed(client, list=name)

    assert set(loaded) == candidates


async def test_without_a_list_every_posting_is_returned_newest_first(
    client: httpx.AsyncClient, postings: Postings
) -> None:
    await postings.store("open", times=8)
    await postings.store("closed", FAILED_TITLE, closed=True)
    await postings.store("ignored", triage="ignored", history=[APPLY])

    found = await listed(client)

    assert len(found) == 10
    assert {row["title"] for row in found} == {"open", "closed", "ignored"}
    newest_first = sorted(found, key=lambda row: (row["created_at"], row["id"]), reverse=True)
    assert found == newest_first
