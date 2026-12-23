"""Pipeline Extraction and Evaluation: a Pipeline posting that screens in is extracted, then
evaluated, as automatic work, and reaches the Triage inbox; through the webapp's HTTP API
against a real Postgres, with the fake LLM and the fake Decisions API answering."""

import re
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any

import httpx
import psycopg
import pytest
from board_helpers import board_postings, ingested, pulled
from clipping_helpers import PASTED_TEXT, save_manual_entry
from conftest import DEFAULT_CHOICE
from psycopg.rows import dict_row
from test_etl_api import report_adapters
from test_evaluations import write_career_profile
from test_screening import DATA, add_google_key, by_title, noul, rules
from test_watchlist import WAVE_1, watched

from job_scout import migrations
from job_scout.config import Settings
from job_scout.job_postings.extraction import ExtractedFields, SalaryRange
from job_scout.llm.decisions import DecisionRequest
from job_scout.llm.fake import NO_DEAL_BREAKERS_JUDGED, NO_FACTS, FakeLlm
from job_scout.llm.interface import Failure
from job_scout.llm_runs import domain as llm_runs
from job_scout.pipeline_extraction import domain as pipeline_extraction
from job_scout.prompts import MANUAL_ENTRY_EXTRACTION, PIPELINE_EXTRACTION

RunTasks = Callable[[], Awaitable[None]]

OLD = "2026-10-01T09:30:00Z"
NEWER = "2026-11-01T09:30:00Z"
NEWEST = "2026-12-01T09:30:00Z"

FACTS = NO_FACTS.model_copy(
    update={
        "salary_ranges": [
            SalaryRange(
                minimum=150000, maximum=180000, currency="USD", period="year", applies_to=None
            )
        ],
        "seniority": ["senior"],
        "workplace_type": "remote",
    }
)

NO_CREDIT = Failure("account", "Your credit balance is too low to access the Anthropic API.")


@pytest.fixture
async def api(client: httpx.AsyncClient) -> httpx.AsyncClient:
    """The API with a Career Profile written, Acme and Globex watched on Lever, a Google key,
    and Screening Rules: Data Engineer, remote in US. Every LLM step defaults to
    `DEFAULT_CHOICE`."""
    await write_career_profile(client)
    await report_adapters(client, *WAVE_1)
    await watched(client, "https://jobs.lever.co/acme")
    await watched(client, "https://jobs.lever.co/globex")
    await add_google_key(client)
    await rules(client)
    return client


def title_of(posting_text: str) -> str:
    """The title in a Posting Text block, as the LLM reads it."""
    found = re.search(r"^Title: (.*)$", posting_text, re.M)
    assert found is not None
    return found[1]


def extracted(fake_llm: FakeLlm) -> list[str]:
    """The titles of the Pipeline postings extracted, in the order the LLM was called."""
    return [title_of(posting) for posting in fake_llm.pipeline_extraction.calls]


def evaluated(fake_llm: FakeLlm) -> list[str]:
    """The titles of the postings evaluated, in the order the LLM was called."""
    return [title_of(prompt.posting) for prompt in fake_llm.evaluation.calls]


async def posting(api: httpx.AsyncClient, ats_posting_id: str) -> dict[str, Any]:
    return (await board_postings(api))[ats_posting_id]


async def evaluations(api: httpx.AsyncClient, posting_id: int) -> list[dict[str, Any]]:
    """Every Evaluation of the posting, the latest first."""
    response = await api.get(f"/api/job-postings/{posting_id}/evaluations")
    assert response.status_code == 200
    found: list[dict[str, Any]] = response.json()
    return found


async def listed(api: httpx.AsyncClient, name: str) -> list[str]:
    """The titles on one of the lists."""
    response = await api.get("/api/job-postings", params={"list": name})
    assert response.status_code == 200
    return [entry["title"] for entry in response.json()]


async def triage(api: httpx.AsyncClient, posting_id: int, value: str) -> None:
    response = await api.put(f"/api/job-postings/{posting_id}/triage", json={"value": value})
    assert response.status_code == 200, response.text


def calls(settings: Settings, step: str) -> list[dict[str, Any]]:
    """Every call of the step recorded, in order."""
    with psycopg.connect(settings.database_url, row_factory=dict_row) as conn:
        return conn.execute(
            "SELECT * FROM llm_calls WHERE step = %s ORDER BY id", (step,)
        ).fetchall()


def ended_calls(settings: Settings) -> list[str]:
    """The step of every call the Provider answered, in order."""
    with psycopg.connect(settings.database_url) as conn:
        rows = conn.execute(
            "SELECT step FROM llm_calls WHERE outcome = 'ok' ORDER BY id"
        ).fetchall()
    return [step for (step,) in rows]


def extraction_runs(settings: Settings, posting_id: int) -> list[tuple[str, str | None]]:
    """The status and failure of every Pipeline Extraction of the posting, in order."""
    with psycopg.connect(settings.database_url) as conn:
        return conn.execute(
            "SELECT status, failure_kind FROM pipeline_extractions"
            " WHERE job_posting_id = %s ORDER BY id",
            (posting_id,),
        ).fetchall()


async def try_again(api: httpx.AsyncClient) -> None:
    [wait] = (await api.get("/api/waits")).json()
    assert (await api.post(f"/api/waits/{wait['id']}/try-again")).status_code == 200


def screen_out(*titles: str) -> Callable[[DecisionRequest], Any]:
    """Screen out the postings of these titles, screening in the rest."""
    return by_title({title: {"title": noul(0.1)} for title in titles})


# From Screening to the inbox


async def test_a_posting_that_screens_in_is_extracted_then_evaluated_and_reaches_the_inbox(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_llm: FakeLlm
) -> None:
    order: list[str] = []

    async def extracting(_: str) -> None:
        order.append("extraction")

    async def evaluating(_: Any) -> None:
        order.append("evaluation")

    fake_llm.pipeline_extraction.while_answering(extracting)
    fake_llm.evaluation.while_answering(evaluating)
    fake_llm.pipeline_extraction.respond_with(FACTS)

    await ingested(api, pulled("p1", description="Build pipelines. $150k-$180k, remote."))
    await run_queued_tasks()

    assert order == ["extraction", "evaluation"]
    # It reads the Posting Text, Envelope and all, with the extraction step's default
    [read] = fake_llm.pipeline_extraction.calls
    assert read.startswith("<job_posting>\nTitle: Data Engineer\nCompany: Acme\n")
    assert "Build pipelines. $150k-$180k, remote." in read
    assert [choice for choice, _ in fake_llm.connections[1:]] == [DEFAULT_CHOICE] * 2
    found = await posting(api, "p1")
    assert ExtractedFields.model_validate(found["extracted_fields"]) == FACTS
    assert found["evaluation_status"] == "done"
    assert found["evaluation"]["outdated"] is False
    assert await listed(api, "inbox") == [DATA]


def test_pipeline_extraction_asks_for_the_manual_entrys_facts_without_its_envelope() -> None:
    assert PIPELINE_EXTRACTION.text in MANUAL_ENTRY_EXTRACTION.text
    assert "MANUAL ENTRY ONLY" not in PIPELINE_EXTRACTION.text
    assert MANUAL_ENTRY_EXTRACTION.text.startswith(PIPELINE_EXTRACTION.text)
    assert PIPELINE_EXTRACTION.version == f"pipeline-{MANUAL_ENTRY_EXTRACTION.version}"
    # The same facts, with none of the Envelope or line markers
    assert set(ExtractedFields.model_fields).isdisjoint(
        {"title", "company", "location_text", "description_first_line"}
    )


async def test_extraction_fills_in_the_workplace_type_only_when_the_ats_gave_none(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_llm: FakeLlm
) -> None:
    fake_llm.pipeline_extraction.respond_with(FACTS)  # remote

    await ingested(api, pulled("none"), pulled("onsite", workplace_type="onsite"))
    await run_queued_tasks()

    assert (await posting(api, "none"))["workplace_type"] == "remote"
    onsite = await posting(api, "onsite")
    assert onsite["workplace_type"] == "onsite"  # the ATS's own
    assert onsite["extracted_fields"]["workplace_type"] == "remote"


async def test_screened_out_postings_are_never_extracted_nor_evaluated(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_llm: FakeLlm
) -> None:
    fake_llm.decisions.decide_with(screen_out("Pastry Chef"))

    await ingested(api, pulled("in"), pulled("out", title="Pastry Chef"))
    await run_queued_tasks()

    assert extracted(fake_llm) == evaluated(fake_llm) == [DATA]
    out = await posting(api, "out")
    assert out["screened_in"] is False
    assert (out["extracted_fields"], out["evaluation_status"]) == (None, None)


async def test_unscreened_postings_are_never_extracted_nor_evaluated(
    client: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_llm: FakeLlm
) -> None:
    await write_career_profile(client)
    await report_adapters(client, *WAVE_1)
    await watched(client, "https://jobs.lever.co/acme")
    await rules(client)  # but no Google key to screen with

    await ingested(client, pulled("p1"))
    await run_queued_tasks()

    found = await posting(client, "p1")
    assert found["screened_in"] is None
    assert (found["extracted_fields"], found["evaluation_status"]) == (None, None)
    assert (fake_llm.pipeline_extraction.calls, fake_llm.evaluation.calls) == ([], [])


async def test_a_manual_entry_is_not_read_again_as_a_pipeline_posting(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_llm: FakeLlm
) -> None:
    await save_manual_entry(api, run_queued_tasks)
    await run_queued_tasks()

    assert len(fake_llm.manual_entry_extraction.calls) == 1
    assert len(fake_llm.evaluation.calls) == 1
    assert fake_llm.pipeline_extraction.calls == []


async def test_a_failed_extraction_still_goes_on_to_evaluation(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_llm: FakeLlm
) -> None:
    fake_llm.pipeline_extraction.respond_with(Failure("malformed", "Not the step's shape"))

    await ingested(api, pulled("p1"))
    await run_queued_tasks()

    found = await posting(api, "p1")
    assert found["extracted_fields"] is None
    assert found["evaluation_status"] == "done"
    assert await listed(api, "inbox") == [DATA]


async def test_a_failed_evaluation_is_shown_and_never_queued_again_on_its_own(
    client: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_llm: FakeLlm
) -> None:
    await report_adapters(client, *WAVE_1)
    await watched(client, "https://jobs.lever.co/acme")
    await add_google_key(client)
    await rules(client)  # but no Career Profile to judge postings against

    await ingested(client, pulled("p1"))
    await run_queued_tasks()
    await ingested(client, pulled("p1"))  # seen again, which looks for work once more
    await run_queued_tasks()

    found = await posting(client, "p1")
    [run] = await evaluations(client, found["id"])
    assert run["status"] == "failed"
    assert run["failure"]["kind"] == "missing_input"
    assert fake_llm.evaluation.calls == []
    # The user re-runs it once they wrote what was missing
    await write_career_profile(client)
    assert (await client.post(f"/api/job-postings/{found['id']}/evaluations")).status_code == 201
    await run_queued_tasks()
    assert (await posting(client, "p1"))["evaluation_status"] == "done"


# Automatic work


async def test_extraction_and_evaluation_are_recorded_as_automatic_work(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, settings: Settings
) -> None:
    await ingested(api, pulled("p1"))
    await run_queued_tasks()

    posting_id = (await posting(api, "p1"))["id"]
    for step in ("extraction", "evaluation"):
        [call] = calls(settings, step)
        assert (call["automatic"], call["first_run"]) == (True, False)
        assert call["job_posting_id"] == posting_id
        assert call["outcome"] == "ok"


async def test_extraction_and_evaluation_wait_while_the_provider_refuses_calls_for_the_account(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_llm: FakeLlm
) -> None:
    fake_llm.pipeline_extraction.respond_with(NO_CREDIT, FACTS)

    await ingested(
        api,
        pulled("old", title="Data Engineer I", ats_published_at=OLD),
        pulled("new", title="Data Engineer II", ats_published_at=NEWEST),
    )
    await run_queued_tasks()

    # The newest was refused; the other waits too, uncalled, and neither failed
    assert extracted(fake_llm) == ["Data Engineer II"]
    assert fake_llm.evaluation.calls == []
    [wait] = (await api.get("/api/waits")).json()
    assert (wait["provider"], wait["waiting_postings"]) == ("anthropic", 2)
    for ats_posting_id in ("old", "new"):
        found = await posting(api, ats_posting_id)
        assert (found["extracted_fields"], found["evaluation_status"]) == (None, None)

    assert (await api.post(f"/api/waits/{wait['id']}/try-again")).status_code == 200
    await run_queued_tasks()

    # Tried once more, the newest first; then the work resumes, newest first
    assert extracted(fake_llm) == ["Data Engineer II", "Data Engineer II", "Data Engineer I"]
    assert evaluated(fake_llm) == ["Data Engineer II", "Data Engineer I"]
    assert (await api.get("/api/waits")).json() == []
    assert await listed(api, "inbox") == ["Data Engineer II", "Data Engineer I"]


# The order automatic work runs in


async def test_automatic_extraction_and_evaluation_take_the_newest_published_first(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_llm: FakeLlm
) -> None:
    """The oldest posting arrives first; the newer ones while its extraction runs, so that
    its Evaluation, queued first, waits behind theirs."""
    newer_arrived = False

    async def while_extracting(posting_text: str) -> None:
        nonlocal newer_arrived
        if not newer_arrived:
            newer_arrived = True
            await ingested(
                api,
                pulled("newer", title="Data Engineer II", ats_published_at=NEWER),
                pulled("newest", title="Data Engineer III", ats_published_at=NEWEST),
                ats_board="globex",
            )

    fake_llm.pipeline_extraction.while_answering(while_extracting)

    await ingested(api, pulled("old", title="Data Engineer I", ats_published_at=OLD))
    await run_queued_tasks()

    assert extracted(fake_llm) == ["Data Engineer I", "Data Engineer III", "Data Engineer II"]
    assert evaluated(fake_llm) == ["Data Engineer III", "Data Engineer II", "Data Engineer I"]


async def test_user_started_work_goes_ahead_of_automatic_extraction_and_evaluation(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_llm: FakeLlm
) -> None:
    """While the newest posting is evaluated, the user pastes a Clipping: it is read before
    any other automatic work."""
    order: list[str] = []

    async def while_evaluating(prompt: Any) -> None:
        order.append(f"evaluation of {title_of(prompt.posting)}")
        if "the Clipping" not in order and len(fake_llm.evaluation.calls) == 1:
            response = await api.post("/api/clippings", json={"pasted_text": PASTED_TEXT})
            assert response.status_code == 201

    async def while_extracting(posting_text: str) -> None:
        order.append(f"extraction of {title_of(posting_text)}")

    async def while_reading_the_clipping(_: str) -> None:
        order.append("the Clipping")

    fake_llm.evaluation.while_answering(while_evaluating)
    fake_llm.pipeline_extraction.while_answering(while_extracting)
    fake_llm.manual_entry_extraction.while_answering(while_reading_the_clipping)

    await ingested(
        api,
        pulled("old", title="Data Engineer I", ats_published_at=OLD),
        pulled("new", title="Data Engineer II", ats_published_at=NEWEST),
    )
    await run_queued_tasks()

    assert order == [
        "extraction of Data Engineer II",
        "evaluation of Data Engineer II",
        "the Clipping",
        "extraction of Data Engineer I",
        "evaluation of Data Engineer I",
    ]


async def test_an_evaluation_the_user_asks_for_meanwhile_is_the_only_one(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_llm: FakeLlm, settings: Settings
) -> None:
    """While the posting is extracted, the user pastes a Clipping, and while that is read,
    asks for the posting's Evaluation: the look that follows the extraction queues none."""

    answered: list[int] = []  # asserted here, since the worker would retry a failed hook

    async def while_extracting(_: str) -> None:
        response = await api.post("/api/clippings", json={"pasted_text": PASTED_TEXT})
        answered.append(response.status_code)

    async def while_reading_the_clipping(_: str) -> None:
        response = await api.post(
            f"/api/job-postings/{(await posting(api, 'p1'))['id']}/evaluations"
        )
        answered.append(response.status_code)

    fake_llm.pipeline_extraction.while_answering(while_extracting)
    fake_llm.manual_entry_extraction.while_answering(while_reading_the_clipping)

    await ingested(api, pulled("p1"))
    await run_queued_tasks()

    assert answered == [201, 201]
    assert [call["automatic"] for call in calls(settings, "evaluation")] == [False]
    [run] = await evaluations(api, (await posting(api, "p1"))["id"])
    assert run["status"] == "done"


async def test_an_evaluation_whose_posting_closed_before_it_started_is_skipped(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_llm: FakeLlm
) -> None:
    """The old posting's Evaluation is queued, then waits behind a newer posting's work,
    during which the old one closes."""
    newer_arrived = False

    async def while_extracting(posting_text: str) -> None:
        nonlocal newer_arrived
        if not newer_arrived:
            newer_arrived = True
            await ingested(api, pulled("new", ats_published_at=NEWEST), ats_board="globex")

    async def while_evaluating(prompt: Any) -> None:
        # Acme's board no longer has the old posting
        await ingested(api, pulled("other", title="Pastry Chef"))

    fake_llm.decisions.decide_with(screen_out("Pastry Chef"))
    fake_llm.pipeline_extraction.while_answering(while_extracting)
    fake_llm.evaluation.while_answering(while_evaluating)

    await ingested(api, pulled("old", ats_published_at=OLD))
    await run_queued_tasks()

    old = await posting(api, "old")
    assert old["closed_at"] is not None
    assert len(fake_llm.evaluation.calls) == 1  # only the new one's
    [run] = await evaluations(api, old["id"])
    assert (run["status"], run["failure"]) == ("skipped", None)
    assert old["evaluation_status"] is None  # a skipped run is not the latest


async def test_an_extraction_whose_posting_closed_before_it_started_is_skipped(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_llm: FakeLlm, settings: Settings
) -> None:
    """The old posting's extraction is queued, then waits behind a newer posting's work,
    during which the old one closes."""
    newer_arrived = False

    async def while_screening(request: DecisionRequest) -> None:
        nonlocal newer_arrived
        if not newer_arrived:
            newer_arrived = True
            await ingested(api, pulled("new", ats_published_at=NEWEST), ats_board="globex")

    async def while_evaluating(prompt: Any) -> None:
        await ingested(api, pulled("other", title="Pastry Chef"))

    fake_llm.decisions.while_answering(while_screening)
    fake_llm.decisions.decide_with(screen_out("Pastry Chef"))
    fake_llm.evaluation.while_answering(while_evaluating)

    await ingested(api, pulled("old", ats_published_at=OLD))
    await run_queued_tasks()

    old = await posting(api, "old")
    assert old["closed_at"] is not None
    assert len(fake_llm.pipeline_extraction.calls) == 1  # only the new one's
    assert (old["extracted_fields"], old["evaluation_status"]) == (None, None)
    assert extraction_runs(settings, old["id"]) == [("skipped", None)]


# Edits and reopening


async def test_a_substantive_edit_to_an_unacted_posting_extracts_and_evaluates_it_again(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_llm: FakeLlm
) -> None:
    await ingested(api, pulled("p1"))
    await run_queued_tasks()
    fake_llm.pipeline_extraction.respond_with(FACTS)

    await ingested(api, pulled("p1", description="Build pipelines, remotely."))
    await run_queued_tasks()

    assert len(fake_llm.decisions.calls) == 2  # screened again
    assert len(fake_llm.pipeline_extraction.calls) == len(fake_llm.evaluation.calls) == 2
    assert "Build pipelines, remotely." in fake_llm.pipeline_extraction.calls[-1]
    found = await posting(api, "p1")
    assert ExtractedFields.model_validate(found["extracted_fields"]) == FACTS
    assert found["workplace_type"] == "remote"
    latest, earlier = await evaluations(api, found["id"])
    assert (latest["status"], earlier["status"]) == ("done", "done")
    assert (latest["outdated"], earlier["outdated"]) == (False, True)
    assert found["evaluation"]["outdated"] is False


async def test_a_substantive_edit_that_screens_the_posting_out_evaluates_nothing(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_llm: FakeLlm
) -> None:
    fake_llm.pipeline_extraction.respond_with(FACTS)
    await ingested(api, pulled("p1"))
    await run_queued_tasks()
    fake_llm.decisions.decide_with(screen_out("Pastry Chef"))

    await ingested(api, pulled("p1", title="Pastry Chef", description="Bake bread."))
    await run_queued_tasks()

    assert len(fake_llm.pipeline_extraction.calls) == len(fake_llm.evaluation.calls) == 1
    found = await posting(api, "p1")
    assert found["screened_in"] is False
    # The earlier text's facts are gone with it: none is read from the new one
    assert (found["extracted_fields"], found["workplace_type"]) == (None, None)


@pytest.mark.parametrize("screens_in", [True, False])
@pytest.mark.parametrize(("act", "list_name"), [("maybe", "later"), ("apply", "shortlist")])
async def test_an_acted_on_posting_keeps_its_evaluation_outdated_and_its_list_after_an_edit(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    fake_llm: FakeLlm,
    act: str,
    list_name: str,
    screens_in: bool,
) -> None:
    await ingested(api, pulled("p1"))
    await run_queued_tasks()
    posting_id = (await posting(api, "p1"))["id"]
    if act == "apply":
        response = await api.post(f"/api/job-postings/{posting_id}/applications")
        assert response.status_code == 201, response.text
    else:
        await triage(api, posting_id, act)
    assert await listed(api, list_name) == [DATA]
    if not screens_in:
        fake_llm.decisions.decide_with(screen_out(DATA))

    await ingested(api, pulled("p1", description="Build pipelines, and more."))
    await run_queued_tasks()

    assert len(fake_llm.decisions.calls) == 2  # screened again
    assert len(fake_llm.pipeline_extraction.calls) == len(fake_llm.evaluation.calls) == 1
    found = await posting(api, "p1")
    assert found["screened_in"] is screens_in
    assert len(await evaluations(api, posting_id)) == 1
    assert found["evaluation"]["outdated"] is True
    assert await listed(api, list_name) == [DATA]


async def test_a_reopened_posting_whose_text_changed_is_extracted_and_evaluated_again(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_llm: FakeLlm
) -> None:
    await ingested(api, pulled("p1"))
    await run_queued_tasks()
    await ingested(api, pulled("other", title="Pastry Chef"))  # closes it
    fake_llm.decisions.decide_with(screen_out("Pastry Chef"))
    await run_queued_tasks()
    assert (await posting(api, "p1"))["closed_at"] is not None

    await ingested(api, pulled("p1", description="Build pipelines again."))
    await run_queued_tasks()

    found = await posting(api, "p1")
    assert found["closed_at"] is None
    assert extracted(fake_llm) == evaluated(fake_llm) == [DATA, DATA]
    assert found["evaluation"]["outdated"] is False


@pytest.mark.parametrize("rules_changed", [False, True])
async def test_a_reopened_posting_whose_text_is_unchanged_keeps_its_extraction_and_evaluation(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_llm: FakeLlm, rules_changed: bool
) -> None:
    fake_llm.pipeline_extraction.respond_with(FACTS)
    await ingested(api, pulled("p1"))
    await run_queued_tasks()
    await ingested(api, pulled("other", title="Pastry Chef"))  # closes it
    fake_llm.decisions.decide_with(screen_out("Pastry Chef"))
    await run_queued_tasks()
    screened = len(fake_llm.decisions.calls)
    if rules_changed:
        await rules(api, locations=["remote in Canada"])
        await run_queued_tasks()  # re-screens the open postings only
    screened_while_closed = len(fake_llm.decisions.calls)

    await ingested(api, pulled("p1"))
    await run_queued_tasks()

    found = await posting(api, "p1")
    assert found["closed_at"] is None
    # Screened again only under newer Screening Rules than its Screening read
    assert len(fake_llm.decisions.calls) == screened_while_closed + int(rules_changed)
    assert screened_while_closed == screened + int(rules_changed)
    assert extracted(fake_llm) == evaluated(fake_llm) == [DATA]
    assert ExtractedFields.model_validate(found["extracted_fields"]) == FACTS
    assert found["evaluation"]["outdated"] is False
    assert await listed(api, "inbox") == [DATA]


async def test_an_evaluation_whose_posting_the_user_acted_on_while_it_waited_is_skipped(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_llm: FakeLlm
) -> None:
    """The old posting's Evaluation is queued, then waits behind a newer posting's work,
    during which the user triages the old one."""
    newer_arrived = False

    async def while_extracting(posting_text: str) -> None:
        nonlocal newer_arrived
        if not newer_arrived:
            newer_arrived = True
            await ingested(api, pulled("new", ats_published_at=NEWEST), ats_board="globex")

    async def while_evaluating(prompt: Any) -> None:
        await triage(api, (await posting(api, "old"))["id"], "maybe")

    fake_llm.pipeline_extraction.while_answering(while_extracting)
    fake_llm.evaluation.while_answering(while_evaluating)

    await ingested(api, pulled("old", ats_published_at=OLD))
    await run_queued_tasks()

    old = await posting(api, "old")
    assert len(fake_llm.evaluation.calls) == 1  # only the new one's
    [run] = await evaluations(api, old["id"])
    assert (run["status"], run["failure"]) == ("skipped", None)


# Work that waits while the posting changes


@pytest.mark.parametrize("step", ["extraction", "evaluation"])
@pytest.mark.parametrize("change", ["screens out", "rules screen it out", "acted on"])
async def test_waiting_work_no_longer_wanted_is_skipped_when_work_resumes(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    fake_llm: FakeLlm,
    settings: Settings,
    step: str,
    change: str,
) -> None:
    if step == "extraction":
        fake_llm.pipeline_extraction.respond_with(NO_CREDIT, FACTS)
    else:
        fake_llm.evaluation.respond_with(NO_CREDIT, NO_DEAL_BREAKERS_JUDGED)
    await ingested(api, pulled("p1"))
    await run_queued_tasks()
    posting_id = (await posting(api, "p1"))["id"]
    if change == "screens out":
        fake_llm.decisions.decide_with(screen_out("Pastry Chef"))
        await ingested(api, pulled("p1", title="Pastry Chef"))
        await run_queued_tasks()
        assert (await posting(api, "p1"))["screened_in"] is False
    elif change == "rules screen it out":  # its text the same
        fake_llm.decisions.decide_with(screen_out(DATA))
        await rules(api, locations=["remote in Canada"])
        await run_queued_tasks()
        assert (await posting(api, "p1"))["screened_in"] is False
    else:
        await triage(api, posting_id, "maybe")

    await try_again(api)
    await run_queued_tasks()

    # Never called again: neither on the old text nor on the new one
    assert len(fake_llm.pipeline_extraction.calls) == 1
    assert len(fake_llm.evaluation.calls) == int(step == "evaluation")
    found = await posting(api, "p1")
    if step == "extraction":
        assert extraction_runs(settings, posting_id) == [("skipped", None)]
        assert (found["extracted_fields"], found["evaluation_status"]) == (None, None)
    else:
        [run] = await evaluations(api, posting_id)
        assert (run["status"], run["failure"]) == ("skipped", None)
    assert found["evaluation"] is None


@pytest.mark.parametrize("step", ["extraction", "evaluation"])
async def test_work_held_by_a_wait_never_keeps_a_newer_postings_work_off_the_queue(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    fake_llm: FakeLlm,
    monkeypatch: pytest.MonkeyPatch,
    step: str,
) -> None:
    """However few runs a look queues, the old posting's, held, leaves room for the new one's,
    which is tried first."""
    monkeypatch.setattr(pipeline_extraction, "QUEUED_PER_LOOK", 1)
    if step == "extraction":
        fake_llm.pipeline_extraction.respond_with(NO_CREDIT, FACTS)
    else:
        fake_llm.evaluation.respond_with(NO_CREDIT, NO_DEAL_BREAKERS_JUDGED)
    await ingested(api, pulled("old", title="Data Engineer I", ats_published_at=OLD))
    await run_queued_tasks()
    await ingested(
        api, pulled("new", title="Data Engineer II", ats_published_at=NEWEST), ats_board="globex"
    )
    await run_queued_tasks()
    [wait] = (await api.get("/api/waits")).json()
    assert wait["waiting_postings"] == 2

    await try_again(api)
    await run_queued_tasks()

    if step == "extraction":
        assert extracted(fake_llm) == ["Data Engineer I", "Data Engineer II", "Data Engineer I"]
        assert evaluated(fake_llm) == ["Data Engineer II", "Data Engineer I"]
    else:
        assert extracted(fake_llm) == ["Data Engineer I", "Data Engineer II"]
        assert evaluated(fake_llm) == ["Data Engineer I", "Data Engineer II", "Data Engineer I"]
    assert await listed(api, "inbox") == ["Data Engineer II", "Data Engineer I"]


@pytest.mark.parametrize("step", ["extraction", "evaluation"])
async def test_work_held_across_edits_back_to_its_text_is_skipped_unless_screened_again(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    fake_llm: FakeLlm,
    settings: Settings,
    step: str,
) -> None:
    """The posting is edited, then edited back to the text its held work read, and that
    text's Screening fails: it is not screened in, so nothing more runs."""
    if step == "extraction":
        fake_llm.pipeline_extraction.respond_with(NO_CREDIT, FACTS)
    else:
        fake_llm.evaluation.respond_with(NO_CREDIT, NO_DEAL_BREAKERS_JUDGED)
    await ingested(api, pulled("p1"))
    await run_queued_tasks()
    await ingested(api, pulled("p1", description="Build pipelines, remotely."))
    await run_queued_tasks()
    fake_llm.decisions.respond_with(Failure("rejected", "Unknown model"))
    await ingested(api, pulled("p1"))
    await run_queued_tasks()
    found = await posting(api, "p1")
    assert found["screened_in"] is True  # as the edited text was
    assert len(fake_llm.decisions.calls) == 3

    await try_again(api)
    await run_queued_tasks()

    assert len(fake_llm.pipeline_extraction.calls) == 1
    assert len(fake_llm.evaluation.calls) == int(step == "evaluation")
    # The edited text's extraction, queued and held in turn, is skipped as well
    runs = extraction_runs(settings, found["id"])
    if step == "extraction":
        assert runs == [("skipped", None)] * 2
    else:
        assert runs == [("done", None), ("skipped", None)]
        [run] = await evaluations(api, found["id"])
        assert (run["status"], run["failure"]) == ("skipped", None)
    assert (await posting(api, "p1"))["evaluation"] is None


@pytest.mark.parametrize("step", ["extraction", "evaluation"])
async def test_work_held_across_edits_back_to_its_text_gives_way_to_fresh_work_in_order(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    fake_llm: FakeLlm,
    settings: Settings,
    step: str,
) -> None:
    """The posting is edited to a text that screens out, then back to the text its held work
    read, which screens in again: it is extracted, then evaluated, afresh."""
    if step == "extraction":
        fake_llm.pipeline_extraction.respond_with(NO_CREDIT, FACTS)
    else:
        fake_llm.evaluation.respond_with(NO_CREDIT, NO_DEAL_BREAKERS_JUDGED)
    fake_llm.decisions.decide_with(screen_out("Pastry Chef"))
    await ingested(api, pulled("p1"))
    await run_queued_tasks()
    await ingested(api, pulled("p1", title="Pastry Chef"))
    await run_queued_tasks()
    await ingested(api, pulled("p1"))
    await run_queued_tasks()
    assert (await posting(api, "p1"))["screened_in"] is True
    [wait] = (await api.get("/api/waits")).json()
    assert wait["waiting_postings"] == 1
    answered = len(ended_calls(settings))

    await try_again(api)
    await run_queued_tasks()

    assert ended_calls(settings)[answered:] == ["extraction", "evaluation"]
    found = await posting(api, "p1")
    assert found["evaluation"]["outdated"] is False
    assert await listed(api, "inbox") == [DATA]


async def test_an_edit_back_to_a_screened_text_after_a_failed_screening_is_screened_again(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_llm: FakeLlm
) -> None:
    """Its first text screens in; the Screening of its edit fails; once edited back, it is
    screened again, and now screens out: nothing more runs."""
    await ingested(api, pulled("p1"))
    await run_queued_tasks()
    fake_llm.decisions.respond_with(Failure("rejected", "Unknown model"))
    await ingested(api, pulled("p1", description="Build pipelines, remotely."))
    await run_queued_tasks()
    fake_llm.decisions.decide_with(screen_out(DATA))

    await ingested(api, pulled("p1"))
    await run_queued_tasks()

    assert len(fake_llm.decisions.calls) == 3
    assert (await posting(api, "p1"))["screened_in"] is False
    assert len(fake_llm.pipeline_extraction.calls) == len(fake_llm.evaluation.calls) == 1


async def test_an_evaluation_the_user_asked_for_that_was_lost_gives_way_after_an_edit(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    fake_llm: FakeLlm,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The user asks for an Evaluation again, whose worker dies before starting it; the
    posting is then edited, and screens in: it is extracted and evaluated afresh."""
    await ingested(api, pulled("p1"))
    await run_queued_tasks()
    posting_id = (await posting(api, "p1"))["id"]
    assert (await api.post(f"/api/job-postings/{posting_id}/evaluations")).status_code == 201
    with psycopg.connect(settings.database_url) as conn:
        # A worker took the task from the queue, then died: its heartbeat stopped
        conn.execute(
            "WITH dead AS (INSERT INTO procrastinate_workers (last_heartbeat)"
            " VALUES (now() - interval '2 hours') RETURNING id)"
            " UPDATE procrastinate_jobs SET status = 'doing', worker_id = (SELECT id FROM dead)"
            " WHERE task_name = 'evaluate' AND status = 'todo'"
        )
    monkeypatch.setattr(llm_runs, "STUCK_AFTER", timedelta(0))  # as if long ago

    await ingested(api, pulled("p1", description="Build pipelines, remotely."))
    await run_queued_tasks()

    assert extracted(fake_llm) == evaluated(fake_llm) == [DATA, DATA]
    latest, lost, first = await evaluations(api, posting_id)
    assert (latest["status"], latest["outdated"]) == ("done", False)
    assert (lost["status"], lost["failure"]["kind"]) == ("failed", "stuck")
    assert first["status"] == "done"


async def test_evaluating_every_unacted_posting_again_leaves_out_an_edit_not_yet_screened_in(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_llm: FakeLlm
) -> None:
    await ingested(api, pulled("p1"))
    await run_queued_tasks()
    fake_llm.decisions.respond_with(Failure("rejected", "Unknown model"))
    await ingested(api, pulled("p1", title="Pastry Chef"))
    await run_queued_tasks()
    assert (await posting(api, "p1"))["screened_in"] is True  # as its earlier text was

    response = await api.post("/api/evaluations/rerun-unacted")

    assert (response.status_code, response.json()) == (201, [])
    await run_queued_tasks()
    assert evaluated(fake_llm) == [DATA]


@pytest.mark.parametrize("screens_in", [False, True])
async def test_evaluating_every_unacted_posting_again_skips_one_edited_before_its_turn(
    api: httpx.AsyncClient,
    run_queued_tasks: RunTasks,
    fake_llm: FakeLlm,
    settings: Settings,
    screens_in: bool,
) -> None:
    """The posting is edited after its Evaluation is asked for again, before that starts:
    the request was for the text that screened in, so it is skipped without a call, and the
    edit is screened, then extracted and evaluated if it screens in."""
    await ingested(api, pulled("p1"))
    await run_queued_tasks()
    posting_id = (await posting(api, "p1"))["id"]
    response = await api.post("/api/evaluations/rerun-unacted")
    assert (response.status_code, len(response.json())) == (201, 1)
    if not screens_in:
        fake_llm.decisions.decide_with(screen_out("Pastry Chef"))
    title = DATA if screens_in else "Pastry Chef"
    answered = len(ended_calls(settings))

    await ingested(api, pulled("p1", title=title, description="Build pipelines, remotely."))
    await run_queued_tasks()

    after = ["screening", "extraction", "evaluation"] if screens_in else ["screening"]
    assert ended_calls(settings)[answered:] == after
    latest, skipped, *_ = await evaluations(api, posting_id)
    if screens_in:
        assert (latest["status"], latest["outdated"]) == ("done", False)
    else:
        skipped, latest = latest, skipped
        assert latest["outdated"] is True
    assert (skipped["status"], skipped["failure"]) == ("skipped", None)


async def test_evaluating_every_unacted_posting_again_skips_one_screened_out_before_its_turn(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_llm: FakeLlm
) -> None:
    """The user asks for every Evaluation again, and before the posting's turn the Screening
    Rules change, its text the same: it is no longer cleared, and then screens out."""
    await ingested(api, pulled("p1"))
    await run_queued_tasks()
    posting_id = (await posting(api, "p1"))["id"]
    asked = await api.post("/api/evaluations/rerun-unacted")
    assert len(asked.json()) == 1
    fake_llm.decisions.decide_with(screen_out(DATA))

    await rules(api, locations=["remote in Canada"])
    await run_queued_tasks()

    assert (await posting(api, "p1"))["screened_in"] is False
    assert evaluated(fake_llm) == [DATA]
    skipped, first = await evaluations(api, posting_id)
    assert (skipped["status"], skipped["failure"]) == ("skipped", None)
    assert first["status"] == "done"


async def test_evaluating_every_unacted_posting_again_leaves_out_one_being_screened_again(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_llm: FakeLlm
) -> None:
    await ingested(api, pulled("p1"))
    await run_queued_tasks()
    asked: list[int] = []

    async def while_screening(_: DecisionRequest) -> None:
        asked.append(len((await api.post("/api/evaluations/rerun-unacted")).json()))

    fake_llm.decisions.while_answering(while_screening)
    await rules(api, locations=["remote in Canada"])
    await run_queued_tasks()

    assert asked == [0]
    assert (await posting(api, "p1"))["screened_in"] is True


async def test_an_evaluation_the_user_asked_for_before_the_upgrade_still_runs(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_llm: FakeLlm, settings: Settings
) -> None:
    """Asked for, of an acted-on posting, before Evaluations recorded the version of the text
    they read: once upgraded, it still reads the text as it starts."""
    await ingested(api, pulled("p1"))
    await run_queued_tasks()
    posting_id = (await posting(api, "p1"))["id"]
    await triage(api, posting_id, "maybe")
    assert (await api.post(f"/api/job-postings/{posting_id}/evaluations")).status_code == 201
    migrations.downgrade(settings.database_url, "0030")

    migrations.upgrade(settings.database_url)
    await run_queued_tasks()

    assert evaluated(fake_llm) == [DATA, DATA]
    assert [run["status"] for run in await evaluations(api, posting_id)] == ["done", "done"]


# What an edit leaves


async def test_an_edit_back_to_an_earlier_text_extracts_and_evaluates_it_again(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_llm: FakeLlm
) -> None:
    fake_llm.pipeline_extraction.respond_with(FACTS)  # remote
    fake_llm.decisions.decide_with(screen_out("Pastry Chef"))
    await ingested(api, pulled("p1"))
    await run_queued_tasks()
    await ingested(api, pulled("p1", title="Pastry Chef"))
    await run_queued_tasks()
    assert (await posting(api, "p1"))["workplace_type"] is None  # the ATS gave none

    await ingested(api, pulled("p1"))
    await run_queued_tasks()

    assert len(fake_llm.decisions.calls) == 3
    assert extracted(fake_llm) == evaluated(fake_llm) == [DATA, DATA]
    found = await posting(api, "p1")
    assert found["workplace_type"] == "remote"
    assert found["evaluation"]["outdated"] is False
    assert [run["status"] for run in await evaluations(api, found["id"])] == ["done", "done"]


async def test_a_failed_extraction_of_a_changed_text_leaves_none_of_the_earlier_facts(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_llm: FakeLlm
) -> None:
    fake_llm.pipeline_extraction.respond_with(FACTS)
    await ingested(api, pulled("p1", description="Build pipelines. $150k-$180k."))
    await run_queued_tasks()
    fake_llm.pipeline_extraction.respond_with(Failure("malformed", "Not the step's shape"))

    await ingested(api, pulled("p1", description="Build pipelines."))
    await run_queued_tasks()

    found = await posting(api, "p1")
    assert found["extracted_fields"] is None
    assert found["evaluation"]["outdated"] is False  # evaluated all the same
