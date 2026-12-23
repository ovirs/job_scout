"""The Screened out list and Evaluate anyway: the open, untriaged Pipeline postings that
screened out, near misses first, and the user's override that sends one on to its
extraction and Evaluation whatever its Screening; through the webapp's HTTP API against a
real Postgres, with the fake LLM and the fake Decisions API answering."""

from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import pytest
from board_helpers import ingested, pulled
from clipping_helpers import save_manual_entry
from test_etl_api import report_adapters
from test_evaluations import write_career_profile
from test_pipeline_extraction import (
    NEWEST,
    OLD,
    calls,
    evaluated,
    evaluations,
    extracted,
    listed,
    posting,
    screen_out,
    title_of,
    triage,
)
from test_screening import BACKEND, DATA, STAFF, add_google_key, by_title, noul, rules
from test_screening_rules import title
from test_watchlist import WAVE_1, watched

from job_scout.config import Settings
from job_scout.llm.fake import NO_DEAL_BREAKERS_JUDGED, FakeLlm
from job_scout.llm.interface import Failure

RunTasks = Callable[[], Awaitable[None]]

CHEF = "Pastry Chef"


@pytest.fixture
async def api(client: httpx.AsyncClient) -> httpx.AsyncClient:
    """The API with a Career Profile written, Acme watched on Lever, a Google key, and
    Screening Rules: Data Engineer, remote in US."""
    await write_career_profile(client)
    await report_adapters(client, *WAVE_1)
    await watched(client, "https://jobs.lever.co/acme")
    await add_google_key(client)
    await rules(client)
    return client


async def screened_out(api: httpx.AsyncClient, **params: str) -> list[dict[str, Any]]:
    response = await api.get("/api/job-postings", params={"list": "screened-out", **params})
    assert response.status_code == 200, response.text
    found: list[dict[str, Any]] = response.json()
    return found


async def evaluate_anyway(api: httpx.AsyncClient, posting_id: int) -> httpx.Response:
    return await api.post(f"/api/job-postings/{posting_id}/evaluate-anyway")


async def evaluated_anyway(api: httpx.AsyncClient, ats_posting_id: str) -> dict[str, Any]:
    response = await evaluate_anyway(api, (await posting(api, ats_posting_id))["id"])
    assert response.status_code == 200, response.text
    found: dict[str, Any] = response.json()
    return found


# The Screened out list


async def test_the_screened_out_list_holds_the_open_untriaged_postings_that_screened_out(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_llm: FakeLlm
) -> None:
    fake_llm.decisions.decide_with(screen_out(CHEF, "Baker"))
    await save_manual_entry(api, run_queued_tasks)  # never screened

    await ingested(api, pulled("in"), pulled("out", title=CHEF), pulled("ignored", title="Baker"))
    await run_queued_tasks()
    await triage(api, (await posting(api, "ignored"))["id"], "ignored")

    [out] = await screened_out(api)
    assert out["title"] == CHEF
    assert out["screened_in"] is False
    assert out["evaluate_anyway"] is False
    assert out["screening_scores"]["title"] == 0.1
    assert out["screening_failed"] == [{"question": "title", "score": 0.1, "threshold": 0.5}]
    # Waiting for no Evaluation, it is not on the list of those not evaluated
    assert CHEF not in await listed(api, "not-evaluated")
    assert DATA in await listed(api, "inbox")
    assert (await posting(api, "in"))["screening_failed"] == []


async def test_the_screened_out_list_filters_by_failing_question_near_misses_first(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_llm: FakeLlm
) -> None:
    await rules(api, [title(DATA, focuses=[BACKEND])])
    fake_llm.decisions.decide_with(
        by_title(
            {
                "Far title": {"title": noul(0.3)},  # 0.2 below the title's 0.5
                "Near title": {"title": noul(0.45)},  # 0.05 below
                "Nearest location": {"location": noul(0.38)},  # 0.02 below the location's 0.4
                "Both far": {"title": noul(0.1), "location": noul(0.1)},  # 0.4 + 0.3 below
                "Near focus": {"focus_1": noul(0.12)},  # 0.08 below the Focus's 0.2
                "Screens in": {},
            }
        )
    )
    titles = ["Far title", "Near title", "Nearest location", "Both far", "Near focus", "Screens in"]

    await ingested(api, *(pulled(f"p{n}", title=name) for n, name in enumerate(titles)))
    await run_queued_tasks()

    async def titles_of(**params: str) -> list[str]:
        return [entry["title"] for entry in await screened_out(api, **params)]

    assert await titles_of() == [
        "Nearest location",
        "Near title",
        "Near focus",
        "Far title",
        "Both far",
    ]
    assert await titles_of(failing="title") == ["Near title", "Far title", "Both far"]
    assert await titles_of(failing="location") == ["Nearest location", "Both far"]
    assert await titles_of(failing="focus") == ["Near focus"]
    [focus] = await screened_out(api, failing="focus")
    assert focus["screening_failed"] == [{"question": "focus", "score": 0.12, "threshold": 0.2}]
    [both] = [entry for entry in await screened_out(api) if entry["title"] == "Both far"]
    assert [failed["question"] for failed in both["screening_failed"]] == ["title", "location"]
    # Sorted by age instead, when asked
    assert set(await titles_of(sort="age")) == set(titles) - {"Screens in"}


async def test_an_unknown_failing_question_is_refused(api: httpx.AsyncClient) -> None:
    response = await api.get(
        "/api/job-postings", params={"list": "screened-out", "failing": "salary"}
    )
    assert response.status_code == 422


# Evaluate anyway


async def test_evaluate_anyway_extracts_and_evaluates_a_screened_out_posting_into_triage(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_llm: FakeLlm, settings: Settings
) -> None:
    fake_llm.decisions.decide_with(screen_out(CHEF))
    await ingested(api, pulled("out", title=CHEF))
    await run_queued_tasks()
    assert (extracted(fake_llm), evaluated(fake_llm)) == ([], [])

    found = await evaluated_anyway(api, "out")

    assert found["evaluate_anyway"] is True
    assert found["screened_in"] is False  # its Screening stays as it was
    assert found["evaluation_status"] == "queued"
    # Off the Screened out list, on the screened-in path
    assert await screened_out(api) == []
    assert await listed(api, "not-evaluated") == [CHEF]
    await run_queued_tasks()
    assert extracted(fake_llm) == evaluated(fake_llm) == [CHEF]
    done = await posting(api, "out")
    assert done["evaluation_status"] == "done"
    assert done["extracted_fields"] is not None
    assert await listed(api, "inbox") == [CHEF]
    # Recorded as work the user started
    for step in ("extraction", "evaluation"):
        [call] = calls(settings, step)
        assert (call["automatic"], call["job_posting_id"]) == (False, done["id"])


async def test_evaluate_anyway_goes_ahead_of_automatic_work(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_llm: FakeLlm
) -> None:
    """While the newest posting that screened in is extracted, the user asks to evaluate an
    old screened-out posting anyway: its extraction and Evaluation run before any other
    automatic work."""
    order: list[str] = []
    asked = False

    async def while_extracting(posting_text: str) -> None:
        nonlocal asked
        order.append(f"extraction of {title_of(posting_text)}")
        if not asked:
            asked = True
            await evaluated_anyway(api, "chef")

    async def while_evaluating(prompt: Any) -> None:
        order.append(f"evaluation of {title_of(prompt.posting)}")

    fake_llm.decisions.decide_with(screen_out(CHEF))
    await ingested(api, pulled("chef", title=CHEF, ats_published_at=OLD))
    await run_queued_tasks()
    fake_llm.pipeline_extraction.while_answering(while_extracting)
    fake_llm.evaluation.while_answering(while_evaluating)

    await ingested(
        api,
        pulled("chef", title=CHEF, ats_published_at=OLD),
        pulled("old", title="Data Engineer I", ats_published_at=OLD),
        pulled("new", title="Data Engineer II", ats_published_at=NEWEST),
    )
    await run_queued_tasks()

    assert order == [
        "extraction of Data Engineer II",
        f"extraction of {CHEF}",
        f"evaluation of {CHEF}",
        "evaluation of Data Engineer II",
        "extraction of Data Engineer I",
        "evaluation of Data Engineer I",
    ]


async def test_asking_again_queues_nothing_more(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_llm: FakeLlm
) -> None:
    fake_llm.decisions.decide_with(screen_out(CHEF))
    await ingested(api, pulled("out", title=CHEF))
    await run_queued_tasks()

    await evaluated_anyway(api, "out")
    await evaluated_anyway(api, "out")  # while under way
    await run_queued_tasks()
    found = await evaluated_anyway(api, "out")  # once they have run
    await run_queued_tasks()

    assert found["evaluation_status"] == "done"
    assert extracted(fake_llm) == evaluated(fake_llm) == [CHEF]
    assert len(await evaluations(api, found["id"])) == 1


async def test_evaluate_anyway_survives_later_screenings_and_edits(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_llm: FakeLlm, settings: Settings
) -> None:
    fake_llm.decisions.decide_with(screen_out(CHEF))
    await ingested(api, pulled("out", title=CHEF))
    await run_queued_tasks()
    await evaluated_anyway(api, "out")
    await run_queued_tasks()

    await rules(api, [title(DATA), title(STAFF)])  # screened again, out again
    await run_queued_tasks()
    found = await posting(api, "out")
    assert len(fake_llm.decisions.calls) == 2
    assert (found["screened_in"], found["evaluate_anyway"]) == (False, True)
    assert await screened_out(api) == []
    assert await listed(api, "inbox") == [CHEF]

    # A substantive edit is screened, out again, and still extracted and evaluated, as
    # automatic work, like a posting that screened in
    await ingested(api, pulled("out", title=CHEF, description="Bake bread."))
    await run_queued_tasks()

    assert len(fake_llm.decisions.calls) == 3
    assert extracted(fake_llm) == evaluated(fake_llm) == [CHEF, CHEF]
    assert "Bake bread." in fake_llm.pipeline_extraction.calls[-1]
    latest, earlier = await evaluations(api, found["id"])
    assert (latest["status"], latest["outdated"], earlier["outdated"]) == ("done", False, True)
    assert [call["automatic"] for call in calls(settings, "evaluation")] == [False, True]
    assert await listed(api, "inbox") == [CHEF]


async def test_evaluating_every_unacted_posting_again_includes_one_evaluated_anyway(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_llm: FakeLlm
) -> None:
    fake_llm.decisions.decide_with(screen_out(CHEF, "Baker"))
    await ingested(api, pulled("out", title=CHEF), pulled("left out", title="Baker"))
    await run_queued_tasks()
    await evaluated_anyway(api, "out")
    await run_queued_tasks()

    response = await api.post("/api/evaluations/rerun-unacted")
    assert response.status_code == 201
    await run_queued_tasks()

    assert evaluated(fake_llm) == [CHEF, CHEF]


async def test_evaluate_anyway_is_refused_for_a_manual_entry_and_an_unknown_posting(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks
) -> None:
    manual = await save_manual_entry(api, run_queued_tasks)

    refused = await evaluate_anyway(api, manual["id"])
    assert refused.status_code == 409
    assert "never screened" in refused.json()["detail"]
    assert (await evaluate_anyway(api, 999_999)).status_code == 404


async def test_an_evaluated_posting_that_screens_out_moves_to_the_screened_out_list_alone(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_llm: FakeLlm
) -> None:
    await ingested(api, pulled("p1", title=CHEF))
    await run_queued_tasks()
    assert await listed(api, "inbox") == [CHEF]

    # Tightened Screening Rules screen its unchanged text out
    fake_llm.decisions.decide_with(screen_out(CHEF))
    await rules(api, [title(STAFF)])
    await run_queued_tasks()

    [out] = await screened_out(api)
    assert out["title"] == CHEF
    assert out["evaluation"] is not None  # its Evaluation is kept, and shown
    for name in ("inbox", "skip", "not-evaluated"):
        assert CHEF not in await listed(api, name)

    # Its Evaluation was done on its current text: back to the inbox with it, nothing run
    found = await evaluated_anyway(api, "p1")
    await run_queued_tasks()
    assert found["evaluate_anyway"] is True
    assert await screened_out(api) == []
    assert await listed(api, "inbox") == [CHEF]
    assert extracted(fake_llm) == evaluated(fake_llm) == [CHEF]


async def test_evaluate_anyway_tries_again_what_failed_on_the_current_text(
    client: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_llm: FakeLlm, settings: Settings
) -> None:
    await report_adapters(client, *WAVE_1)
    await watched(client, "https://jobs.lever.co/acme")
    await add_google_key(client)
    await rules(client)  # but no Career Profile to judge postings against
    await ingested(client, pulled("p1", title=CHEF))
    await run_queued_tasks()
    [failed] = await evaluations(client, (await posting(client, "p1"))["id"])
    assert (failed["status"], failed["failure"]["kind"]) == ("failed", "missing_input")

    await write_career_profile(client)
    fake_llm.decisions.decide_with(screen_out(CHEF))
    await rules(client, [title(STAFF)])  # its unchanged text now screens out
    await run_queued_tasks()
    assert [entry["title"] for entry in await screened_out(client)] == [CHEF]

    found = await evaluated_anyway(client, "p1")
    await run_queued_tasks()

    assert found["evaluation_status"] == "queued"
    latest, earlier = await evaluations(client, found["id"])
    assert (latest["status"], earlier["status"]) == ("done", "failed")
    assert extracted(fake_llm) == [CHEF]  # its extraction was done: not run again
    assert [call["automatic"] for call in calls(settings, "evaluation")] == [False]
    assert await listed(client, "inbox") == [CHEF]


async def test_an_automatic_run_of_an_earlier_text_never_holds_back_evaluate_anyway(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_llm: FakeLlm, settings: Settings
) -> None:
    """While its first text is extracted, as automatic work, the posting is edited and the
    user asks to evaluate it anyway: the edited text is extracted and evaluated at once, as
    the user's work."""
    asked: list[int] = []  # asserted here, since the worker would retry a failed hook

    async def while_extracting(posting_text: str) -> None:
        if not asked:
            await ingested(api, pulled("p1", title=CHEF, description="Bake bread."))
            response = await evaluate_anyway(api, (await posting(api, "p1"))["id"])
            asked.append(response.status_code)

    fake_llm.pipeline_extraction.while_answering(while_extracting)
    fake_llm.decisions.decide_with(screen_out(CHEF))
    await ingested(api, pulled("p1"))
    await run_queued_tasks()

    assert asked == [200]
    assert "Bake bread." in fake_llm.pipeline_extraction.calls[-1]
    assert [call["automatic"] for call in calls(settings, "extraction")] == [True, False]
    assert [call["automatic"] for call in calls(settings, "evaluation")] == [False]
    assert evaluated(fake_llm) == [CHEF]
    found = await posting(api, "p1")
    assert (found["screened_in"], found["evaluate_anyway"]) == (False, True)
    assert found["evaluation"]["outdated"] is False


@pytest.mark.parametrize("retried", [False, True], ids=["answered", "retried"])
@pytest.mark.parametrize(
    "rerun",
    ["/api/job-postings/{id}/evaluations", "/api/evaluations/rerun-unacted"],
    ids=["of the posting", "of every unacted posting"],
)
async def test_an_evaluation_the_user_started_of_an_earlier_text_never_holds_it_back(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    fake_llm: FakeLlm,
    settings: Settings,
    rerun: str,
    retried: bool,
) -> None:
    """While the user's re-run of the posting's Evaluation reads its first text, the posting
    is edited and the user asks to evaluate it anyway: the edited text is evaluated at once,
    as the user's work, and only once, even when the re-run's call fails and is retried."""
    asked: list[int] = []  # asserted here, since the worker would retry a failed hook

    async def while_evaluating(_: Any) -> None:
        if len(fake_llm.evaluation.calls) == 2 and not asked:
            await ingested(api, pulled("p1", title=CHEF, description="Bake bread."))
            response = await evaluate_anyway(api, (await posting(api, "p1"))["id"])
            asked.append(response.status_code)

    fake_llm.decisions.decide_with(screen_out(CHEF))
    await ingested(api, pulled("p1"))
    await run_queued_tasks()
    posting_id = (await posting(api, "p1"))["id"]
    fake_llm.evaluation.while_answering(while_evaluating)
    if retried:
        fake_llm.evaluation.respond_with(
            Failure("error", "temporary error"), NO_DEAL_BREAKERS_JUDGED
        )

    assert (await api.post(rerun.format(id=posting_id))).status_code == 201
    await run_queued_tasks()

    assert asked == [200]
    # A call that failed for no reason of its own got no answer to record
    answered = [True, False] if retried else [True, False, False]
    assert [call["automatic"] for call in calls(settings, "evaluation")] == answered
    assert evaluated(fake_llm) == [DATA, DATA, CHEF]
    runs = await evaluations(api, posting_id)
    assert [run["status"] for run in runs] == ["done", "skipped" if retried else "done", "done"]
    found = await posting(api, "p1")
    assert found["evaluation"]["outdated"] is False
    assert await listed(api, "inbox") == [CHEF]
