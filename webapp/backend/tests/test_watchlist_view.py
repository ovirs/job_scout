"""What the Watchlist page reads: the companies a page at a time, searched, filtered and
sorted, each with the counts of its postings, and one company's postings by tab; through the
webapp's HTTP API against a real Postgres, with the fake LLM and the fake Decisions API
answering."""

from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import psycopg
import pytest
from board_helpers import fail, ingested, pulled, report
from sqlalchemy import event
from test_discovery import a_search, filed, result
from test_etl_api import report_adapters
from test_evaluations import write_career_profile
from test_pipeline_extraction import posting, screen_out, triage
from test_screened_out import evaluate_anyway
from test_screening import DATA, STAFF, add_google_key, by_title, noul, rules
from test_screening_rules import title
from test_watchlist import WAVE_1, paste, watched

from job_scout.config import Settings
from job_scout.evaluations.domain import CheckedResult
from job_scout.evaluations.prompt import Recommendation
from job_scout.llm.fake import NO_DEAL_BREAKERS_JUDGED, FakeLlm
from job_scout.llm.interface import Failure
from job_scout.runtime import Runtime
from job_scout.watchlist.models import WatchlistEntry
from job_scout.watchlist.routes import entry_or_404

RunTasks = Callable[[], Awaitable[None]]

CHEF = "Pastry Chef"
NONE = {
    "active": 0,
    "waiting_for_screening": 0,
    "screened_out": 0,
    "screened_in": 0,
    "evaluated": 0,
    "evaluation_failed": 0,
    "acted_on_first": 0,
    "waiting_for_evaluation": 0,
    "recommended": 0,
    "closed": 0,
}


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


async def companies(client: httpx.AsyncClient, **params: str | int) -> dict[str, Any]:
    response = await client.get("/api/watchlist", params=params)
    assert response.status_code == 200, response.text
    page: dict[str, Any] = response.json()
    return page


async def names(client: httpx.AsyncClient, **params: str | int) -> list[str]:
    return [each["company_name"] for each in (await companies(client, **params))["items"]]


async def acme(client: httpx.AsyncClient) -> dict[str, Any]:
    [only] = (await companies(client, q="acme"))["items"]
    # On its own it reads the same
    alone = await client.get(f"/api/watchlist/{only['id']}")
    assert (alone.status_code, alone.json()) == (200, only)
    found: dict[str, Any] = only
    return found


async def stats(client: httpx.AsyncClient) -> dict[str, int]:
    """Acme's, of which both sums hold."""
    found: dict[str, int] = (await acme(client))["stats"]
    assert found["active"] == (
        found["waiting_for_screening"] + found["screened_out"] + found["screened_in"]
    )
    assert found["screened_in"] == (
        found["evaluated"]
        + found["evaluation_failed"]
        + found["acted_on_first"]
        + found["waiting_for_evaluation"]
    )
    return found


async def tab(client: httpx.AsyncClient, name: str, **params: str | int) -> dict[str, Any]:
    """A page of one tab of Acme's postings."""
    response = await client.get(
        f"/api/watchlist/{(await acme(client))['id']}/job-postings", params={"tab": name, **params}
    )
    assert response.status_code == 200, response.text
    page: dict[str, Any] = response.json()
    return page


async def standings(client: httpx.AsyncClient) -> dict[str, str]:
    """Where each of Acme's postings stands, by title, each on one tab alone."""
    found: dict[str, str] = {}
    for name in ("screened_in", "screened_out", "waiting_for_screening", "closed"):
        for each in (await tab(client, name))["items"]:
            assert each["title"] not in found
            found[each["title"]] = each["standing"]
    return found


def sql(settings: Settings, statement: str, *params: Any) -> None:
    with psycopg.connect(settings.database_url) as conn:
        conn.execute(statement, params)


def evaluated_as(
    settings: Settings,
    posting_title: str,
    status: str,
    recommendation: Recommendation | None = None,
    score: int = 5,
    *,
    automatic: bool = True,
) -> None:
    """Give the posting another Evaluation, of its current text, as it stands in the table."""
    failure = ("error", "Overloaded") if status == "failed" else (None, None)
    outcome = (
        CheckedResult(
            deal_breaker_verdicts=[],
            red_flags=[],
            green_flags=[],
            score=score,
            recommendation=recommendation,
            summary="",
        ).model_dump_json()
        if status == "done" and recommendation is not None
        else None
    )
    sql(
        settings,
        "INSERT INTO evaluations (owner_id, job_posting_id, status, automatic, content_hash,"
        " content_version, failure_kind, failure_reason, recommendation, llm_recommendation,"
        " result)"
        " SELECT owner_id, id, %s, %s, content_hash, content_version, %s, %s, %s, %s, %s"
        " FROM job_postings WHERE title = %s",
        status,
        automatic,
        *failure,
        recommendation,
        recommendation,
        outcome,
        posting_title,
    )


def screened(settings: Settings, posting_title: str, *, passed: bool = True) -> None:
    """Screen the posting on its current text."""
    sql(
        settings,
        "UPDATE job_postings SET screened_in = %s, screened_content_hash = content_hash"
        " WHERE title = %s",
        passed,
        posting_title,
    )


async def stored(client: httpx.AsyncClient, *titles: str, ats_board: str = "acme") -> None:
    """Pull a board of postings with these titles, each also its id."""
    await ingested(client, *(pulled(each, title=each) for each in titles), ats_board=ats_board)


# The stats of a company


async def test_a_company_with_no_postings_counts_none(api: httpx.AsyncClient) -> None:
    assert await stats(api) == NONE


async def test_each_stat_counts_the_postings_that_stand_there(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    screened_in = ["apply", "maybe", "skip", "failed", "triaged", "queued", "waiting", "due"]
    gone = ["closed", "closed apply"]
    await stored(api, *screened_in, "out", "sent on", "unscreened", "focus", *gone)
    for each in [*screened_in, *gone]:
        screened(settings, each)
    for each in ("out", "sent on", "focus"):
        screened(settings, each, passed=False)
    sql(settings, "UPDATE job_postings SET evaluate_anyway = true WHERE title = 'sent on'")
    sql(settings, "UPDATE job_postings SET focus_check_due = true WHERE title = 'focus'")
    recommendations: tuple[Recommendation, ...] = ("apply", "maybe", "skip")
    for recommendation in recommendations:
        evaluated_as(settings, recommendation, "done", recommendation)
    evaluated_as(settings, "closed apply", "done", "apply")
    evaluated_as(settings, "failed", "failed")
    evaluated_as(settings, "queued", "queued")
    evaluated_as(settings, "waiting", "waiting")
    evaluated_as(settings, "sent on", "running", automatic=False)
    await triage(api, (await posting(api, "triaged"))["id"], "maybe")
    sql(settings, "UPDATE job_postings SET closed_at = now() WHERE title LIKE 'closed%%'")

    assert await stats(api) == {
        "active": 12,
        "waiting_for_screening": 2,
        "screened_out": 1,
        "screened_in": 9,
        "evaluated": 3,
        "evaluation_failed": 1,
        "acted_on_first": 1,
        "waiting_for_evaluation": 4,
        "recommended": 2,
        "closed": 2,
    }
    assert await standings(api) == {
        "apply": "evaluated",
        "maybe": "evaluated",
        "skip": "evaluated",
        "failed": "evaluation_failed",
        "triaged": "triaged_first",
        "queued": "evaluation_queued",
        "sent on": "evaluation_running",
        "waiting": "evaluation_waiting",
        "due": "evaluation_due",
        "out": "screened_out",
        "unscreened": "waiting_for_screening",
        "focus": "waiting_for_screening",
        "closed": "closed",
        "closed apply": "closed",
    }
    company = await acme(api)
    assert (company["evaluating"], company["evaluation_waiting"]) == (True, True)


async def test_a_posting_whose_screening_was_withdrawn_waits_for_screening(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_llm: FakeLlm
) -> None:
    fake_llm.decisions.decide_with(screen_out(CHEF))
    await stored(api, DATA, CHEF)
    await run_queued_tasks()
    before = await stats(api)
    assert (before["screened_in"], before["screened_out"], before["evaluated"]) == (1, 1, 1)

    await rules(api, [title(DATA), title(STAFF)])

    # The old answers are still on the postings, but they are of the earlier rules
    assert (await posting(api, DATA))["screened_in"] is True
    assert (await posting(api, CHEF))["screened_in"] is False
    assert await stats(api) == {**NONE, "active": 2, "waiting_for_screening": 2}

    await run_queued_tasks()
    assert await stats(api) == before


async def test_a_posting_whose_text_changed_waits_for_screening_unless_sent_on_anyway(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_llm: FakeLlm
) -> None:
    fake_llm.decisions.decide_with(screen_out(CHEF))
    await stored(api, DATA, CHEF)
    await run_queued_tasks()
    await evaluate_anyway(api, (await posting(api, CHEF))["id"])
    await run_queued_tasks()

    changed = [pulled(each, title=each, description="Changed.") for each in (DATA, CHEF)]
    await ingested(api, *changed)

    # The Evaluation of the earlier text still counts
    assert await standings(api) == {DATA: "waiting_for_screening", CHEF: "evaluated"}


async def test_the_latest_finished_evaluation_counts_whatever_came_after_it(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    await stored(api, "one")
    screened(settings, "one")
    evaluated_as(settings, "one", "failed")
    assert (await stats(api))["evaluation_failed"] == 1

    evaluated_as(settings, "one", "done", "apply")
    assert (await stats(api))["recommended"] == 1
    evaluated_as(settings, "one", "done", "skip")
    evaluated_as(settings, "one", "failed")
    evaluated_as(settings, "one", "skipped")

    found = await stats(api)
    assert (found["evaluated"], found["recommended"], found["evaluation_failed"]) == (1, 0, 0)
    [only] = (await tab(api, "screened_in"))["items"]
    assert (only["standing"], only["recommendation"]) == ("evaluated", "skip")


async def test_an_evaluation_asked_for_with_the_rest_goes_on_only_for_the_text_it_was_asked_for(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    """Asked for with "evaluate every posting again", it is skipped once the text changed, and
    a posting acted on gets no other."""
    await stored(api, DATA)
    screened(settings, DATA)
    evaluated_as(settings, DATA, "queued", automatic=False)
    sql(settings, "UPDATE evaluations SET for_screened_text = true")
    await triage(api, (await posting(api, DATA))["id"], "interested")
    assert await standings(api) == {DATA: "evaluation_queued"}

    await ingested(api, pulled(DATA, title=DATA, description="Changed."))
    screened(settings, DATA)
    assert await standings(api) == {DATA: "triaged_first"}

    # Asked for by itself, it reads the text there is as it starts
    sql(settings, "UPDATE evaluations SET for_screened_text = false")
    assert await standings(api) == {DATA: "evaluation_queued"}


@pytest.mark.parametrize("act", ["triage", "application"])
@pytest.mark.parametrize("ends", ["evaluated", "evaluation_failed"])
async def test_a_posting_acted_on_first_waits_only_once_the_user_asks_for_its_evaluation(
    api: httpx.AsyncClient,
    settings: Settings,
    run_queued_tasks: RunTasks,
    fake_llm: FakeLlm,
    act: str,
    ends: str,
) -> None:
    await stored(api, DATA)
    screened(settings, DATA)
    one = (await posting(api, DATA))["id"]
    first = "triaged_first"
    if act == "triage":
        await triage(api, one, "interested")
    else:
        # Applying asks for an Evaluation too: this one has it no longer
        started = await api.post(f"/api/job-postings/{one}/applications")
        assert started.status_code == 201, started.text
        assert await standings(api) == {DATA: "evaluation_queued"}
        sql(settings, "DELETE FROM evaluations")
        first = "application_first"  # though it is triaged too

    assert await standings(api) == {DATA: first}
    assert await stats(api) == {**NONE, "active": 1, "screened_in": 1, "acted_on_first": 1}

    # An automatic one still in the queue is skipped as its turn comes
    evaluated_as(settings, DATA, "queued")
    assert await standings(api) == {DATA: first}
    sql(settings, "DELETE FROM evaluations")

    asked = await api.post(f"/api/job-postings/{one}/evaluations")
    assert asked.status_code == 201, asked.text
    assert await standings(api) == {DATA: "evaluation_queued"}
    found = await stats(api)
    assert (found["acted_on_first"], found["waiting_for_evaluation"]) == (0, 1)

    if ends == "evaluation_failed":
        fake_llm.evaluation.respond_with(Failure("refusal", "No."))
    await run_queued_tasks()
    assert await standings(api) == {DATA: ends}
    assert (await stats(api))[ends] == 1


async def test_an_evaluation_running_as_the_user_acts_goes_on(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    await stored(api, DATA)
    screened(settings, DATA)
    evaluated_as(settings, DATA, "running")

    await triage(api, (await posting(api, DATA))["id"], "ignored")

    assert await standings(api) == {DATA: "evaluation_running"}


async def test_a_waiting_evaluation_of_an_earlier_text_is_not_the_one_to_come(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    await stored(api, DATA)
    screened(settings, DATA)
    evaluated_as(settings, DATA, "waiting")
    assert await standings(api) == {DATA: "evaluation_waiting"}

    sql(settings, "UPDATE job_postings SET content_version = content_version + 1")

    assert await standings(api) == {DATA: "evaluation_due"}


async def test_a_deleted_application_leaves_the_posting_triaged_first(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    await stored(api, DATA)
    screened(settings, DATA)
    one = (await posting(api, DATA))["id"]
    application = (await api.post(f"/api/job-postings/{one}/applications")).json()
    sql(settings, "DELETE FROM evaluations")

    deleted = await api.delete(f"/api/applications/{application['id']}")
    assert deleted.status_code == 204, deleted.text

    assert await standings(api) == {DATA: "triaged_first"}


async def test_evaluate_anyway_moves_a_posting_to_screened_in_and_on_to_its_outcome(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_llm: FakeLlm
) -> None:
    fake_llm.decisions.decide_with(screen_out(CHEF))
    fake_llm.evaluation.respond_with(
        NO_DEAL_BREAKERS_JUDGED.model_copy(update={"recommendation": "maybe"})
    )
    await stored(api, CHEF)
    await run_queued_tasks()
    assert await stats(api) == {**NONE, "active": 1, "screened_out": 1}
    assert (await acme(api))["filter"] == "none_screened_in"

    await evaluate_anyway(api, (await posting(api, CHEF))["id"])

    waiting = {**NONE, "active": 1, "screened_in": 1, "waiting_for_evaluation": 1}
    assert await stats(api) == waiting
    company = await acme(api)
    assert (company["filter"], company["evaluating"]) == ("with_matches", True)
    page = await tab(api, "screened_in")
    assert (page["evaluating"], page["items"][0]["standing"]) == (True, "evaluation_queued")

    await run_queued_tasks()
    assert await stats(api) == {**waiting, "waiting_for_evaluation": 0, "evaluated": 1} | {
        "recommended": 1
    }
    page = await tab(api, "screened_in")
    assert (page["evaluating"], page["items"][0]["recommendation"]) == (False, "maybe")


async def test_a_board_with_the_same_slug_on_another_ats_counts_apart(
    api: httpx.AsyncClient,
) -> None:
    await watched(api, "https://jobs.ashbyhq.com/acme")
    await ingested(api, pulled("a"), pulled("b"))
    await ingested(api, pulled("c"), ats="ashby")

    found = (await companies(api, q="acme"))["items"]

    assert {each["ats"]: each["stats"]["active"] for each in found} == {"lever": 2, "ashby": 1}


# The companies, a page at a time


async def test_the_companies_come_a_page_at_a_time_with_the_total(
    api: httpx.AsyncClient,
) -> None:
    for n in range(29):
        await watched(api, f"https://jobs.lever.co/company-{n:02}")

    first = await companies(api, sort="name")
    assert (first["total"], first["page"], first["page_size"]) == (30, 1, 25)
    assert [each["company_name"] for each in first["items"]] == [
        "Acme",
        *(f"Company {n:02}" for n in range(24)),
    ]
    second = await companies(api, sort="name", page=2)
    assert [each["company_name"] for each in second["items"]] == [
        f"Company {n:02}" for n in range(24, 29)
    ]
    # A page past the last gives the last
    assert await companies(api, sort="name", page=9) == second
    assert len((await companies(api, page_size=50))["items"]) == 30
    # Searched and filtered to nothing, there is still a first page
    nothing = await companies(api, q="nowhere", page=3)
    assert (nothing["items"], nothing["total"], nothing["page"]) == ([], 0, 1)


@pytest.mark.parametrize(
    "params",
    [
        {"page": 0},
        {"page_size": 0},
        {"page_size": 101},
        {"sort": "closed"},
        {"filter": "broken"},
        {"q": "a\x00"},
    ],
)
async def test_a_page_that_cannot_be_asked_for_is_refused(
    api: httpx.AsyncClient, params: dict[str, str | int]
) -> None:
    assert (await api.get("/api/watchlist", params=params)).status_code == 422


async def test_the_search_matches_any_part_of_the_name_or_the_slug_across_all_pages(
    api: httpx.AsyncClient,
) -> None:
    for slug in ("globex-robotics", "initech", "100_percent", "1000percent"):
        await watched(api, f"https://jobs.lever.co/{slug}")
    renamed = (await companies(api, q="initech"))["items"][0]
    await api.patch(f"/api/watchlist/{renamed['id']}", json={"company_name": "Umbrella 50%"})

    async def matching(q: str) -> list[str]:
        found = await companies(api, q=q, sort="name", page_size=1)
        assert found["counts"]["all"] == found["counts"]["nothing_active"] == found["total"]
        return await names(api, q=q, sort="name")

    assert await matching("BOT") == ["Globex Robotics"]
    assert await matching("x-rob") == ["Globex Robotics"]  # only the slug has the hyphen
    assert await matching("x rob") == ["Globex Robotics"]  # and only the name the space
    assert await matching(" iniTECH ") == ["Umbrella 50%"]
    # What means something to the database means itself
    assert await matching("%") == ["Umbrella 50%"]
    assert await matching("0_p") == ["100 Percent"]
    assert await matching("\\") == []


async def every_filter(api: httpx.AsyncClient, settings: Settings) -> None:
    """Acme with a posting screened in, and a company in each other filter, or that could be in
    more than one; none has its postings screened yet but by hand."""
    for board in ("out", "unscreened", "closed", "empty", "failing", "slow", "broken"):
        await watched(api, f"https://jobs.lever.co/{board}")
    # Discovery's: one not checked yet, and one rejected whose last pull failed. A Search needs
    # Screening Rules, which withdraw any Screening as they are saved
    found = [result(f"https://jobs.lever.co/{board}") for board in ("unchecked", "a-demo")]
    await filed(api, await a_search(api), *found)
    await stored(api, "in")
    await stored(api, "out", ats_board="out")
    await stored(api, "unscreened", ats_board="unscreened")
    await stored(api, "closed", ats_board="closed")
    await ingested(api, ats_board="closed")  # an empty board closes it
    await stored(api, "failing", ats_board="failing")
    for each, passed in (("in", True), ("out", False), ("failing", True)):
        screened(settings, each, passed=passed)
    await report(api, "failed", ats_board="failing")
    await report(api, "rate_limited", ats_board="slow")  # which says nothing about the board
    for _ in range(7):
        await report(api, "failed", ats_board="broken")
    sql(
        settings,
        "UPDATE watchlist_entries SET last_pull_status = 'unchecked' WHERE ats_board = 'unchecked'",
    )
    sql(
        settings,
        "UPDATE watchlist_entries SET status = 'rejected_by_discovery',"
        " last_pull_status = 'failed' WHERE ats_board = 'a-demo'",
    )


FILTERED = {
    "with_matches": ["Acme"],
    "none_screened_in": ["Out", "Unscreened"],
    "nothing_active": ["Closed", "Empty", "Slow"],
    "needs_attention": ["Broken", "Failing", "Unchecked"],
    "rejected": ["A Demo"],
}


async def test_every_company_is_in_the_first_filter_that_fits_alone(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    await every_filter(api, settings)

    everything = await companies(api)

    assert everything["total"] == 10
    assert everything["counts"] == {
        "all": 10,
        **{name: len(found) for name, found in FILTERED.items()},
    }
    by_filter = {name: await names(api, filter=name, sort="name") for name in FILTERED}
    assert by_filter == FILTERED
    assert {each["company_name"]: each["filter"] for each in everything["items"]} == {
        company: name for name, found in FILTERED.items() for company in found
    }


async def test_the_filters_counts_follow_the_search_and_not_the_filter(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    await every_filter(api, settings)

    found = await companies(api, q="un", filter="needs_attention")

    assert [each["company_name"] for each in found["items"]] == ["Unchecked"]
    assert found["total"] == 1
    assert found["counts"] == {
        "all": 2,
        "with_matches": 0,
        "none_screened_in": 1,
        "nothing_active": 0,
        "needs_attention": 1,
        "rejected": 0,
    }


async def test_the_companies_sort_by_name_or_by_a_count_equal_ones_by_name(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    for board in ("bravo", "charlie", "delta"):
        await watched(api, f"https://jobs.lever.co/{board}")
    await stored(api, "a1", "a2", "a3")
    await stored(api, "b1", "b2", ats_board="bravo")
    await stored(api, "c1", ats_board="charlie")
    for each in ("b1", "b2", "c1"):
        screened(settings, each)
    evaluated_as(settings, "c1", "done", "apply")

    # Unless asked otherwise, those with the most screened in come first
    assert await names(api) == ["Bravo", "Charlie", "Acme", "Delta"]
    assert await names(api, sort="active") == ["Acme", "Bravo", "Charlie", "Delta"]
    assert await names(api, sort="active", order="asc") == ["Delta", "Charlie", "Bravo", "Acme"]
    assert await names(api, sort="recommended") == ["Charlie", "Acme", "Bravo", "Delta"]
    assert await names(api, sort="name") == ["Acme", "Bravo", "Charlie", "Delta"]
    assert await names(api, sort="name", order="desc") == ["Delta", "Charlie", "Bravo", "Acme"]


async def test_the_companies_take_as_many_queries_however_many_there_are(
    api: httpx.AsyncClient, settings: Settings, shared_runtime: Runtime
) -> None:
    asked: list[str] = []
    engine = shared_runtime.sessions.kw["bind"].sync_engine

    def count(_conn: Any, _cursor: Any, statement: str, *_: Any) -> None:
        asked.append(statement)

    async def queries() -> int:
        asked.clear()
        await companies(api)
        return len(asked)

    event.listen(engine, "before_cursor_execute", count)
    try:
        with_one = await queries()
        for board in ("bravo", "charlie", "delta"):
            await watched(api, f"https://jobs.lever.co/{board}")
            await stored(api, board, ats_board=board)
        assert await queries() == with_one > 0
    finally:
        event.remove(engine, "before_cursor_execute", count)


def scans_of(table: str, plan: dict[str, Any]) -> int:
    """How many steps of the query plan read the table."""
    return (plan.get("Relation Name") == table) + sum(
        scans_of(table, step) for step in plan.get("Plans", [])
    )


async def test_where_a_posting_stands_is_worked_out_once_and_not_for_every_stat(
    api: httpx.AsyncClient, shared_runtime: Runtime
) -> None:
    await stored(api, CHEF)
    entry_id = (await acme(api))["id"]
    asked: list[tuple[str, Any]] = []
    engine = shared_runtime.sessions.kw["bind"]

    def note(_conn: Any, _cursor: Any, statement: str, parameters: Any, *_: Any) -> None:
        if "FROM triages" in statement:
            asked.append((statement, parameters))

    event.listen(engine.sync_engine, "before_cursor_execute", note)
    try:
        await companies(api)
        await companies(api, q="acme", sort="name")
        assert (await api.get(f"/api/watchlist/{entry_id}")).status_code == 200
        response = await api.get(f"/api/watchlist/{entry_id}/job-postings")
        assert response.status_code == 200
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", note)

    assert len(asked) == 5  # the page, the search, the company, and its postings' two
    async with engine.connect() as conn:
        for statement, parameters in asked:
            explained = await conn.exec_driver_sql(f"EXPLAIN (FORMAT JSON) {statement}", parameters)
            [found] = explained.scalar_one()
            assert scans_of("triages", found["Plan"]) == 1


async def test_a_removed_company_is_gone_and_one_added_anyway_changes_filter(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    entry = await acme(api)
    sql(settings, "UPDATE watchlist_entries SET status = 'rejected_by_discovery'")
    assert (await acme(api))["filter"] == "rejected"
    await api.post(f"/api/watchlist/{entry['id']}/add-anyway")
    assert (await acme(api))["filter"] == "nothing_active"

    await api.delete(f"/api/watchlist/{entry['id']}")

    assert (await companies(api))["counts"]["all"] == 0
    for path in ("", "/job-postings"):
        assert (await api.get(f"/api/watchlist/{entry['id']}{path}")).status_code == 404


async def test_a_broken_company_pasted_again_stays_listed_for_attention_until_it_is_pulled(
    api: httpx.AsyncClient,
) -> None:
    await stored(api, "one")
    await fail(api, 7)
    broken = await acme(api)
    assert (broken["status"], broken["filter"]) == ("broken", "needs_attention")
    assert broken["stats"] == {**NONE, "closed": 1}

    assert (await paste(api, "https://jobs.lever.co/acme")).status_code == 201
    again = await acme(api)
    assert (again["status"], again["filter"]) == ("active", "needs_attention")

    await stored(api, "one")
    assert (await acme(api))["filter"] == "none_screened_in"


# A company's postings


async def test_the_screened_in_come_best_evaluated_first(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    outcomes: dict[str, tuple[Recommendation, int]] = {
        "skip 9": ("skip", 9),
        "maybe 4": ("maybe", 4),
        "apply 6": ("apply", 6),
        "maybe 7": ("maybe", 7),
        "apply 10": ("apply", 10),
    }
    await stored(api, "due", "failed", *outcomes)
    for each in ("due", "failed", *outcomes):
        screened(settings, each)
    evaluated_as(settings, "failed", "failed")
    for each, (recommendation, score) in outcomes.items():
        evaluated_as(settings, each, "done", recommendation, score)

    page = await tab(api, "screened_in")

    titles = [each["title"] for each in page["items"]]
    assert titles[:5] == ["apply 10", "apply 6", "maybe 7", "maybe 4", "skip 9"]
    assert titles[5:] == ["failed", "due"]  # the newest first
    assert [each["recommendation"] for each in page["items"]][4:] == ["skip", None, None]


async def test_the_screened_out_come_near_misses_first_with_what_they_failed(
    api: httpx.AsyncClient, run_queued_tasks: RunTasks, fake_llm: FakeLlm
) -> None:
    fake_llm.decisions.decide_with(
        by_title(
            {
                "far": {"title": noul(0.1)},
                "near": {"location": noul(0.35)},
                "both": {"title": noul(0.4), "location": noul(0.3)},
            }
        )
    )
    await stored(api, "far", "near", "both", "in")
    await run_queued_tasks()

    page = await tab(api, "screened_out")

    assert [each["title"] for each in page["items"]] == ["near", "both", "far"]
    assert [each["screening_failed"] for each in page["items"]] == [
        [{"question": "location", "score": 0.35, "threshold": 0.4}],
        [
            {"question": "title", "score": 0.4, "threshold": 0.5},
            {"question": "location", "score": 0.3, "threshold": 0.4},
        ],
        [{"question": "title", "score": 0.1, "threshold": 0.5}],
    ]
    # In the order the Screened out list has them
    listed = (await api.get("/api/job-postings", params={"list": "screened-out"})).json()
    assert [each["title"] for each in listed] == ["near", "both", "far"]
    halves = [await tab(api, "screened_out", page=n, page_size=2) for n in (1, 2)]
    assert [each["title"] for half in halves for each in half["items"]] == ["near", "both", "far"]


async def test_an_earlier_evaluation_shows_on_a_closed_posting_but_not_on_a_screened_out_one(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    await stored(api, "out", "early", "late", "apply")
    for each in ("out", "early", "late", "apply"):
        screened(settings, each, passed=False)
    evaluated_as(settings, "out", "done", "apply")
    evaluated_as(settings, "apply", "done", "apply")
    for age, each in ((3, "apply"), (2, "early"), (1, "late")):
        sql(
            settings,
            "UPDATE job_postings SET closed_at = now() - make_interval(days => %s)"
            " WHERE title = %s",
            age,
            each,
        )

    closed = (await tab(api, "closed"))["items"]
    [out] = (await tab(api, "screened_out"))["items"]

    # Best evaluated first, then the latest closed
    assert [(each["title"], each["recommendation"]) for each in closed] == [
        ("apply", "apply"),
        ("late", None),
        ("early", None),
    ]
    assert out["recommendation"] is None


async def test_the_postings_come_50_at_a_time_and_the_title_search_covers_them_all(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    titles = [f"Data Engineer {n:02}" for n in range(60)]
    await stored(api, *titles, "Chef, 100% remote", "Chef de partie")
    for each in titles:
        screened(settings, each)
    screened(settings, "Chef de partie", passed=False)

    first = await tab(api, "screened_in")
    second = await tab(api, "screened_in", page=2)
    assert (len(first["items"]), len(second["items"])) == (50, 10)
    assert {each["title"] for page in (first, second) for each in page["items"]} == set(titles)
    assert (first["total"], first["page_size"], second["page"]) == (60, 50, 2)
    assert first["counts"] == {
        "screened_in": 60,
        "screened_out": 1,
        "waiting_for_screening": 1,
        "closed": 0,
    }

    # The page asks for all it shows at once
    both = await tab(api, "screened_in", page_size=100)
    assert both["items"] == [*first["items"], *second["items"]]

    last = second["items"][-1]["title"]  # not on the first page
    found = await tab(api, "screened_in", q=f" {last.upper()} ")
    assert [each["title"] for each in found["items"]] == [last]
    # Each tab says how many match there, whichever is open
    elsewhere = await tab(api, "screened_in", q="chef")
    assert (elsewhere["items"], elsewhere["total"]) == ([], 0)
    # and the stats are the company's, whatever the search
    assert elsewhere["stats"] == (await stats(api))
    assert elsewhere["counts"] == {
        "screened_in": 0,
        "screened_out": 1,
        "waiting_for_screening": 1,
        "closed": 0,
    }
    exact = await tab(api, "waiting_for_screening", q="100%")
    assert [each["title"] for each in exact["items"]] == ["Chef, 100% remote"]
    assert (await tab(api, "screened_in", q="6%"))["total"] == 0


async def test_the_page_can_ask_for_every_posting_of_the_largest_board(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    await stored(api, DATA)
    with psycopg.connect(settings.database_url) as conn:
        columns = [
            name
            for (name,) in conn.execute(
                "SELECT column_name FROM information_schema.columns"
                " WHERE table_name = 'job_postings' AND is_generated = 'NEVER'"
                " AND column_name NOT IN ('id', 'ats_posting_id')"
            )
        ]
        copied = ", ".join(columns)
        conn.execute(
            f"INSERT INTO job_postings (ats_posting_id, {copied})"
            f" SELECT 'copy ' || n, {copied} FROM job_postings, generate_series(1, 10000) n"
        )

    # 50 more than there were, each time
    found = await tab(api, "waiting_for_screening", page_size=10_050)

    assert (found["total"], len({each["id"] for each in found["items"]})) == (10_001, 10_001)


@pytest.mark.parametrize("path", ["", "/job-postings"])
async def test_a_company_is_read_as_of_one_moment(
    api: httpx.AsyncClient, settings: Settings, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    """What changes while it is read, its removal included, only shows the next time."""
    await stored(api, DATA)
    screened(settings, DATA)
    entry_id = (await acme(api))["id"]

    async def then_changed(*asked: Any) -> WatchlistEntry:
        entry = await entry_or_404(*asked)
        sql(settings, "UPDATE job_postings SET closed_at = now()")
        sql(settings, "UPDATE watchlist_entries SET deleted_at = now()")
        return entry

    monkeypatch.setattr("job_scout.watchlist_view.routes.entry_or_404", then_changed)
    response = await api.get(f"/api/watchlist/{entry_id}{path}")
    assert response.status_code == 200, response.text
    assert response.json()["stats"] == {
        **NONE,
        "active": 1,
        "screened_in": 1,
        "waiting_for_evaluation": 1,
    }
    if path:
        assert [each["title"] for each in response.json()["items"]] == [DATA]
    assert (await api.get(f"/api/watchlist/{entry_id}{path}")).status_code == 404
