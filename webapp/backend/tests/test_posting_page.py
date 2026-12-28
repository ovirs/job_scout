"""What a Job Posting's own page reads besides the posting: its Screening runs beside today's
thresholds, and the logo of its Watchlist company; through the webapp's HTTP API against a real
Postgres."""

import re
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import pytest
from board_helpers import ingested, pulled
from clipping_helpers import save_manual_entry
from test_evaluations import a_result
from test_logos import PNG, kept, statements  # noqa: F401  # a fixture
from test_pipeline_extraction import posting
from test_screened_out import evaluated_anyway
from test_screening import BACKEND, DATA, PLATFORM, noul, rules
from test_screening_rules import title
from test_screening_thresholds import (
    D1,
    D2,
    DEFAULTS,
    NEAR,
    api,  # noqa: F401  # a fixture
    confirm,
    fake_decisions,  # noqa: F401  # a fixture
    save,
    screened,
    switch,
)
from test_watchlist import watched, watchlist
from test_watchlist_view import sql

from job_scout.config import Settings
from job_scout.llm.fake import FakeDecisions, FakeLlm
from job_scout.llm.interface import Failure
from job_scout.watchlist import logos

RunTasks = Callable[[], Awaitable[None]]


async def screenings(api: httpx.AsyncClient, posting_id: int) -> dict[str, Any]:  # noqa: F811
    """What the page's Screening section reads: today's thresholds, which come with the posting,
    and its `runs`."""
    response = await api.get(f"/api/job-postings/{posting_id}/screenings")
    assert response.status_code == 200, response.text
    return {**(await detail(api, posting_id))["screening_today"], "runs": response.json()}


async def detail(api: httpx.AsyncClient, posting_id: int) -> dict[str, Any]:  # noqa: F811
    response = await api.get(f"/api/job-postings/{posting_id}")
    assert response.status_code == 200, response.text
    found: dict[str, Any] = response.json()
    return found


def given_to_another_owner(settings: Settings, table: str, row_id: int) -> None:
    sql(settings, f"UPDATE {table} SET owner_id = %s WHERE id = %s", uuid.uuid4(), row_id)


# Its Screening runs


async def test_a_screening_shows_every_focus_with_its_score_and_todays_thresholds(
    api: httpx.AsyncClient,  # noqa: F811
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,  # noqa: F811
) -> None:
    await rules(api, [title(DATA, focuses=[BACKEND, PLATFORM])])
    answers = {"One fits": {"focus_1": noul(0.1994), "focus_2": noul(0.6)}}
    ids = await screened(api, run_queued_tasks, fake_decisions, answers)

    found = await screenings(api, ids["One fits"])

    assert (found["thresholds"], found["model"]) == (DEFAULTS, D2)
    assert (found["scores_model"], found["outdated"]) == (D2, False)
    [run] = found["runs"]
    assert (run["status"], run["screened_in"], run["model"]) == ("done", True, D2)
    assert run["matched_target_title"] == DATA
    assert run["scores"]["title"] == run["scores"]["location"] == 0.9
    assert run["scores"]["focuses"] == [
        {**BACKEND, "score": 0.1994},  # as given, not rounded
        {**PLATFORM, "score": 0.6},
    ]
    assert run["failure"] is None
    assert run["queued_at"] <= run["started_at"] <= run["finished_at"]
    # Its title and location were asked by this very run, before its Focuses
    assert run["focus_only"] is False


async def test_a_run_that_asked_the_focuses_alone_is_told_apart_newest_first(
    api: httpx.AsyncClient,  # noqa: F811
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,  # noqa: F811
) -> None:
    ids = await screened(api, run_queued_tasks, fake_decisions, {NEAR: {"title": noul(0.45)}})
    await confirm(api, title=0.4)
    await run_queued_tasks()

    found = await screenings(api, ids[NEAR])

    focuses_alone, first = found["runs"]
    assert (focuses_alone["focus_only"], first["focus_only"]) == (True, False)
    assert focuses_alone["scores"]["title"] == first["scores"]["title"] == 0.45
    assert focuses_alone["scores"]["focuses"] == [{**BACKEND, "score": 0.9}]
    assert first["scores"]["focuses"] is None  # not asked
    # The outcome each came to then, whatever today's thresholds make of the scores
    assert (focuses_alone["screened_in"], first["screened_in"]) == (True, False)
    assert found["thresholds"] == {**DEFAULTS, "title": 0.4}
    assert (await save(api, title=0.6)).status_code == 204
    after = await screenings(api, ids[NEAR])
    assert [run["screened_in"] for run in after["runs"]] == [True, False]
    assert after["thresholds"]["title"] == 0.6
    assert (await detail(api, ids[NEAR]))["screened_in"] is False


async def test_a_failed_run_says_why_and_the_next_asks_only_what_it_was_not_answered(
    api: httpx.AsyncClient,  # noqa: F811
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,  # noqa: F811
) -> None:
    fake_decisions.respond_with({}, Failure("rejected", "Google rejected the request"))
    await ingested(api, pulled("p1"))
    await run_queued_tasks()
    one = await posting(api, "p1")

    [failed] = (await screenings(api, one["id"]))["runs"]
    assert (failed["status"], failed["screened_in"], failed["scores"]) == ("failed", None, None)
    assert failed["failure"] == {"kind": "rejected", "reason": "Google rejected the request"}
    assert (failed["focus_only"], failed["model"]) == (False, D2)
    assert one["focus_check_due"] is True

    # Its first request was answered, so a run confirmed since asks the Focuses alone
    assert (await save(api, title=0.95)).status_code == 204
    fake_decisions.respond_with({})
    await confirm(api)
    await run_queued_tasks()

    latest, before = (await screenings(api, one["id"]))["runs"]
    assert (latest["status"], latest["focus_only"]) == ("done", True)
    assert (before["status"], before["focus_only"]) == ("failed", False)


async def test_a_failed_focus_only_run_stays_one_once_its_check_is_confirmed_again(
    api: httpx.AsyncClient,  # noqa: F811
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,  # noqa: F811
) -> None:
    ids = await screened(api, run_queued_tasks, fake_decisions, {NEAR: {"title": noul(0.45)}})
    fake_decisions.respond_with(Failure("rejected", "Google rejected the request"))
    await confirm(api, title=0.4)
    await run_queued_tasks()
    assert (await save(api)).status_code == 204
    fake_decisions.respond_with({})
    await confirm(api, title=0.4)
    await run_queued_tasks()

    runs = (await screenings(api, ids[NEAR]))["runs"]

    assert [(run["status"], run["focus_only"]) for run in runs] == [
        ("done", True),
        ("failed", True),
        ("done", False),
    ]


async def test_a_full_run_that_failed_on_its_focuses_is_never_taken_for_a_focus_only_one(
    api: httpx.AsyncClient,  # noqa: F811
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,  # noqa: F811
) -> None:
    ids = await screened(api, run_queued_tasks, fake_decisions, {NEAR: {}})
    # Everything is asked again, though the model, the text and the rules end up as they were
    await switch(api, D1)
    await switch(api, D2)
    fake_decisions.respond_with(
        {"title": noul(0.55)}, Failure("rejected", "Google rejected the request")
    )
    await run_queued_tasks()
    assert (await save(api, title=0.6)).status_code == 204
    fake_decisions.respond_with({})
    assert len(await confirm(api, title=0.5)) == 1
    await run_queued_tasks()

    runs = (await screenings(api, ids[NEAR]))["runs"]

    assert [(run["status"], run["focus_only"]) for run in runs] == [
        ("done", True),
        ("failed", False),
        ("done", False),
    ]


async def test_a_run_from_before_it_was_recorded_is_told_by_the_runs_before_it(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,  # noqa: F811
) -> None:
    ids = await screened(api, run_queued_tasks, fake_decisions, {NEAR: {"title": noul(0.45)}})
    await confirm(api, title=0.4)
    await run_queued_tasks()
    recorded = await screenings(api, ids[NEAR])

    sql(settings, "UPDATE screening_runs SET focuses_alone = NULL")

    assert [run["focus_only"] for run in recorded["runs"]] == [True, False]
    assert await screenings(api, ids[NEAR]) == recorded


async def test_a_posting_asked_everything_again_is_no_focus_only_run(
    api: httpx.AsyncClient,  # noqa: F811
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,  # noqa: F811
) -> None:
    await ingested(api, pulled("p1"))
    await run_queued_tasks()
    for changed in ("Another text.", "Build pipelines."):  # and back to the first
        await ingested(api, pulled("p1", description=changed))
        await run_queued_tasks()

    found = await screenings(api, (await posting(api, "p1"))["id"])

    assert [run["focus_only"] for run in found["runs"]] == [False] * 3
    assert len(fake_decisions.calls) == 6


async def test_scores_of_a_model_switched_away_from_are_told_from_todays_thresholds(
    api: httpx.AsyncClient,  # noqa: F811
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,  # noqa: F811
) -> None:
    ids = await screened(api, run_queued_tasks, fake_decisions, {"In": {}})

    await switch(api, D1)

    found = await screenings(api, ids["In"])
    assert (found["model"], found["scores_model"], found["outdated"]) == (D1, D2, True)
    assert found["thresholds"] == {"title": 0.3, "location": 0.4, "focus": 0.1}

    await run_queued_tasks()
    found = await screenings(api, ids["In"])
    assert (found["scores_model"], found["outdated"]) == (D1, False)
    assert [run["model"] for run in found["runs"]] == [D1, D2]


async def test_a_posting_is_read_with_its_scores_and_thresholds_of_one_moment(
    api: httpx.AsyncClient,  # noqa: F811
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ids = await screened(api, run_queued_tasks, fake_decisions, {NEAR: {"title": noul(0.55)}})
    of_board = logos.url_of_board

    async def saved_meanwhile(*args: Any, **kwargs: Any) -> str | None:
        monkeypatch.setattr(logos, "url_of_board", of_board)
        assert (await save(api, title=0.6)).status_code == 204
        return await of_board(*args, **kwargs)

    monkeypatch.setattr(logos, "url_of_board", saved_meanwhile)
    before = await detail(api, ids[NEAR])
    after = await detail(api, ids[NEAR])

    assert [
        (each["screened_in"], each["screening_today"]["thresholds"]["title"])
        for each in (before, after)
    ] == [(True, 0.5), (False, 0.6)]


async def test_a_posting_never_screened_has_no_runs(
    client: httpx.AsyncClient, run_queued_tasks: RunTasks
) -> None:
    entry = await save_manual_entry(client, run_queued_tasks)

    found = await screenings(client, entry["id"])

    assert found == {
        "model": D2,
        "thresholds": DEFAULTS,
        "scores_model": None,
        "outdated": False,
        "latest_status": None,
        "runs": [],
    }


async def test_only_its_owner_reads_a_postings_screenings(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    run_queued_tasks: RunTasks,
    fake_decisions: FakeDecisions,  # noqa: F811
) -> None:
    ids = await screened(api, run_queued_tasks, fake_decisions, {"Mine": {}, "Theirs": {}})
    [run] = (await screenings(api, ids["Mine"]))["runs"]

    given_to_another_owner(settings, "screening_runs", run["id"])
    given_to_another_owner(settings, "job_postings", ids["Theirs"])

    assert (await screenings(api, ids["Mine"]))["runs"] == []
    for unknown in (ids["Theirs"], 12345):
        response = await api.get(f"/api/job-postings/{unknown}/screenings")
        assert response.status_code == 404


# Its company's logo


@pytest.fixture
async def acme(api: httpx.AsyncClient, run_queued_tasks: RunTasks) -> dict[str, Any]:  # noqa: F811
    """A posting of Acme's, which has a logo."""
    assert await kept(api, PNG)
    await ingested(api, pulled("p1"))
    await run_queued_tasks()
    return await posting(api, "p1")


async def entry_of(api: httpx.AsyncClient, ats_board: str) -> dict[str, Any]:  # noqa: F811
    [entry] = [each for each in await watchlist(api) if each["ats_board"] == ats_board]
    return entry


async def test_a_posting_by_itself_gives_its_companys_logo_and_a_list_does_not(
    api: httpx.AsyncClient,  # noqa: F811
    acme: dict[str, Any],
    run_queued_tasks: RunTasks,
) -> None:
    url = (await detail(api, acme["id"]))["company_logo_url"]

    assert url == (await entry_of(api, "acme"))["logo_url"]
    assert re.fullmatch(r"/api/watchlist/\d+/logo\?v=\w+", url)
    assert (await api.get(url)).content == PNG
    assert "company_logo_url" not in acme  # as listed
    # What the page puts in the posting's place after an action keeps the logo
    path = f"/api/job-postings/{acme['id']}"
    answers = [
        await api.put(f"{path}/triage", json={"value": "maybe"}),
        await api.post(f"{path}/close"),
        await api.post(f"{path}/reopen"),
        await api.post(f"{path}/evaluate-now"),
    ]
    assert [each.json()["company_logo_url"] for each in answers] == [url] * 4
    assert (await evaluated_anyway(api, "p1"))["company_logo_url"] == url


async def test_the_logo_is_that_of_the_postings_board_never_of_a_companys_name(
    api: httpx.AsyncClient,  # noqa: F811
    settings: Settings,
    acme: dict[str, Any],
    run_queued_tasks: RunTasks,
) -> None:
    await watched(api, "https://jobs.lever.co/acme-labs")
    labs = await entry_of(api, "acme-labs")
    await api.patch(f"/api/watchlist/{labs['id']}", json={"company_name": acme["company"]})
    await ingested(api, pulled("p2"), ats_board="acme-labs")
    entry = await save_manual_entry(api, run_queued_tasks, company=acme["company"])

    same_name = await posting(api, "p2")
    assert same_name["company"] == entry["company"] == acme["company"]
    for posting_id in (same_name["id"], entry["id"]):
        assert (await detail(api, posting_id))["company_logo_url"] is None

    # Nor another owner's entry
    given_to_another_owner(settings, "watchlist_entries", (await entry_of(api, "acme"))["id"])
    assert (await detail(api, acme["id"]))["company_logo_url"] is None


async def test_a_company_removed_or_without_a_logo_gives_the_posting_none(
    api: httpx.AsyncClient,  # noqa: F811
    acme: dict[str, Any],
) -> None:
    entry = await entry_of(api, "acme")
    await api.delete(f"/api/watchlist/{entry['id']}")
    assert (await detail(api, acme["id"]))["company_logo_url"] is None

    await watched(api, "https://jobs.lever.co/acme")
    assert (await detail(api, acme["id"]))["company_logo_url"] == entry["logo_url"]

    await kept(api, None)
    assert (await detail(api, acme["id"]))["company_logo_url"] is None


async def test_reading_a_posting_never_loads_the_image(
    api: httpx.AsyncClient,  # noqa: F811
    acme: dict[str, Any],
    statements: list[str],  # noqa: F811
) -> None:
    statements.clear()

    await detail(api, acme["id"])

    assert any("watchlist_logos.version" in each for each in statements)
    assert not any("watchlist_logos.image" in each for each in statements)


# Which Evaluation its text goes with


async def test_a_posting_names_the_evaluation_its_text_is_judged_against(
    api: httpx.AsyncClient,  # noqa: F811
    acme: dict[str, Any],
    run_queued_tasks: RunTasks,
) -> None:
    async def runs() -> list[int]:
        response = await api.get(f"/api/job-postings/{acme['id']}/evaluations")
        return [run["id"] for run in response.json()]

    [first] = await runs()
    assert (await detail(api, acme["id"]))["evaluation"]["id"] == first

    await api.post(f"/api/job-postings/{acme['id']}/evaluations")
    assert (await detail(api, acme["id"]))["evaluation"]["id"] == first  # the other is not done
    await run_queued_tasks()

    [second, _] = await runs()
    assert (await detail(api, acme["id"]))["evaluation"]["id"] == second


@pytest.mark.parametrize(
    ("before", "quote", "after", "former"),
    [
        ("Acme", "Company: Acme", "Globex", True),
        ("Acme", "Company: Acme", "CME Group", True),  # the end of the quote, at its place
        ("Acme", "Acme", "Acme Robotics", False),
        ("O’Reilly", "Company: O'Reilly", "O’Reilly", False),
    ],
)
async def test_an_evaluation_says_when_it_quotes_a_name_the_company_no_longer_has(
    api: httpx.AsyncClient,  # noqa: F811
    run_queued_tasks: RunTasks,
    fake_llm: FakeLlm,
    before: str,
    quote: str,
    after: str,
    former: bool,
) -> None:
    [entry] = await watchlist(api)
    address = f"/api/watchlist/{entry['id']}"
    assert (await api.patch(address, json={"company_name": before})).is_success
    fake_llm.evaluation.respond_with(
        a_result(green_flags=[{"point": "Known.", "evidence": [quote]}])
    )
    await ingested(api, pulled("p1"))
    await run_queued_tasks()
    evaluated = await posting(api, "p1")
    assert evaluated["evaluation"]["quotes_former_company"] is False

    assert (await api.patch(address, json={"company_name": after})).is_success

    renamed = (await detail(api, evaluated["id"]))["evaluation"]
    assert (renamed["quotes_former_company"], renamed["outdated"]) == (former, False)
