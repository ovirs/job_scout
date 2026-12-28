"""Data migrations keep what the user sees of the data already stored."""

import uuid
from datetime import timedelta
from typing import Any

import httpx
import psycopg
import pytest
from board_helpers import board_postings, ingested, pulled
from clipping_helpers import PASTED_TEXT, save_manual_entry
from test_applications import move
from test_costs import called
from test_cover_letter_drafts import delete_draft, generated_application, save_draft
from test_cover_letters import RunTasks, cover_letter
from test_discovery import a_search, filed, leads, result, run_sql
from test_etl_api import ETL, report_adapters
from test_llm_usage import calls
from test_screening_rules import NYC, REMOTE_US, STAFF, location, saved, set_frequency, title
from test_searches import ask_due, search_run
from test_watchlist import paste, watched, watchlist

from job_scout import migrations
from job_scout.config import Settings
from job_scout.llm.fake import FakeLlm
from job_scout.llm_runs import domain as llm_runs
from job_scout.owners import LOCAL_USER_ID


async def an_application_sent_then_its_draft_deleted(
    client: httpx.AsyncClient, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> int:
    """An Application moved to Applied twice, the first letter's draft deleted since."""
    application_id: int = (
        await generated_application(client, fake_llm, run_queued_tasks, "Generated.")
    )["id"]
    first = (await save_draft(client, application_id, "First sent.")).json()["draft"]
    await move(client, application_id, "applied")
    await move(client, application_id, "preparing")
    await delete_draft(client, application_id, first["id"])
    await save_draft(client, application_id, "Second sent.")
    await move(client, application_id, "applied")
    return application_id


def sent_draft_ids(settings: Settings) -> list[int | None]:
    """The draft each move to Applied recorded as sent, before 0014 dropped them."""
    with psycopg.connect(settings.database_url) as conn:
        rows = conn.execute(
            "SELECT sent_draft_id FROM application_state_changes"
            " WHERE state = 'applied' ORDER BY id"
        ).fetchall()
    return [sent_draft_id for (sent_draft_id,) in rows]


async def test_the_sent_cover_letter_is_unchanged_across_dropping_its_stored_pointer(
    client: httpx.AsyncClient, settings: Settings, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    application_id = await an_application_sent_then_its_draft_deleted(
        client, fake_llm, run_queued_tasks
    )
    before = await cover_letter(client, application_id)
    drafts = {d["text"]: d["id"] for d in before["drafts"]}
    assert before["sent"]["draft"]["text"] == "Second sent."

    migrations.downgrade(settings.database_url, "0013")
    first_sent = sent_draft_ids(settings)[0]
    assert sent_draft_ids(settings) == [first_sent, drafts["Second sent."]]
    assert first_sent not in drafts.values()  # deleted since it was sent
    migrations.upgrade(settings.database_url)

    assert await cover_letter(client, application_id) == before


async def test_dropping_the_pointer_is_refused_when_a_stored_sent_letter_differs(
    client: httpx.AsyncClient, settings: Settings, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    application_id = await an_application_sent_then_its_draft_deleted(
        client, fake_llm, run_queued_tasks
    )
    generated = (await cover_letter(client, application_id))["drafts"][-1]["id"]
    migrations.downgrade(settings.database_url, "0013")
    with psycopg.connect(settings.database_url) as conn:
        changed = conn.execute(
            "UPDATE application_state_changes SET sent_draft_id = %s"
            " WHERE id = (SELECT max(id) FROM application_state_changes) RETURNING id",
            [generated],
        ).fetchone()
    assert changed is not None

    with pytest.raises(RuntimeError, match=rf"\[{changed[0]}\]"):
        migrations.upgrade(settings.database_url)


def model_choices(settings: Settings, table: str) -> list[tuple[str | None, ...]]:
    """Each run's requested Provider, model and effort, and the Provider that answered."""
    with psycopg.connect(settings.database_url) as conn:
        rows = conn.execute(
            "SELECT requested_provider, requested_model, requested_effort, provider, model"
            f" FROM {table} ORDER BY id"
        ).fetchall()
    return [tuple(row) for row in rows]


async def test_runs_stored_before_model_choices_are_filled_in_as_anthropic_runs(
    client: httpx.AsyncClient, settings: Settings, run_queued_tasks: RunTasks
) -> None:
    # A Clipping read by the LLM, and an Evaluation that failed before calling it, as
    # there is no Career Profile
    await save_manual_entry(client, run_queued_tasks)
    await run_queued_tasks()
    migrations.downgrade(settings.database_url, "0016")

    migrations.upgrade(settings.database_url)

    opus = "claude-opus-5-5"
    assert model_choices(settings, "clippings") == [("anthropic", opus, None, "anthropic", opus)]
    assert model_choices(settings, "evaluations") == [(None, None, None, None, None)]


async def test_drafts_stored_before_their_provider_and_effort_take_their_generations(
    client: httpx.AsyncClient, settings: Settings, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    high = {"provider": "anthropic", "model": "claude-opus-5-5", "effort": "high"}
    await client.put("/api/settings/defaults", json={"cover_letter": high})
    application_id: int = (
        await generated_application(client, fake_llm, run_queued_tasks, "Generated.")
    )["id"]
    generated = (await cover_letter(client, application_id))["draft"]
    await save_draft(client, application_id, "By hand.")
    await client.post(
        f"/api/applications/{application_id}/cover-letter/drafts/{generated['id']}/restore"
    )
    before = await cover_letter(client, application_id)
    migrations.downgrade(settings.database_url, "0017")

    migrations.upgrade(settings.database_url)

    assert await cover_letter(client, application_id) == before
    assert [(d["provider"], d["effort"]) for d in before["drafts"]] == [
        ("anthropic", "high"),  # restored
        (None, None),  # by hand
        ("anthropic", "high"),
    ]


async def test_an_app_set_up_before_the_search_words_step_takes_its_reading_default_for_it(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    reading = {"provider": "anthropic", "model": "claude-opus-5-5", "effort": "low"}
    saved = await client.put("/api/settings/defaults", json={"extraction": reading})
    assert saved.status_code == 204

    migrations.downgrade(settings.database_url, "0019")
    migrations.upgrade(settings.database_url)

    assert (await client.get("/api/setup")).json() == {"has_provider": True, "has_defaults": True}
    defaults = {
        entry["step"]: entry for entry in (await client.get("/api/settings/defaults")).json()
    }
    assert defaults["location_search_words"]["choice"] == reading
    assert defaults["location_search_words"]["problem"] is None


async def test_screening_rules_saved_before_there_were_searches_make_their_searches(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    # Only the current version makes them: not an earlier one's titles
    await saved(client, [title("Old Title")], [location(REMOTE_US, search_words=["remote"])])
    current = await saved(
        client,
        [title(STAFF), title("Data Engineer"), title("Platform Engineer")],
        [
            location(REMOTE_US, search_words=["remote", "United States"]),
            location(NYC, search_words=["Remote", "New York"]),
        ],
    )
    assert current["number"] == 2
    await set_frequency(client, current["target_titles"][2]["id"], "off")
    before = await client.get("/api/searches")
    assert before.json()  # some Searches to compare

    migrations.downgrade(settings.database_url, "0020")
    migrations.upgrade(settings.database_url)

    after = await client.get("/api/searches")
    assert without_ids(after.json()) == without_ids(before.json())


def without_ids(groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {**group, "searches": [{**s, "id": None} for s in group["searches"]]} for group in groups
    ]


async def test_each_titles_search_switch_becomes_its_frequency(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    # Saved with the switch, before frequencies: the latest version holding a title decides
    first = await saved(client, [title(STAFF), title("Data Engineer"), title("Old Title")])
    staff, data, old = first["target_titles"]
    await saved(client, [staff, data])
    migrations.downgrade(settings.database_url, "0031")
    with psycopg.connect(settings.database_url) as conn:
        conn.execute(
            "UPDATE screening_rules_titles AS t SET search = false"
            " FROM screening_rules_versions AS v"
            " WHERE v.id = t.version_id AND t.target_title_id = %(data)s AND v.number = 2",
            {"data": data["id"]},
        )
        conn.execute(
            "UPDATE screening_rules_titles SET search = false WHERE target_title_id = %(old)s",
            {"old": old["id"]},
        )

    migrations.upgrade(settings.database_url)

    rules = (await client.get("/api/screening-rules")).json()
    assert [(each["title"], each["frequency"]) for each in rules["target_titles"]] == [
        (STAFF, "daily"),  # on searches daily
        ("Data Engineer", "off"),  # off stays off
    ]
    with psycopg.connect(settings.database_url) as conn:
        columns = conn.execute(
            "SELECT column_name FROM information_schema.columns"
            " WHERE table_name = 'screening_rules_titles'"
        ).fetchall()
    assert ("search",) not in columns


async def test_search_runs_recorded_before_count_toward_ending_a_first_run(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    await report_adapters(client, "lever")
    await saved(client, [title(STAFF)], [location(REMOTE_US, search_words=["remote", "US"])])
    (group,) = (await client.get("/api/searches")).json()
    before, after = group["searches"]
    migrations.downgrade(settings.database_url, "0031")
    # Recorded before it was known whether a run's ATS was supported: all were
    with psycopg.connect(settings.database_url) as conn:
        conn.execute(
            "INSERT INTO search_runs (owner_id, run_id, search_id, host, search_provider, kind,"
            " requests, results, companies_added, companies_over_limit, status)"
            " SELECT owner_id, 'before', id, 'jobs.lever.co', 'serper', 'full', 1, 0, 0, 0, 'ok'"
            " FROM searches WHERE id = %(id)s",
            {"id": before["id"]},
        )

    migrations.upgrade(settings.database_url)

    with psycopg.connect(settings.database_url) as conn:
        assert conn.execute("SELECT ats_supported FROM search_runs").fetchall() == [(True,)]
    # So the other Search's success ends the First Run, as it would have before
    response = await client.post(
        "/api/etl/searches/results",
        json={**search_run(after["id"], host="jobs.lever.co"), "results": []},
        headers=ETL,
    )
    assert response.status_code == 200, response.text
    with psycopg.connect(settings.database_url) as conn:
        assert conn.execute("SELECT ats, ended_on IS NOT NULL FROM first_runs").fetchall() == [
            ("lever", True)
        ]


async def test_search_runs_recorded_before_are_full_sweeps_with_no_filter(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    await report_adapters(client, "lever")
    await client.put("/api/settings/search-providers/serper/key", json={"api_key": "a-key"})
    await saved(client, [title(STAFF)], [location(REMOTE_US, search_words=["remote"])])
    (group,) = (await client.get("/api/searches")).json()
    (search,) = group["searches"]
    migrations.downgrade(settings.database_url, "0032")
    with psycopg.connect(settings.database_url) as conn:
        conn.execute(
            "INSERT INTO search_runs (owner_id, run_id, search_id, host, search_provider, kind,"
            " requests, results, companies_added, companies_over_limit, status, ran_at)"
            " SELECT owner_id, 'before', id, 'jobs.lever.co', 'serper', 'full', 1, 0, 0, 0, 'ok',"
            " now() - interval '3 days' FROM searches WHERE id = %(id)s",
            {"id": search["id"]},
        )

    migrations.upgrade(settings.database_url)

    with psycopg.connect(settings.database_url) as conn:
        assert conn.execute("SELECT kind, freshness FROM search_runs").fetchall() == [
            ("full", "none")
        ]
    # So the next run is a Fresh Run, the last Full Sweep being recent enough
    handed = (await ask_due(client)).json()["search_runs"]
    assert [(run["kind"], run["freshness"]) for run in handed] == [("fresh", "past_week")]


def clippings_and_tasks(settings: Settings) -> list[tuple[Any, ...]]:
    """Each Clipping's status and start, with what its task was queued with."""
    with psycopg.connect(settings.database_url) as conn:
        return conn.execute(
            "SELECT c.status, c.queued_at, c.started_at, job.args"
            " FROM clippings AS c, procrastinate_jobs AS job"
        ).fetchall()


async def test_a_reading_waiting_to_be_retried_before_tasks_said_when_they_were_queued_runs_once(
    client: httpx.AsyncClient,
    settings: Settings,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clipping = (await client.post("/api/clippings", json={"pasted_text": PASTED_TEXT})).json()
    migrations.downgrade(settings.database_url, "0026")
    with psycopg.connect(settings.database_url) as conn:
        # Its first attempt failed 90 minutes ago; it was left running until the next one
        conn.execute(
            "UPDATE clippings SET status = 'running', started_at = now() - interval '90 minutes'"
        )
    as_it_was = clippings_and_tasks(settings)
    assert as_it_was[0][-1] == {"run_id": clipping["id"]}

    migrations.upgrade(settings.database_url)
    migrations.downgrade(settings.database_url, "0026")
    assert clippings_and_tasks(settings) == as_it_was
    migrations.upgrade(settings.database_url)

    monkeypatch.setattr(llm_runs, "STUCK_AFTER", timedelta(0))
    waiting = (await client.get(f"/api/clippings/{clipping['id']}")).json()
    assert (waiting["status"], waiting["stuck"]) == ("queued", False)
    assert (await client.post(f"/api/clippings/{clipping['id']}/retry")).status_code == 409
    await run_queued_tasks()
    assert (await client.get(f"/api/clippings/{clipping['id']}")).json()["status"] == "done"
    assert len(fake_llm.manual_entry_extraction.calls) == 1


async def test_a_reading_retried_before_tasks_said_when_they_were_queued_runs_once(
    client: httpx.AsyncClient,
    settings: Settings,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
) -> None:
    clipping = (await client.post("/api/clippings", json={"pasted_text": PASTED_TEXT})).json()
    migrations.downgrade(settings.database_url, "0026")
    with psycopg.connect(settings.database_url) as conn:
        # Retried while its first task still waited: the retry queued a second one
        conn.execute(
            "INSERT INTO procrastinate_jobs (queue_name, task_name, args)"
            " SELECT queue_name, task_name, args FROM procrastinate_jobs"
            " WHERE task_name = 'extract_clipping'"
        )
    as_it_was = clippings_and_tasks(settings)
    assert len(as_it_was) == 2

    migrations.upgrade(settings.database_url)
    migrations.downgrade(settings.database_url, "0026")
    assert clippings_and_tasks(settings) == as_it_was
    migrations.upgrade(settings.database_url)

    # Only the newest task is the run's: the older one leaves it alone
    with psycopg.connect(settings.database_url) as conn:
        conn.execute(
            "UPDATE procrastinate_jobs SET scheduled_at = now() + interval '1 day'"
            " WHERE id = (SELECT max(id) FROM procrastinate_jobs"
            " WHERE task_name = 'extract_clipping')"
        )
    await run_queued_tasks()
    assert fake_llm.manual_entry_extraction.calls == []
    waiting = (await client.get(f"/api/clippings/{clipping['id']}")).json()
    assert waiting["status"] == "queued"
    with psycopg.connect(settings.database_url) as conn:
        conn.execute("UPDATE procrastinate_jobs SET scheduled_at = NULL")
    await run_queued_tasks()
    assert (await client.get(f"/api/clippings/{clipping['id']}")).json()["status"] == "done"
    assert len(fake_llm.manual_entry_extraction.calls) == 1


async def test_a_reading_retried_before_tasks_said_when_they_were_queued_is_recovered(
    client: httpx.AsyncClient,
    settings: Settings,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clipping = (await client.post("/api/clippings", json={"pasted_text": PASTED_TEXT})).json()
    migrations.downgrade(settings.database_url, "0026")
    with psycopg.connect(settings.database_url) as conn:
        # Its older task waits for a later attempt; a worker took the newer one, then died
        conn.execute(
            "INSERT INTO procrastinate_jobs (queue_name, task_name, args, scheduled_at)"
            " SELECT queue_name, task_name, args, now() + interval '20 hours'"
            " FROM procrastinate_jobs WHERE task_name = 'extract_clipping'"
        )
        conn.execute(
            "WITH dead AS (INSERT INTO procrastinate_workers (last_heartbeat)"
            " VALUES (now() - interval '2 hours') RETURNING id)"
            " UPDATE procrastinate_jobs SET status = 'doing', worker_id = (SELECT id FROM dead)"
            " WHERE id = (SELECT max(id) FROM procrastinate_jobs"
            " WHERE task_name = 'extract_clipping')"
        )
    migrations.upgrade(settings.database_url)

    monkeypatch.setattr(llm_runs, "STUCK_AFTER", timedelta(0))
    lost = (await client.get(f"/api/clippings/{clipping['id']}")).json()
    assert (lost["status"], lost["stuck"]) == ("queued", True)
    assert (await client.post(f"/api/clippings/{clipping['id']}/retry")).status_code == 200

    with psycopg.connect(settings.database_url) as conn:
        conn.execute("UPDATE procrastinate_jobs SET scheduled_at = NULL")
    await run_queued_tasks()
    assert (await client.get(f"/api/clippings/{clipping['id']}")).json()["status"] == "done"
    assert len(fake_llm.manual_entry_extraction.calls) == 1


def stored_boards(settings: Settings, table: str) -> list[tuple[Any, ...]]:
    """The board each of the table's rows is stored under, by id."""
    board = "company_slug" if table == "leads" else "ats_board"
    with psycopg.connect(settings.database_url) as conn:
        return conn.execute(f"SELECT id, {board} FROM {table} ORDER BY id").fetchall()


async def test_an_ashby_board_stored_with_capitals_is_found_again_in_either_case(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    await report_adapters(client, "ashby", "smartrecruiters")
    await watched(client, "https://jobs.ashbyhq.com/Solo%20Funds")
    await watched(client, "https://jobs.smartrecruiters.com/AcmeCorp")
    await ingested(client, pulled("open"), pulled("closed"), ats="ashby", ats_board="solo funds")
    await ingested(client, pulled("open"), ats="ashby", ats_board="solo funds")
    entries, postings = await watchlist(client), await board_postings(client)
    assert {entry["ats_board"] for entry in entries} == {"solo funds", "AcmeCorp"}
    migrations.downgrade(settings.database_url, "0036")
    for table in ("watchlist_entries", "job_postings"):
        run_sql(settings, f"UPDATE {table} SET ats_board = 'Solo Funds' WHERE ats = 'ashby'")

    migrations.upgrade(settings.database_url)

    assert await watchlist(client) == entries  # another ATS's board keeps its capitals
    for board in ("Solo%20Funds", "solo%20funds"):
        assert (await paste(client, f"https://jobs.ashbyhq.com/{board}")).status_code == 409
    # Its next pull finds the postings already stored, and stores none a second time
    came_to = await ingested(
        client, pulled("open"), pulled("closed"), ats="ashby", ats_board="solo funds"
    )
    assert (came_to["new"], came_to["unchanged"], came_to["reopened"]) == (0, 2, 1)
    assert {p["id"] for p in (await board_postings(client)).values()} == {
        p["id"] for p in postings.values()
    }


async def test_an_ashby_lead_stored_with_capitals_is_found_again_in_either_case(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    await report_adapters(client, "greenhouse")  # neither Ashby nor SmartRecruiters
    search_id = await a_search(client)
    ashby = "https://jobs.ashbyhq.com/{}/0d0efac3-eac8-4a2d-ac25-f0858fccd7ef"
    other = result("https://jobs.smartrecruiters.com/AcmeCorp/743999-data-engineer")
    await filed(client, search_id, result(ashby.format("EliseAI")), other)
    before = await leads(client)
    migrations.downgrade(settings.database_url, "0036")
    run_sql(settings, "UPDATE leads SET company_slug = 'EliseAI' WHERE ats = 'ashby'")

    migrations.upgrade(settings.database_url)

    for board in ("EliseAI", "eliseai"):
        await filed(client, search_id, result(ashby.format(board)), other)
    assert await leads(client) == before


async def test_a_google_key_saved_before_there_were_tiers_is_on_the_free_one(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    saved_key = await client.put("/api/settings/providers/google/key", json={"api_key": "AIza-0"})
    assert saved_key.status_code == 200
    before = (await client.get("/api/settings/providers")).json()
    migrations.downgrade(settings.database_url, "0042")

    migrations.upgrade(settings.database_url)

    assert (await client.get("/api/settings/providers")).json() == before
    assert [(each["provider"], each["paid_tier"]) for each in before] == [
        ("anthropic", None),
        ("openai", None),
        ("google", False),
    ]


async def test_lowercasing_ashby_boards_is_refused_while_two_watchlist_entries_are_one_board(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    await report_adapters(client, "ashby")
    first = await watched(client, "https://jobs.ashbyhq.com/placeholder")
    unique = await watched(client, "https://jobs.ashbyhq.com/unique")
    second = await watched(client, "https://jobs.ashbyhq.com/perplexity")
    await client.delete(f"/api/watchlist/{second['id']}")  # removed, but still held
    migrations.downgrade(settings.database_url, "0036")
    for entry_id, board in ((first["id"], "Perplexity"), (unique["id"], "Unique")):
        run_sql(
            settings,
            "UPDATE watchlist_entries SET ats_board = %(board)s WHERE id = %(id)s",
            board=board,
            id=entry_id,
        )
    before = stored_boards(settings, "watchlist_entries")

    named = rf"Watchlist entries {first['id']} \(Perplexity\), {second['id']} \(perplexity\)\."
    with pytest.raises(RuntimeError, match=named):
        migrations.upgrade(settings.database_url)

    # Not even the board stored once is changed
    assert stored_boards(settings, "watchlist_entries") == before


async def test_lowercasing_ashby_boards_is_refused_while_two_leads_are_one_posting(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    await report_adapters(client, "greenhouse")
    search_id = await a_search(client)
    posting = "0d0efac3-eac8-4a2d-ac25-f0858fccd7ef"
    for board in ("placeholder", "eliseai"):
        await filed(client, search_id, result(f"https://jobs.ashbyhq.com/{board}/{posting}"))
    migrations.downgrade(settings.database_url, "0036")
    run_sql(settings, "UPDATE leads SET company_slug = 'EliseAI' WHERE company_slug <> 'eliseai'")
    before = stored_boards(settings, "leads")
    (first, _), (second, _) = before

    with pytest.raises(RuntimeError, match=rf"Leads {first} \(EliseAI\), {second} \(eliseai\)\."):
        migrations.upgrade(settings.database_url)

    assert stored_boards(settings, "leads") == before


async def test_lowercasing_ashby_boards_is_refused_while_two_job_postings_are_one_posting(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    await report_adapters(client, "ashby")
    for board in ("placeholder", "cohere"):
        await watched(client, f"https://jobs.ashbyhq.com/{board}")
        await ingested(client, pulled("same"), pulled(board), ats="ashby", ats_board=board)
    migrations.downgrade(settings.database_url, "0036")
    run_sql(settings, "UPDATE job_postings SET ats_board = 'Cohere' WHERE ats_board <> 'cohere'")
    before = stored_boards(settings, "job_postings")

    # Only the posting both boards hold, not the one on each alone
    with pytest.raises(RuntimeError, match=r"twice: Job Postings \d+ \(Cohere\), \d+ \(cohere\)\."):
        migrations.upgrade(settings.database_url)

    assert stored_boards(settings, "job_postings") == before


async def test_past_calls_get_the_only_clipping_that_could_have_made_them(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    ids = {
        name: (await client.post("/api/clippings", json={"pasted_text": PASTED_TEXT})).json()["id"]
        for name in ("alone", "retried", "overlapping", "being read", "another owner's")
    }
    another_owner = uuid.uuid4()
    for name, created_at, queued_at, finished_at in (
        ("alone", "09:00", "09:00", "09:10"),
        # Its first try was at 10:01; the retry put its queued_at off
        ("retried", "10:00", "10:30", "10:40"),
        ("overlapping", "10:20", "10:20", "10:35"),
        ("being read", "12:00", "12:00", None),
        ("another owner's", "09:00", "09:00", "11:00"),
    ):
        run_sql(
            settings,
            "UPDATE clippings SET created_at = %(created_at)s, queued_at = %(queued_at)s,"
            " finished_at = %(finished_at)s, owner_id = %(owner_id)s WHERE id = %(id)s",
            id=ids[name],
            created_at=f"2026-12-01T{created_at}Z",
            queued_at=f"2026-12-01T{queued_at}Z",
            finished_at=None if finished_at is None else f"2026-12-01T{finished_at}Z",
            owner_id=another_owner if name == "another owner's" else LOCAL_USER_ID,
        )
    expected: dict[str, str | None] = {
        "08:59": None,  # before any
        "09:00": "alone",
        "09:10": "alone",
        "09:11": None,  # between two
        "10:01": "retried",
        "10:30": None,  # either of two
        "10:36": "retried",
        "15:00": "being read",
    }
    for at in expected:
        called(settings, f"2026-12-01T{at}Z", 1, step="extraction")
    # Neither a posting's extraction nor another step reads a Clipping
    called(settings, "2026-12-01T09:05Z", 2, step="extraction", job_posting_id=7)
    called(settings, "2026-12-01T09:05Z", 2, step="location_search_words")
    before = calls(settings)

    migrations.downgrade(settings.database_url, "0045")
    assert all("clipping_id" not in call for call in calls(settings))
    migrations.upgrade(settings.database_url)

    after = calls(settings)
    assert [call.pop("clipping_id") for call in after] == [
        *[None if name is None else ids[name] for name in expected.values()],
        None,
        None,
    ]
    for call in before:
        del call["clipping_id"]
    assert after == before  # nothing else changed
