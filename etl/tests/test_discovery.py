"""`discovery`, DAG 1's second task: the ETL runs the Search Runs the webapp says are due, each
Search on one search host through one search provider, asking again until none is, and
submits each run's raw results to the webapp, which files them into the Watchlist and
Leads."""

import asyncio
import itertools
import json
import logging
import time
from collections.abc import AsyncIterator
from typing import Any

import httpx2
import psycopg
import pytest
from conftest import ETL_TOKEN, WEBAPP, Etl
from job_scout.config import Settings
from pydantic import SecretStr

from job_scout_etl import tasks
from job_scout_etl.config import EtlSettings
from job_scout_etl.retries import Answered
from job_scout_etl.search_providers import ATTEMPTS, Brave, SearchFailed
from job_scout_etl.webapp_api import WebappApi

ETL = {"Authorization": f"Bearer {ETL_TOKEN}"}

STAFF = "Staff Software Engineer"
SERPER = "google.serper.dev"
BRAVE = "api.search.brave.com"


# The webapp, set up as the user (and, for what the ETL would report, the ETL) would


async def searches_for(user: httpx2.AsyncClient, *words: str) -> dict[str, int]:
    """Searches for Staff Software Engineer with each search word: their ids, by word."""
    response = await user.post(
        "/api/screening-rules/versions",
        json={
            "target_titles": [{"title": STAFF}],
            "acceptable_locations": [{"location": "remote in US", "search_words": list(words)}],
        },
    )
    assert response.status_code == 201, response.text
    screen = await user.get("/api/searches")
    return {
        search["location_word"]: search["id"]
        for group in screen.json()
        for search in group["searches"]
    }


async def support(user: httpx2.AsyncClient, *ats: str) -> None:
    """Report adapters for `ats`, as an ETL with those adapters would."""
    response = await user.post("/api/etl/adapters", json={"adapters": list(ats)}, headers=ETL)
    assert response.status_code == 200, response.text


async def boards(user: httpx2.AsyncClient) -> list[str]:
    response = await user.get("/api/watchlist")
    return sorted(entry["ats_board"] for entry in response.json())


async def leads(user: httpx2.AsyncClient) -> dict[str, str | None]:
    """The Leads, as their titles by URL."""
    response = await user.get("/api/leads")
    return {lead["url"]: lead["title"] for lead in response.json()}


async def last_runs(user: httpx2.AsyncClient) -> dict[str, tuple[str | None, str | None]]:
    """Each Search's last run, as `(status, error)` by search word."""
    response = await user.get("/api/searches")
    return {
        search["location_word"]: (search["last_run_status"], search["last_run_error"])
        for group in response.json()
        for search in group["searches"]
    }


# The search providers, faked


def query(word: str, host: str) -> str:
    return f'"{STAFF}" "{word}" site:{host}'


def queries(asked: list[tuple[str, int]]) -> list[str]:
    """The queries asked, each once, in order."""
    return list(dict.fromkeys(q for q, _ in asked))


def hit(url: str, title: str | None = None) -> dict[str, Any]:
    return {"url": url, "title": title}


# How a fake provider answers one request out of turn: with this response, or raising this
# error
Scripted = httpx2.Response | httpx2.TransportError


class FakeSearchApi:
    """A search provider's API: each query's ranked results, served a page at a time; a query
    given none finds nothing. A test can make a query's next requests fail, and reads which
    pages of which queries were asked for, and with what key."""

    def __init__(self, etl: Etl, host: str) -> None:
        self.results: dict[str, list[dict[str, Any]]] = {}
        self.scripted: dict[str, list[Scripted]] = {}
        self.asked: list[tuple[str, int]] = []
        self.sent_at: list[float] = []  # when each request came, in seconds on a monotonic clock
        self.keys: list[str] = []
        etl.outside.serve(host, self._handle)

    def finds(self, q: str, *hits: dict[str, Any]) -> None:
        self.results[q] = list(hits)

    def answer_next(self, q: str, *answers: Scripted) -> None:
        """Answer the query's next requests with these, one each, in order, before its results:
        a response, or an error raised."""
        self.scripted.setdefault(q, []).extend(answers)

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        q, page, key = self._read(request)
        self.sent_at.append(time.monotonic())
        self.asked.append((q, page))
        self.keys.append(key)
        if self.scripted.get(q):
            answer = self.scripted[q].pop(0)
            if isinstance(answer, httpx2.TransportError):
                raise answer
            return answer
        return self._answer(request, q, page)

    def _read(self, request: httpx2.Request) -> tuple[str, int, str]:
        raise NotImplementedError

    def _answer(self, request: httpx2.Request, q: str, page: int) -> httpx2.Response:
        raise NotImplementedError


def brave_page(*urls: str, more: bool | None) -> httpx2.Response:
    """One page of Brave's answer, saying whether more results follow (None: not saying)."""
    query: dict[str, Any] = {"original": "q"}
    if more is not None:
        query["more_results_available"] = more
    return httpx2.Response(
        200, json={"query": query, "web": {"results": [{"url": url, "title": "t"} for url in urls]}}
    )


class FakeSerper(FakeSearchApi):
    """Serper's search API: `POST /search` with `q`, `num` and `page` (from 1), answering
    `organic` results with their title and snippet."""

    def __init__(self, etl: Etl) -> None:
        super().__init__(etl, SERPER)
        self.filters: list[str | None] = []  # each request's `tbs`, in order: None for none

    def _read(self, request: httpx2.Request) -> tuple[str, int, str]:
        assert (request.method, request.url.path) == ("POST", "/search")
        body = json.loads(request.content)
        self.filters.append(body.get("tbs"))
        return body["q"], body["page"], request.headers["X-API-KEY"]

    def _answer(self, request: httpx2.Request, q: str, page: int) -> httpx2.Response:
        size = json.loads(request.content)["num"]
        start = (page - 1) * size
        organic = [
            {"title": h["title"] or "", "link": h["url"], "snippet": "never kept", "position": i}
            for i, h in enumerate(self.results.get(q, [])[start : start + size], start=start + 1)
        ]
        return httpx2.Response(200, json={"searchParameters": {"q": q}, "organic": organic})


class FakeBrave(FakeSearchApi):
    """Brave's web search API: `GET /res/v1/web/search` with `q`, `count` and `offset` (the
    page, from 0), answering `web.results` with their title and description."""

    def __init__(self, etl: Etl) -> None:
        super().__init__(etl, BRAVE)

    def _read(self, request: httpx2.Request) -> tuple[str, int, str]:
        assert (request.method, request.url.path) == ("GET", "/res/v1/web/search")
        return (
            request.url.params["q"],
            int(request.url.params["offset"]),
            request.headers["X-Subscription-Token"],
        )

    def _answer(self, request: httpx2.Request, q: str, page: int) -> httpx2.Response:
        count = int(request.url.params["count"])
        everything = self.results.get(q, [])
        found = everything[page * count : (page + 1) * count]
        return httpx2.Response(
            200,
            json={
                "query": {
                    "original": q,
                    "more_results_available": (page + 1) * count < len(everything),
                },
                "web": {
                    "results": [
                        {"title": h["title"] or "A title", "url": h["url"], "description": "x"}
                        for h in found
                    ]
                },
            },
        )


@pytest.fixture
def serper(etl: Etl) -> FakeSerper:
    return FakeSerper(etl)


@pytest.fixture
def brave(etl: Etl) -> FakeBrave:
    return FakeBrave(etl)


async def save_keys(user: httpx2.AsyncClient, **keys: str) -> None:
    """Save each search provider's key in Settings, as the user would."""
    for provider, key in keys.items():
        response = await user.put(
            f"/api/settings/search-providers/{provider}/key", json={"api_key": key}
        )
        assert response.status_code == 200, response.text


async def set_pages(user: httpx2.AsyncClient, provider: str, pages: int) -> None:
    """Set in Settings the most pages a run reads on the search provider, as the user would."""
    response = await user.put(
        f"/api/settings/search-providers/{provider}/pages", json={"pages": pages}
    )
    assert response.status_code == 200, response.text


async def discover(etl: Etl) -> tasks.Discovered:
    return await tasks.discovery(etl.settings, transport=etl.transport)


# Running the Searches


async def test_each_search_runs_on_every_supported_atss_hosts_and_its_results_are_filed(
    etl: Etl, user: httpx2.AsyncClient, serper: FakeSerper
) -> None:
    await support(user, "greenhouse", "lever")
    await searches_for(user, "remote")
    # The second is on an ATS that is not supported, and so not searched: a Lead all the same
    stray = "https://initech.wd5.myworkdayjobs.com/en-US/careers/job/NYC/Staff-SWE_R-100"
    serper.finds(
        query("remote", "job-boards.greenhouse.io"),
        hit("https://job-boards.greenhouse.io/acme/jobs/4000001", "Staff Engineer - Acme"),
        hit(stray, "Staff Software Engineer at Initech"),
    )
    await save_keys(user, serper="serper-key")

    discovered = await discover(etl)

    assert queries(serper.asked) == [
        query("remote", "job-boards.greenhouse.io"),
        query("remote", "boards.greenhouse.io"),
        query("remote", "jobs.lever.co"),
    ]
    assert set(serper.keys) == {"serper-key"}
    assert await boards(user) == ["acme"]
    assert await leads(user) == {stray: "Staff Software Engineer at Initech"}
    assert await last_runs(user) == {"remote": ("ok", None)}
    assert discovered == tasks.Discovered(searches=1, failed=0)


def asked_what_is_due(etl: Etl) -> int:
    """How often the ETL asked the webapp what is due (Endpoint 4)."""
    return sum(
        1
        for request in etl.webapp.requests
        if request.method == "POST" and request.url.path == "/api/etl/searches/due"
    )


async def test_only_what_is_due_is_run_and_the_webapp_is_asked_again_until_nothing_is(
    etl: Etl,
    user: httpx2.AsyncClient,
    serper: FakeSerper,
    brave: FakeBrave,
    webapp_settings: Settings,
) -> None:
    await support(user, "lever")
    await searches_for(user, "remote")
    await save_keys(user, serper="serper-key", brave="brave-key")

    assert await discover(etl) == tasks.Discovered(searches=1, failed=0)
    assert asked_what_is_due(etl) == 2  # what it ran, then that nothing more is due
    assert (queries(serper.asked), queries(brave.asked)) == (
        [query("remote", "jobs.lever.co")],
        [query("remote", "jobs.lever.co")],
    )

    # The same day, nothing is due again
    serper.asked.clear()
    brave.asked.clear()
    assert await discover(etl) == tasks.Discovered(searches=0, failed=0)
    assert serper.asked == brave.asked == []

    # Three days on, Lever is due again through Serper; Brave only weekly
    with psycopg.connect(webapp_settings.database_url) as conn:
        conn.execute("UPDATE search_runs SET ran_at = ran_at - interval '3 days'")
    await discover(etl)
    assert (queries(serper.asked), brave.asked) == ([query("remote", "jobs.lever.co")], [])


async def test_a_run_the_webapp_still_says_is_due_is_not_run_again_the_same_run(
    etl: Etl,
    user: httpx2.AsyncClient,
    serper: FakeSerper,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def lost(*_: object) -> None:
        """A report the webapp never records."""

    await support(user, "lever")
    await searches_for(user, "remote")
    await save_keys(user, serper="serper-key")
    monkeypatch.setattr(WebappApi, "submit_search_results", lost)

    with caplog.at_level(logging.WARNING):
        discovered = await discover(etl)

    assert discovered == tasks.Discovered(searches=1, failed=0)
    assert queries(serper.asked) == [query("remote", "jobs.lever.co")]
    assert asked_what_is_due(etl) == 2
    assert "1 Search Runs are still due after this run" in caplog.text


@pytest.mark.parametrize("reported", [True, False], ids=["none-shipped", "never-reported"])
async def test_with_no_supported_ats_nothing_is_searched_and_no_run_is_recorded(
    etl: Etl, user: httpx2.AsyncClient, serper: FakeSerper, brave: FakeBrave, reported: bool
) -> None:
    if reported:
        await support(user)
    await searches_for(user, "remote", "New York")
    await save_keys(user, serper="serper-key", brave="brave-key")

    discovered = await discover(etl)

    assert etl.outside.requests == []
    assert await last_runs(user) == {"remote": (None, None), "New York": (None, None)}
    assert discovered == tasks.Discovered(searches=0, failed=0)


async def test_an_ats_is_first_searched_on_the_run_that_first_reports_its_adapter(
    etl: Etl,
    user: httpx2.AsyncClient,
    serper: FakeSerper,
    monkeypatch: pytest.MonkeyPatch,
    webapp_settings: Settings,
) -> None:
    async def daily_run(*adapters: str) -> list[str]:
        """The queries of a daily run of an ETL that ships these adapters, a week after the
        last."""
        monkeypatch.setattr(tasks, "ADAPTERS", adapters)
        a_week_passes(webapp_settings)
        serper.asked.clear()
        await tasks.report_adapters(etl.settings, transport=etl.transport)
        await discover(etl)
        return queries(serper.asked)

    await searches_for(user, "remote")
    await save_keys(user, serper="serper-key")
    greenhouse_queries = [
        query("remote", "job-boards.greenhouse.io"),
        query("remote", "boards.greenhouse.io"),
    ]

    assert await daily_run() == []
    assert await daily_run("greenhouse") == greenhouse_queries
    assert await daily_run("greenhouse", "ashby") == [
        *greenhouse_queries,
        query("remote", "jobs.ashbyhq.com"),
    ]


WORKDAY_BOARD = "acme.wd1.myworkdayjobs.com/Careers"


def workday(n: int) -> dict[str, Any]:
    """The nth of many postings on one Workday board."""
    return hit(f"https://{WORKDAY_BOARD}/job/NYC/Engineer_R{n:03}", f"Job {n}")


def greenhouse(n: int) -> dict[str, Any]:
    return hit(f"https://job-boards.greenhouse.io/acme/jobs/{4000000 + n}", f"Greenhouse job {n}")


def posted(etl: Etl, path: str) -> list[dict[str, Any]]:
    return [
        json.loads(request.content) for request in etl.webapp.requests if request.url.path == path
    ]


def submitted(etl: Etl, *, empty: bool = False) -> list[dict[str, Any]]:
    """The Search Runs' results the ETL submitted to the webapp, one body per run, in order;
    those of runs that found nothing only when `empty`."""
    runs = posted(etl, "/api/etl/searches/results")
    return [run for run in runs if empty or run["results"]]


def reported_failed(etl: Etl) -> list[dict[str, Any]]:
    """The Search Runs the ETL reported failed to the webapp, in order."""
    return posted(etl, "/api/etl/searches/failures")


def a_week_passes(settings: Settings) -> None:
    """Every Search Run recorded so far ran a week earlier: whatever the frequencies, each is
    due again."""
    with psycopg.connect(settings.database_url) as conn:
        conn.execute("UPDATE search_runs SET ran_at = ran_at - interval '7 days'")


def recorded(settings: Settings) -> list[tuple[Any, ...]]:
    """The Search Runs the webapp recorded, in order, which no API shows yet: each one's
    host, search provider, requests, results, companies added and status."""
    with psycopg.connect(settings.database_url) as conn:
        return conn.execute(
            "SELECT host, search_provider, requests, results, companies_added, status"
            " FROM search_runs ORDER BY id"
        ).fetchall()


async def test_serper_is_read_up_to_six_pages_of_ten_results(
    etl: Etl, user: httpx2.AsyncClient, serper: FakeSerper
) -> None:
    await support(user, "workday")
    await searches_for(user, "remote", "New York")
    serper.finds(query("remote", "myworkdayjobs.com"), *[workday(n) for n in range(75)])
    serper.finds(query("New York", "myworkdayjobs.com"), *[workday(n) for n in range(100, 113)])
    await save_keys(user, serper="serper-key")

    await discover(etl)

    pages = [page for q, page in serper.asked if q == query("remote", "myworkdayjobs.com")]
    assert pages == [1, 2, 3, 4, 5, 6]
    pages = [page for q, page in serper.asked if q == query("New York", "myworkdayjobs.com")]
    assert pages == [1, 2]  # the second is the last: it holds only 3
    remote, new_york = submitted(etl)
    assert [r["url"] for r in remote["results"]] == [workday(n)["url"] for n in range(60)]
    assert [r["url"] for r in new_york["results"]] == [workday(n)["url"] for n in range(100, 113)]
    assert await boards(user) == [WORKDAY_BOARD]


async def test_an_empty_first_page_from_serper_is_asked_for_again(
    etl: Etl, user: httpx2.AsyncClient, serper: FakeSerper
) -> None:
    await support(user, "greenhouse")
    await searches_for(user, "remote")
    q = query("remote", "job-boards.greenhouse.io")
    serper.finds(q, greenhouse(1))
    serper.answer_next(q, httpx2.Response(200, json={"organic": []}))
    await save_keys(user, serper="serper-key")

    await discover(etl)

    assert [page for asked, page in serper.asked if asked == q] == [1, 1]
    assert await boards(user) == ["acme"]


async def test_each_host_is_one_run_of_urls_and_serper_titles_only_in_ranking_order(
    etl: Etl, user: httpx2.AsyncClient, serper: FakeSerper
) -> None:
    await support(user, "greenhouse", "lever")
    ids = await searches_for(user, "remote")
    serper.finds(query("remote", "job-boards.greenhouse.io"), greenhouse(1), greenhouse(2))
    # The same posting twice in one run: submitted once
    serper.finds(
        query("remote", "jobs.lever.co"), greenhouse(3), greenhouse(1), hit(greenhouse(3)["url"])
    )
    await save_keys(user, serper="serper-key")

    await discover(etl)

    runs = submitted(etl, empty=True)
    assert len({run.pop("run_id") for run in runs}) == 3
    a_run = {"search_id": ids["remote"], "provider": "serper", "kind": "full", "freshness": "none"}
    assert runs == [
        {
            **a_run,
            "host": "job-boards.greenhouse.io",
            "requests": 1,
            "pages": 1,
            "results": [
                {"url": greenhouse(1)["url"], "title": "Greenhouse job 1"},
                {"url": greenhouse(2)["url"], "title": "Greenhouse job 2"},
            ],
        },
        # An empty first page is asked for again: one page, read with two requests
        {**a_run, "host": "boards.greenhouse.io", "requests": 2, "pages": 1, "results": []},
        {
            **a_run,
            "host": "jobs.lever.co",
            "requests": 1,
            "pages": 1,
            "results": [
                {"url": greenhouse(3)["url"], "title": "Greenhouse job 3"},
                {"url": greenhouse(1)["url"], "title": "Greenhouse job 1"},
            ],
        },
    ]


async def test_brave_runs_whenever_it_has_a_key_and_keeps_urls_only(
    etl: Etl, user: httpx2.AsyncClient, serper: FakeSerper, brave: FakeBrave
) -> None:
    await support(user, "workday")
    ids = await searches_for(user, "remote")
    both = workday(1)
    serper.finds(query("remote", "myworkdayjobs.com"), both)
    brave.finds(query("remote", "myworkdayjobs.com"), workday(2), both)
    await save_keys(user, serper="serper-key", brave="brave-key")

    await discover(etl)

    assert queries(brave.asked) == [query("remote", "myworkdayjobs.com")]
    assert set(brave.keys) == {"brave-key"}
    serper_run, brave_run = submitted(etl)
    assert (serper_run["search_id"], serper_run["provider"]) == (ids["remote"], "serper")
    assert brave_run == {
        "run_id": brave_run["run_id"],
        "search_id": ids["remote"],
        "host": "myworkdayjobs.com",
        "provider": "brave",
        "kind": "full",
        "freshness": "none",
        "requests": 1,
        "pages": 1,
        "results": [{"url": workday(2)["url"], "title": None}, {"url": both["url"], "title": None}],
    }
    assert await boards(user) == [WORKDAY_BOARD]
    assert await last_runs(user) == {"remote": ("ok", None)}


async def test_brave_runs_alone_and_is_read_up_to_two_pages_of_twenty_by_default(
    etl: Etl, user: httpx2.AsyncClient, brave: FakeBrave
) -> None:
    await support(user, "workday")
    await searches_for(user, "remote")
    brave.finds(query("remote", "myworkdayjobs.com"), *[workday(n) for n in range(75)])
    await save_keys(user, brave="brave-key")

    await discover(etl)

    pages = [page for q, page in brave.asked if q == query("remote", "myworkdayjobs.com")]
    assert pages == [0, 1]
    (run,) = submitted(etl)
    assert (run["provider"], run["kind"], run["freshness"]) == ("brave", "full", "none")
    assert [r["url"] for r in run["results"]] == [workday(n)["url"] for n in range(40)]
    assert all(r["title"] is None for r in run["results"])


@pytest.mark.parametrize(
    ("provider", "pages", "asked"),
    [("serper", 2, [1, 2]), ("brave", 4, [0, 1, 2, 3])],
)
async def test_a_run_reads_as_many_pages_as_set_for_its_search_provider(
    etl: Etl,
    user: httpx2.AsyncClient,
    serper: FakeSerper,
    brave: FakeBrave,
    provider: str,
    pages: int,
    asked: list[int],
) -> None:
    await support(user, "workday")
    await searches_for(user, "remote")
    fake = serper if provider == "serper" else brave
    fake.finds(query("remote", "myworkdayjobs.com"), *[workday(n) for n in range(200)])
    await save_keys(user, **{provider: f"{provider}-key"})
    await set_pages(user, provider, pages)

    await discover(etl)

    assert [page for _, page in fake.asked] == asked


async def test_a_failed_run_is_reported_and_stops_neither_its_search_nor_the_others(
    etl: Etl, user: httpx2.AsyncClient, serper: FakeSerper, webapp_settings: Settings
) -> None:
    await support(user, "greenhouse", "ashby", "lever")
    ids = await searches_for(user, "remote", "New York")
    serper.finds(query("remote", "job-boards.greenhouse.io"), greenhouse(1))
    serper.answer_next(
        query("remote", "jobs.ashbyhq.com"),
        httpx2.Response(400, json={"message": "Not enough credits", "statusCode": 400}),
    )
    serper.finds(
        query("remote", "jobs.lever.co"),
        hit("https://jobs.lever.co/initech/0b4f6d3e-1111-2222-3333-444455556666"),
    )
    await save_keys(user, serper="serper-key")

    discovered = await discover(etl)

    runs = await last_runs(user)
    assert runs["New York"] == ("ok", None)
    status, error = runs["remote"]
    assert status == "failed"
    assert error is not None
    assert error.startswith("Serper answered 400: ")
    assert "Not enough credits" in error
    assert error.endswith("(on jobs.ashbyhq.com)")
    assert "serper-key" not in error
    # The Search still ran on the other hosts, the one after the failure included
    hosts = [
        "job-boards.greenhouse.io",
        "boards.greenhouse.io",
        "jobs.ashbyhq.com",
        "jobs.lever.co",
    ]
    assert queries(serper.asked) == [
        query(word, host) for word in ("remote", "New York") for host in hosts
    ]
    assert await boards(user) == ["acme", "initech"]
    (failure,) = reported_failed(etl)
    assert (failure["search_id"], failure["host"]) == (ids["remote"], "jobs.ashbyhq.com")
    assert recorded(webapp_settings) == [
        ("job-boards.greenhouse.io", "serper", 1, 1, 1, "ok"),
        ("boards.greenhouse.io", "serper", 2, 0, 0, "ok"),
        ("jobs.ashbyhq.com", "serper", 1, None, 0, "failed"),
        ("jobs.lever.co", "serper", 1, 1, 1, "ok"),
        *((host, "serper", 2, 0, 0, "ok") for host in hosts),
    ]
    assert discovered == tasks.Discovered(searches=2, failed=1)


async def test_a_search_that_failed_on_one_provider_only_is_shown_failed(
    etl: Etl, user: httpx2.AsyncClient, serper: FakeSerper, brave: FakeBrave
) -> None:
    await support(user, "greenhouse", "workday")
    await searches_for(user, "remote")
    serper.answer_next(
        query("remote", "job-boards.greenhouse.io"), httpx2.Response(403, text="bad key")
    )
    brave.finds(query("remote", "myworkdayjobs.com"), workday(1))
    await save_keys(user, serper="serper-key", brave="brave-key")

    await discover(etl)

    # Brave's results are filed, and Serper's failure, though it came first, is shown
    assert [run["provider"] for run in submitted(etl)] == ["brave"]
    assert await boards(user) == [WORKDAY_BOARD]
    assert await last_runs(user) == {
        "remote": ("failed", "Serper answered 403: bad key (on job-boards.greenhouse.io)")
    }


@pytest.mark.parametrize(
    "failure",
    [
        httpx2.Response(429, json={"message": "Too many requests"}),
        httpx2.Response(503, text="Service Unavailable"),
        httpx2.ConnectError("Connection refused"),
        httpx2.ReadTimeout("Timed out"),
    ],
    ids=["429", "503", "connection-refused", "timeout"],
)
async def test_a_query_the_provider_could_not_answer_is_retried(
    etl: Etl, user: httpx2.AsyncClient, serper: FakeSerper, failure: Scripted
) -> None:
    await support(user, "greenhouse")
    await searches_for(user, "remote")
    q = query("remote", "job-boards.greenhouse.io")
    serper.finds(q, greenhouse(1))
    serper.answer_next(q, failure, failure)

    await save_keys(user, serper="serper-key")
    await discover(etl)

    assert [page for asked, page in serper.asked if asked == q] == [1, 1, 1]
    assert await boards(user) == ["acme"]
    assert await last_runs(user) == {"remote": ("ok", None)}
    # Every attempt the provider answered counts, whatever it answered
    unanswered = isinstance(failure, httpx2.TransportError)
    assert submitted(etl)[0]["requests"] == (1 if unanswered else 3)


async def test_a_provider_still_unreachable_after_its_last_attempt_fails_the_search(
    etl: Etl, user: httpx2.AsyncClient, serper: FakeSerper
) -> None:
    await support(user, "greenhouse")
    await searches_for(user, "remote")
    q = query("remote", "job-boards.greenhouse.io")
    serper.answer_next(q, *[httpx2.ConnectError("Connection refused")] * 3)

    await save_keys(user, serper="serper-key")
    discovered = await discover(etl)

    assert [page for asked, page in serper.asked if asked == q] == [1, 1, 1]
    assert await last_runs(user) == {
        "remote": (
            "failed",
            "Serper could not be reached: ConnectError (on job-boards.greenhouse.io)",
        )
    }
    assert reported_failed(etl)[0]["requests"] == 0
    assert discovered == tasks.Discovered(searches=1, failed=1)


class BrokenOff(httpx2.AsyncByteStream):
    """An answer's body that stops coming after its start."""

    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield b'{"web": '
        raise httpx2.ReadTimeout("Timed out")


async def test_an_answer_that_breaks_off_counts_as_a_request_and_is_retried(
    etl: Etl, user: httpx2.AsyncClient, brave: FakeBrave
) -> None:
    await support(user, "workday")
    await searches_for(user, "remote")
    q = query("remote", "myworkdayjobs.com")
    brave.answer_next(q, httpx2.Response(200, stream=BrokenOff()))
    brave.finds(q, workday(1))
    await save_keys(user, brave="brave-key")

    await discover(etl)

    (run,) = submitted(etl)
    assert run["requests"] == 2
    assert await last_runs(user) == {"remote": ("ok", None)}


async def test_what_brave_found_before_a_page_failed_is_filed(
    etl: Etl, user: httpx2.AsyncClient, brave: FakeBrave, webapp_settings: Settings
) -> None:
    await support(user, "workday")
    await searches_for(user, "remote")
    brave.answer_next(
        query("remote", "myworkdayjobs.com"),
        brave_page(workday(1)["url"], more=True),
        httpx2.Response(403, text="No credit"),
    )
    await save_keys(user, brave="brave-key")

    await discover(etl)

    assert await boards(user) == [WORKDAY_BOARD]
    assert recorded(webapp_settings) == [("myworkdayjobs.com", "brave", 2, 1, 1, "failed")]
    assert await last_runs(user) == {
        "remote": ("failed", "Brave answered 403: No credit (on myworkdayjobs.com)")
    }


@pytest.mark.parametrize(
    "path", ["/api/etl/searches/results", "/api/etl/searches/failures"], ids=["results", "failure"]
)
async def test_a_report_whose_answer_was_lost_is_sent_again_and_counted_once(
    etl: Etl,
    user: httpx2.AsyncClient,
    serper: FakeSerper,
    webapp_settings: Settings,
    path: str,
) -> None:
    await support(user, "workday")
    await searches_for(user, "remote")
    q = query("remote", "myworkdayjobs.com")
    if path.endswith("results"):
        serper.finds(q, workday(1))
    else:
        serper.answer_next(q, httpx2.Response(403, text="bad key"))
    await save_keys(user, serper="serper-key")
    etl.webapp.fail_next(httpx2.ReadTimeout("The answer was lost"), path=path)

    await discover(etl)

    first, again = posted(etl, path)
    assert first == again
    (run,) = recorded(webapp_settings)
    failed = path.endswith("failures")
    assert run == (
        ("myworkdayjobs.com", "serper", 1, None, 0, "failed")
        if failed
        else ("myworkdayjobs.com", "serper", 1, 1, 1, "ok")
    )


async def test_with_no_key_nothing_is_searched_and_no_search_is_reported_failed(
    etl: Etl, user: httpx2.AsyncClient
) -> None:
    await support(user, "greenhouse")
    await searches_for(user, "remote", "New York")

    discovered = await discover(etl)

    assert etl.outside.requests == []
    assert await last_runs(user) == {"remote": (None, None), "New York": (None, None)}
    assert discovered == tasks.Discovered(searches=0, failed=0)


async def test_a_key_left_in_the_environment_is_ignored(
    etl: Etl, user: httpx2.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    await support(user, "greenhouse")
    await searches_for(user, "remote")
    monkeypatch.setenv("SERPER_API_KEY", "left-in-the-environment")
    monkeypatch.setenv("BRAVE_API_KEY", "left-in-the-environment")
    settings = EtlSettings(job_scout_api_url=WEBAPP, etl_service_token=SecretStr(ETL_TOKEN))

    await tasks.discovery(settings, transport=etl.transport)

    assert etl.outside.requests == []


async def test_a_key_replaced_or_removed_in_settings_applies_from_the_next_run(
    etl: Etl,
    user: httpx2.AsyncClient,
    serper: FakeSerper,
    brave: FakeBrave,
    webapp_settings: Settings,
) -> None:
    await support(user, "greenhouse")
    await searches_for(user, "remote")
    await save_keys(user, serper="serper-key", brave="brave-key")
    await discover(etl)
    a_week_passes(webapp_settings)
    await save_keys(user, serper="another-serper-key")
    await user.delete("/api/settings/search-providers/brave/key")
    serper.keys.clear()
    brave.keys.clear()

    await discover(etl)

    assert set(serper.keys) == {"another-serper-key"}
    assert brave.keys == []


async def test_the_keys_stay_out_of_the_logs_and_the_tasks_result(
    etl: Etl,
    user: httpx2.AsyncClient,
    serper: FakeSerper,
    brave: FakeBrave,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await support(user, "greenhouse")
    await searches_for(user, "remote")
    await save_keys(user, serper="serper-key", brave="brave-key")
    serper.answer_next(
        query("remote", "job-boards.greenhouse.io"), httpx2.Response(403, text="No: serper-key")
    )

    with caplog.at_level(logging.DEBUG):
        discovered = await discover(etl)

    assert set(serper.keys + brave.keys) == {"serper-key", "brave-key"}
    # What the task returns is its XCom
    for seen in (caplog.text, repr(discovered), str(await last_runs(user))):
        assert "serper-key" not in seen
        assert "brave-key" not in seen


async def test_with_no_searches_nothing_is_searched(
    etl: Etl, user: httpx2.AsyncClient, serper: FakeSerper
) -> None:
    await support(user, "greenhouse")
    await save_keys(user, serper="serper-key")
    discovered = await discover(etl)

    assert serper.asked == []
    assert discovered == tasks.Discovered(searches=0, failed=0)


async def test_a_double_quote_in_a_search_term_is_left_out_of_its_query(
    etl: Etl, user: httpx2.AsyncClient, serper: FakeSerper
) -> None:
    await support(user, "greenhouse")
    await searches_for(user, 'New "York"')

    await save_keys(user, serper="serper-key")
    await discover(etl)

    assert queries(serper.asked)[0] == f'"{STAFF}" "New York" site:job-boards.greenhouse.io'


async def test_brave_reads_on_past_a_short_page_while_it_says_more_results_follow(
    etl: Etl, user: httpx2.AsyncClient, brave: FakeBrave
) -> None:
    await support(user, "workday", "icims", "workable")
    await searches_for(user, "remote")
    q = query("remote", "myworkdayjobs.com")
    brave.answer_next(
        q,
        brave_page(workday(1)["url"], more=True),
        brave_page(workday(2)["url"], workday(3)["url"], more=True),
        brave_page(workday(4)["url"], more=True),  # the third page is the last read
    )
    short = query("remote", "icims.com")
    brave.answer_next(short, brave_page(workday(5)["url"], more=False))
    unsaid = query("remote", "apply.workable.com")
    brave.answer_next(unsaid, brave_page(workday(6)["url"], more=None))

    await save_keys(user, brave="brave-key")
    await set_pages(user, "brave", 3)
    await discover(etl)

    assert [page for asked, page in brave.asked if asked == q] == [0, 1, 2]
    assert [page for asked, page in brave.asked if asked == short] == [0]
    assert [page for asked, page in brave.asked if asked == unsaid] == [0]
    found = [[r["url"] for r in run["results"]] for run in submitted(etl)]
    assert found == [
        [workday(n)["url"] for n in range(1, 5)],
        [workday(5)["url"]],
        [workday(6)["url"]],
    ]
    assert [run["requests"] for run in submitted(etl)] == [3, 1, 1]


async def test_brave_requests_are_spaced_apart_even_after_a_retry(
    etl: Etl, user: httpx2.AsyncClient, brave: FakeBrave
) -> None:
    await support(user, "greenhouse")
    await searches_for(user, "remote")
    q = query("remote", "job-boards.greenhouse.io")
    # A full first page, so the second is asked for; the first attempt at it is limited
    brave.finds(q, *[greenhouse(n) for n in range(25)])
    brave.answer_next(q, httpx2.Response(429, json={"error": "rate limited"}))
    interval = 0.2
    etl.settings = etl.settings.model_copy(
        update={"brave_request_interval_seconds": interval, "search_retry_wait_seconds": 0.3}
    )

    await save_keys(user, brave="brave-key")
    await discover(etl)

    limited, retried, second_page = brave.sent_at[:3]
    assert retried - limited >= 0.3
    assert second_page - retried >= interval
    gaps = [later - earlier for earlier, later in itertools.pairwise(brave.sent_at)]
    assert min(gaps) >= interval


@pytest.mark.parametrize(
    ("provider", "malformed"),
    [
        ("serper", {"organic": [None]}),
        ("serper", {"organic": "not a list"}),
        ("serper", {"organic": [{"link": 12, "title": "x"}]}),
        ("brave", {"web": {"results": "not a list"}}),
        ("brave", {"web": {"results": [None]}}),
        ("brave", {"web": "not an object"}),
        ("brave", {"query": "not an object", "web": {"results": []}}),
        ("brave", {"query": {"more_results_available": "yes"}, "web": {"results": []}}),
    ],
)
async def test_an_answer_of_an_unknown_shape_fails_only_its_search(
    etl: Etl,
    user: httpx2.AsyncClient,
    serper: FakeSerper,
    brave: FakeBrave,
    provider: str,
    malformed: dict[str, Any],
) -> None:
    await support(user, "greenhouse")
    await searches_for(user, "remote", "New York")
    fake = serper if provider == "serper" else brave
    fake.answer_next(
        query("remote", "job-boards.greenhouse.io"), httpx2.Response(200, json=malformed)
    )
    fake.finds(query("New York", "job-boards.greenhouse.io"), greenhouse(1))

    await save_keys(user, **{provider: "a-key"})
    discovered = await discover(etl)

    runs = await last_runs(user)
    label = provider.capitalize()
    assert runs["remote"] == (
        "failed",
        f"{label} answered with JSON of an unknown shape (on job-boards.greenhouse.io)",
    )
    assert runs["New York"] == ("ok", None)
    assert await boards(user) == ["acme"]
    assert discovered == tasks.Discovered(searches=2, failed=1)


@pytest.mark.parametrize("provider", ["serper", "brave"])
async def test_a_key_a_provider_echoes_in_its_error_is_kept_out_of_the_report_and_log(
    etl: Etl,
    user: httpx2.AsyncClient,
    serper: FakeSerper,
    brave: FakeBrave,
    provider: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await support(user, "greenhouse")
    await searches_for(user, "remote")
    key = "sk-live-0123456789abcdef"
    fake = serper if provider == "serper" else brave
    fake.answer_next(
        query("remote", "job-boards.greenhouse.io"),
        httpx2.Response(403, text=f"Invalid API key {key}: check your key {key}"),
    )

    with caplog.at_level(logging.WARNING):
        await save_keys(user, **{provider: key})
        await discover(etl)

    label = provider.capitalize()
    assert await last_runs(user) == {
        "remote": (
            "failed",
            f"{label} answered 403: Invalid API key [key]: check your key [key]"
            " (on job-boards.greenhouse.io)",
        )
    }
    assert key not in caplog.text
    assert "[key]" in caplog.text


@pytest.mark.parametrize("provider", ["serper", "brave"])
async def test_an_answer_that_cannot_be_decoded_fails_only_its_search(
    etl: Etl,
    user: httpx2.AsyncClient,
    serper: FakeSerper,
    brave: FakeBrave,
    provider: str,
) -> None:
    await support(user, "greenhouse")
    await searches_for(user, "remote", "New York")
    fake = serper if provider == "serper" else brave
    fake.answer_next(
        query("remote", "job-boards.greenhouse.io"),
        # Said to be gzipped, but not
        httpx2.Response(200, headers={"Content-Encoding": "gzip"}, stream=httpx2.ByteStream(b"{}")),
    )
    fake.finds(query("New York", "job-boards.greenhouse.io"), greenhouse(1))

    await save_keys(user, **{provider: "a-key"})
    discovered = await discover(etl)

    runs = await last_runs(user)
    label = provider.capitalize()
    assert runs["remote"] == (
        "failed",
        f"{label}'s answer could not be read: DecodingError (on job-boards.greenhouse.io)",
    )
    assert reported_failed(etl)[0]["requests"] == 1
    assert runs["New York"] == ("ok", None)
    assert await boards(user) == ["acme"]
    assert discovered == tasks.Discovered(searches=2, failed=1)


# Characters that cannot be stored, which JSON can escape: half of a surrogate pair, as when a
# title is cut in the middle of an emoji, and NUL
UNSTORABLE = pytest.mark.parametrize("character", ["\ud83d", "\x00"], ids=["surrogate", "nul"])


def as_json(answer: dict[str, Any]) -> httpx2.Response:
    """A provider's answer as raw JSON, which can escape half a surrogate pair."""
    return httpx2.Response(200, content=json.dumps(answer).encode())


def serper_page(*hits: dict[str, Any]) -> httpx2.Response:
    return as_json({"organic": [{"title": h["title"], "link": h["url"]} for h in hits]})


@UNSTORABLE
async def test_a_title_is_submitted_without_the_characters_that_cannot_be_stored(
    etl: Etl, user: httpx2.AsyncClient, serper: FakeSerper, character: str
) -> None:
    await support(user, "workday")
    await searches_for(user, "remote", "New York")
    urls = [workday(n)["url"] for n in range(5)]
    serper.answer_next(
        query("remote", "myworkdayjobs.com"),
        serper_page(
            hit(urls[0], f"Staff{character} Engineer {character}"),
            hit(urls[1], character),
            hit(urls[2], f" {character} {character}"),
            hit(urls[3], "Développeur 🚀  – 東京"),
            hit(urls[4], f"{character}🚀 Engineer"),
        ),
    )
    serper.finds(query("New York", "myworkdayjobs.com"), workday(5))

    await save_keys(user, serper="serper-key")
    discovered = await discover(etl)

    remote, new_york = submitted(etl)
    assert remote["results"] == [
        {"url": urls[0], "title": "Staff Engineer"},
        {"url": urls[1], "title": None},
        {"url": urls[2], "title": None},
        {"url": urls[3], "title": "Développeur 🚀  – 東京"},
        {"url": urls[4], "title": "🚀 Engineer"},
    ]
    assert new_york["results"] == [workday(5)]
    assert await boards(user) == [WORKDAY_BOARD]
    assert await last_runs(user) == {"remote": ("ok", None), "New York": ("ok", None)}
    assert discovered == tasks.Discovered(searches=2, failed=0)


@UNSTORABLE
@pytest.mark.parametrize("provider", ["serper", "brave"])
async def test_a_result_whose_link_cannot_be_stored_is_left_out_and_logged(
    etl: Etl,
    user: httpx2.AsyncClient,
    serper: FakeSerper,
    brave: FakeBrave,
    provider: str,
    character: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await support(user, "workday")
    await searches_for(user, "remote", "New York")
    accented = "https://acme.wd1.myworkdayjobs.com/Careers/job/Zürich/🚀_R9"
    urls = [
        workday(1)["url"],
        f"{workday(2)['url']}{character}",
        accented,
        f"{character}{workday(3)['url']}",
        workday(4)["url"],
    ]
    q = query("remote", "myworkdayjobs.com")
    if provider == "serper":
        serper.answer_next(q, serper_page(*[hit(url, "Job") for url in urls]))
        serper.finds(query("New York", "myworkdayjobs.com"), workday(5))
    else:
        results = [{"url": url, "title": f"Job {character}"} for url in urls]
        brave.answer_next(q, as_json({"web": {"results": results}}))
        brave.finds(query("New York", "myworkdayjobs.com"), workday(5))

    with caplog.at_level(logging.WARNING):
        await save_keys(user, **{provider: "a-key"})
        discovered = await discover(etl)

    remote, new_york = submitted(etl)
    title = "Job" if provider == "serper" else None
    assert remote["results"] == [
        {"url": url, "title": title} for url in (workday(1)["url"], accented, workday(4)["url"])
    ]
    assert [r["url"] for r in new_york["results"]] == [workday(5)["url"]]
    assert (
        f"Left out 2 of 5 results from {provider} on myworkdayjobs.com:"
        " their links hold characters that cannot be stored" in caplog.text
    )
    assert await last_runs(user) == {"remote": ("ok", None), "New York": ("ok", None)}
    assert discovered == tasks.Discovered(searches=2, failed=0)


# Google's redirect links, which Serper may give instead of a result's own


def goto(token: str) -> str:
    """A result's link as Serper may give it: a Google redirect, which does not say where it
    leads."""
    return f"https://www.google.com/goto?url={token}&gsessionid=abc"


def leads_to(url: str) -> httpx2.Response:
    return httpx2.Response(302, headers={"Location": url}, text="<HTML>302 Moved</HTML>")


class FakeGoogle:
    """Google's redirects: each link's answer, by its token. A link given none is answered
    400, as Google answers one it did not make."""

    def __init__(self, etl: Etl) -> None:
        self.answers: dict[str, list[Scripted]] = {}
        self.asked: list[str] = []
        self.under_way = 0
        self.most_under_way = 0
        etl.outside.serve("www.google.com", self._handle)

    def answer(self, token: str, *answers: Scripted) -> None:
        """Answer the link's requests with these, in order, and any later one with the last."""
        self.answers[token] = list(answers)

    async def _handle(self, request: httpx2.Request) -> httpx2.Response:
        assert (request.method, request.url.path) == ("GET", "/goto")
        self.under_way += 1
        self.most_under_way = max(self.most_under_way, self.under_way)
        await asyncio.sleep(0.01)
        self.under_way -= 1
        token = request.url.params.get("url", "")
        self.asked.append(token)
        answers = self.answers.get(token, [httpx2.Response(400, text="Bad Request")])
        answer = answers.pop(0) if len(answers) > 1 else answers[0]
        if isinstance(answer, httpx2.TransportError):
            raise answer
        return answer


@pytest.fixture
def google(etl: Etl) -> FakeGoogle:
    return FakeGoogle(etl)


async def test_google_redirects_are_replaced_with_the_links_they_lead_to(
    etl: Etl, user: httpx2.AsyncClient, serper: FakeSerper, google: FakeGoogle
) -> None:
    await support(user, "workday")
    await searches_for(user, "remote")
    # Two results appear both ways: Job 1 by its own link and then as a redirect, Job 2 as a
    # redirect and then by its own link
    google.answer("two", leads_to(workday(2)["url"]))
    google.answer("one", leads_to(workday(1)["url"]))
    google.answer("four", leads_to(workday(4)["url"]))
    serper.finds(
        query("remote", "myworkdayjobs.com"),
        workday(1),
        hit(goto("two"), "Two"),
        workday(3),
        hit(goto("one"), "One again"),
        hit(goto("four"), "Four"),
        workday(2),
    )

    await save_keys(user, serper="serper-key")
    await discover(etl)

    (run,) = submitted(etl)
    assert run["results"] == [
        {"url": workday(1)["url"], "title": "Job 1"},
        {"url": workday(2)["url"], "title": "Two"},
        {"url": workday(3)["url"], "title": "Job 3"},
        {"url": workday(4)["url"], "title": "Four"},
    ]
    assert sorted(google.asked) == ["four", "one", "two"]
    # The pages the links lead to are never fetched
    assert {request.url.host for request in etl.outside.requests} == {SERPER, "www.google.com"}
    assert await last_runs(user) == {"remote": ("ok", None)}


@pytest.mark.parametrize(
    ("answer", "why"),
    [
        (httpx2.Response(400, text="Bad Request"), "Google answered 400"),
        (httpx2.Response(503, text="Unavailable"), "Google answered 503"),
        (httpx2.Response(200, text="<html>Click here</html>"), "Google answered 200"),
        (httpx2.ReadTimeout("Timed out"), "Google could not be reached: ReadTimeout"),
        (httpx2.Response(302), "Google did not give the real link"),
        (leads_to("https://[acme"), "Google did not give the real link"),
        (leads_to("https://acme.com:bad/jobs/1"), "Google did not give the real link"),
        (leads_to("/goto?url=again"), "Google did not give the real link"),
        # What Google answers when it takes the ETL for a robot
        (
            leads_to("https://www.google.com/sorry/index?continue=x"),
            "Google did not give the real link",
        ),
    ],
    ids=[
        "400",
        "503",
        "no-redirect",
        "timeout",
        "no-location",
        "malformed-location",
        "malformed-port",
        "relative-location",
        "robot-check",
    ],
)
async def test_a_redirect_that_does_not_resolve_is_left_out_and_logged(
    etl: Etl,
    user: httpx2.AsyncClient,
    serper: FakeSerper,
    google: FakeGoogle,
    answer: Scripted,
    why: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await support(user, "workday")
    await searches_for(user, "remote")
    google.answer("bad", answer)
    google.answer("good", leads_to(workday(2)["url"]))
    serper.finds(
        query("remote", "myworkdayjobs.com"),
        hit(goto("bad"), "Bad"),
        workday(1),
        hit(goto("good"), "Good"),
    )

    with caplog.at_level(logging.WARNING):
        await save_keys(user, serper="serper-key")
        discovered = await discover(etl)

    (run,) = submitted(etl)
    assert [r["url"] for r in run["results"]] == [workday(1)["url"], workday(2)["url"]]
    assert (
        f"Left out 1 of 2 Google redirects from Serper on myworkdayjobs.com: {why} (1)"
        in caplog.text
    )
    assert await last_runs(user) == {"remote": ("ok", None)}
    assert discovered == tasks.Discovered(searches=1, failed=0)


@pytest.mark.parametrize(
    "malformed",
    [
        "https://www.google.com/goto",
        "https://www.google.com/goto?url=",
        "https://www.google.com/goto?url=not-one-google-made",
        "https://www.google.com/goto?url=a\x00b",
    ],
    ids=["no-query", "empty", "unknown", "unparseable"],
)
async def test_a_malformed_redirect_is_left_out_and_a_malformed_real_link_changes_nothing(
    etl: Etl,
    user: httpx2.AsyncClient,
    serper: FakeSerper,
    google: FakeGoogle,
    malformed: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await support(user, "workday")
    await searches_for(user, "remote")
    google.answer("good", leads_to(workday(2)["url"]))
    serper.finds(
        query("remote", "myworkdayjobs.com"),
        hit(malformed),
        hit("https://[acme"),
        hit(goto("good")),
    )

    with caplog.at_level(logging.WARNING):
        await save_keys(user, serper="serper-key")
        await discover(etl)

    # What is not a redirect is the webapp's to judge: it drops the malformed link
    (run,) = submitted(etl)
    assert [r["url"] for r in run["results"]] == ["https://[acme", workday(2)["url"]]
    assert await boards(user) == [WORKDAY_BOARD]
    assert "Left out 1 of 2 Google redirects" in caplog.text
    assert await last_runs(user) == {"remote": ("ok", None)}


async def test_a_redirect_that_cannot_be_encoded_is_left_out(
    etl: Etl,
    user: httpx2.AsyncClient,
    serper: FakeSerper,
    google: FakeGoogle,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await support(user, "workday")
    await searches_for(user, "remote")
    google.answer("good", leads_to(workday(1)["url"]))
    # Half of a surrogate pair, which JSON can escape but no URL can hold
    links = [goto("half\ud800"), goto("good")]
    body = json.dumps({"organic": [{"title": "Job", "link": link} for link in links]})
    serper.answer_next(
        query("remote", "myworkdayjobs.com"), httpx2.Response(200, content=body.encode())
    )

    with caplog.at_level(logging.WARNING):
        await save_keys(user, serper="serper-key")
        await discover(etl)

    (run,) = submitted(etl)
    assert [r["url"] for r in run["results"]] == [workday(1)["url"]]
    assert "Left out 1 of 2 Google redirects" in caplog.text
    assert "malformed link (1)" in caplog.text
    assert await last_runs(user) == {"remote": ("ok", None)}


@UNSTORABLE
async def test_a_querys_only_redirect_does_not_fail_its_search_when_it_cannot_be_stored(
    etl: Etl,
    user: httpx2.AsyncClient,
    serper: FakeSerper,
    google: FakeGoogle,
    character: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await support(user, "workday")
    await searches_for(user, "remote")
    serper.answer_next(
        query("remote", "myworkdayjobs.com"),
        serper_page(hit(goto(f"bad{character}"), "Bad"), workday(1)),
    )

    with caplog.at_level(logging.WARNING):
        await save_keys(user, serper="serper-key")
        discovered = await discover(etl)

    (run,) = submitted(etl)
    assert run["results"] == [workday(1)]
    assert "Left out 1 of 1 Google redirects" in caplog.text
    assert google.asked == []
    assert await last_runs(user) == {"remote": ("ok", None)}
    assert discovered == tasks.Discovered(searches=1, failed=0)


async def test_a_query_whose_redirects_all_fail_to_resolve_fails_its_run(
    etl: Etl,
    user: httpx2.AsyncClient,
    serper: FakeSerper,
    google: FakeGoogle,
    webapp_settings: Settings,
) -> None:
    await support(user, "greenhouse", "ashby", "workday")
    ids = await searches_for(user, "remote", "New York")
    serper.finds(query("remote", "job-boards.greenhouse.io"), greenhouse(1))
    serper.finds(
        query("remote", "jobs.ashbyhq.com"),
        hit("https://jobs.ashbyhq.com/initech/0b4f6d3e-1111-2222-3333-444455556666", "Real"),
        hit(goto("bad")),
        hit(goto("worse")),
        hit(goto("worst")),
    )
    google.answer("bad", httpx2.Response(429))
    google.answer("worse", httpx2.Response(429))
    google.answer("good", leads_to(workday(1)["url"]))
    serper.finds(query("New York", "myworkdayjobs.com"), hit(goto("good")))

    await save_keys(user, serper="serper-key")
    discovered = await discover(etl)

    assert await last_runs(user) == {
        "remote": (
            "failed",
            "None of Serper's 3 Google redirects resolved: Google answered 429 (2),"
            " Google answered 400 (1) (on jobs.ashbyhq.com)",
        ),
        "New York": ("ok", None),
    }
    # The real link it found is still filed, as the same run's
    before, failed, new_york = submitted(etl)
    assert [r["title"] for r in before["results"]] == ["Greenhouse job 1"]
    assert [r["title"] for r in failed["results"]] == ["Real"]
    (failure,) = reported_failed(etl)
    assert failure["run_id"] == failed["run_id"]
    assert recorded(webapp_settings)[2] == ("jobs.ashbyhq.com", "serper", 1, 1, 1, "failed")
    assert new_york["search_id"] == ids["New York"]
    assert [r["url"] for r in new_york["results"]] == [workday(1)["url"]]
    assert discovered == tasks.Discovered(searches=2, failed=1)


@pytest.mark.parametrize("resolves", [True, False])
async def test_what_serper_found_before_a_page_failed_is_filed_by_its_real_links(
    etl: Etl,
    user: httpx2.AsyncClient,
    serper: FakeSerper,
    google: FakeGoogle,
    webapp_settings: Settings,
    resolves: bool,
) -> None:
    await support(user, "workday")
    await searches_for(user, "remote")
    if resolves:
        google.answer("one", leads_to(workday(1)["url"]))
    serper.answer_next(
        query("remote", "myworkdayjobs.com"),
        serper_page(hit(goto("one"), "Job 1"), *[workday(n) for n in range(2, 11)]),
        httpx2.Response(403, text="No credit"),
    )
    await save_keys(user, serper="serper-key")

    await discover(etl)

    (run,) = submitted(etl)
    found = range(1 if resolves else 2, 11)
    assert run["results"] == [workday(n) for n in found]
    assert recorded(webapp_settings) == [
        ("myworkdayjobs.com", "serper", 2, len(found), 1, "failed")
    ]
    # The page's failure is what is shown, not the redirect's
    assert await last_runs(user) == {
        "remote": ("failed", "Serper answered 403: No credit (on myworkdayjobs.com)")
    }


async def test_a_redirect_google_could_not_answer_is_retried(
    etl: Etl, user: httpx2.AsyncClient, serper: FakeSerper, google: FakeGoogle
) -> None:
    await support(user, "workday")
    await searches_for(user, "remote")
    google.answer(
        "one", httpx2.Response(429), httpx2.ConnectError("Refused"), leads_to(workday(1)["url"])
    )
    serper.finds(query("remote", "myworkdayjobs.com"), hit(goto("one"), "One"))

    await save_keys(user, serper="serper-key")
    await discover(etl)

    assert google.asked == ["one", "one", "one"]
    (run,) = submitted(etl)
    assert run["results"] == [{"url": workday(1)["url"], "title": "One"}]


async def test_redirects_are_resolved_a_few_at_a_time_without_the_providers_key(
    etl: Etl, user: httpx2.AsyncClient, serper: FakeSerper, google: FakeGoogle
) -> None:
    await support(user, "workday")
    await searches_for(user, "remote")
    for n in range(25):
        google.answer(str(n), leads_to(workday(n)["url"]))
    serper.finds(query("remote", "myworkdayjobs.com"), *[hit(goto(str(n))) for n in range(25)])

    await save_keys(user, serper="serper-key")
    await discover(etl)

    (run,) = submitted(etl)
    assert [r["url"] for r in run["results"]] == [workday(n)["url"] for n in range(25)]
    assert len(google.asked) == 25
    assert 1 < google.most_under_way <= 5
    to_google = [r for r in etl.outside.requests if r.url.host == "www.google.com"]
    assert all("serper-key" not in str(r.headers.raw) for r in to_google)


# Fresh Runs and Full Sweeps


def days_pass(settings: Settings, days: int) -> None:
    """Every Search Run recorded so far ran that many days earlier."""
    with psycopg.connect(settings.database_url) as conn:
        conn.execute("UPDATE search_runs SET ran_at = ran_at - make_interval(days => %s)", (days,))


def recorded_kinds(settings: Settings) -> list[tuple[Any, ...]]:
    """The Search Runs the webapp recorded, in order: each one's run id, search provider, kind,
    freshness filter, requests, results and status."""
    with psycopg.connect(settings.database_url) as conn:
        return conn.execute(
            "SELECT run_id, search_provider, kind, freshness, requests, results, status"
            " FROM search_runs ORDER BY id"
        ).fetchall()


async def set_lever_daily(user: httpx2.AsyncClient) -> None:
    response = await user.put("/api/settings/atss/lever/frequency", json={"frequency": "daily"})
    assert response.status_code == 200, response.text


async def due_now(user: httpx2.AsyncClient, settings: Settings) -> list[tuple[str, str, str]]:
    """The Search Runs the webapp says are due, as `(provider, kind, freshness)`, in order: a
    look, which leaves them to the ETL's next Discovery run rather than holding them."""
    response = await user.post("/api/etl/searches/due", json={"batch_id": "look"}, headers=ETL)
    assert response.status_code == 200, response.text
    with psycopg.connect(settings.database_url) as conn:
        conn.execute("DELETE FROM search_run_leases WHERE batch_id = 'look'")
    return [(r["provider"], r["kind"], r["freshness"]) for r in response.json()["search_runs"]]


def lever(n: int) -> dict[str, Any]:
    return hit(f"https://jobs.lever.co/company{n}/0b7e5c1e-0000-4000-8000-{n:012}", f"Job {n}")


async def test_a_first_run_is_a_full_sweep_and_later_ones_on_serper_fresh_runs_of_the_past_week(
    etl: Etl,
    user: httpx2.AsyncClient,
    serper: FakeSerper,
    brave: FakeBrave,
    webapp_settings: Settings,
) -> None:
    await support(user, "lever")
    await set_lever_daily(user)
    await searches_for(user, "remote")
    await save_keys(user, serper="serper-key", brave="brave-key")

    await discover(etl)  # the first runs: Full Sweeps, with no filter
    days_pass(webapp_settings, 7)
    await discover(etl)  # Serper's is a Fresh Run; Brave's, weekly, a Full Sweep

    # Each run's empty first page is asked for twice
    assert serper.filters == [None, None, "qdr:w", "qdr:w"]
    assert len(brave.asked) == 2
    assert [(run[1], run[2], run[3]) for run in recorded_kinds(webapp_settings)] == [
        ("serper", "full", "none"),
        ("brave", "full", "none"),
        ("serper", "fresh", "past_week"),
        ("brave", "full", "none"),
    ]
    assert [(run["kind"], run["freshness"]) for run in submitted(etl, empty=True)] == [
        ("full", "none"),
        ("full", "none"),
        ("fresh", "past_week"),
        ("full", "none"),
    ]


async def test_a_full_sweep_that_fails_part_way_is_one_failed_run_tried_again_the_next_day(
    etl: Etl, user: httpx2.AsyncClient, serper: FakeSerper, webapp_settings: Settings
) -> None:
    await support(user, "lever")
    await set_lever_daily(user)
    await searches_for(user, "remote")
    await save_keys(user, serper="serper-key")
    response = await user.put(
        "/api/settings/search-providers/serper/full-sweep", json={"full_sweep": "every_week"}
    )
    assert response.status_code == 200, response.text
    q = query("remote", "jobs.lever.co")
    await discover(etl)  # the first run: a Full Sweep
    days_pass(webapp_settings, 6)
    await discover(etl)  # a Fresh Run
    days_pass(webapp_settings, 1)
    # A Fresh Run is due, and so is the weekly Full Sweep: only the Full Sweep runs
    assert await due_now(user, webapp_settings) == [("serper", "full", "none")]
    # Its first page is read; its second fails, even when asked again
    serper.answer_next(
        q, serper_page(*[lever(n) for n in range(10)]), *[httpx2.Response(500)] * ATTEMPTS
    )
    # The answers to both of its reports are lost, so each is sent again
    etl.webapp.fail_next(httpx2.ReadTimeout("lost"), path="/api/etl/searches/failures")
    etl.webapp.fail_next(httpx2.ReadTimeout("lost"), path="/api/etl/searches/results")
    serper.filters.clear()

    discovered = await discover(etl)

    assert discovered == tasks.Discovered(searches=1, failed=1)
    assert serper.filters == [None] * (1 + ATTEMPTS)
    failure, failure_again = reported_failed(etl)
    results, results_again = submitted(etl)[-2:]
    assert failure == failure_again and results == results_again
    assert failure["run_id"] == results["run_id"]
    assert len(results["results"]) == 10
    *_, (run_id, provider, kind, freshness, requests, found, status) = recorded_kinds(
        webapp_settings
    )
    assert (run_id, provider, kind, freshness, requests, found, status) == (
        failure["run_id"],
        "serper",
        "full",
        "none",
        1 + ATTEMPTS,
        10,
        "failed",
    )
    assert len(recorded_kinds(webapp_settings)) == 3
    assert (await last_runs(user))["remote"][0] == "failed"

    # Nothing else is due for it that UTC day, of either kind
    assert await due_now(user, webapp_settings) == []
    serper.asked.clear()
    assert await discover(etl) == tasks.Discovered(searches=0, failed=0)
    assert serper.asked == []

    # The next day, only the Full Sweep is due
    days_pass(webapp_settings, 1)
    assert await due_now(user, webapp_settings) == [("serper", "full", "none")]


@pytest.mark.parametrize(
    ("freshness", "tbs"),
    [("past_day", "qdr:d"), ("past_week", "qdr:w"), ("past_month", "qdr:m"), ("none", None)],
)
async def test_a_fresh_run_on_serper_asks_for_pages_within_its_filter(
    etl: Etl,
    user: httpx2.AsyncClient,
    serper: FakeSerper,
    webapp_settings: Settings,
    freshness: str,
    tbs: str | None,
) -> None:
    await support(user, "lever")
    await set_lever_daily(user)
    await searches_for(user, "remote")
    await save_keys(user, serper="serper-key")
    response = await user.put(
        "/api/settings/search-providers/serper/freshness", json={"freshness": freshness}
    )
    assert response.status_code == 200, response.text
    await discover(etl)
    days_pass(webapp_settings, 1)
    serper.filters.clear()

    await discover(etl)

    assert set(serper.filters) == {tbs}
    *_, (_, _, kind, recorded_freshness, *_) = recorded_kinds(webapp_settings)
    assert (kind, recorded_freshness) == ("fresh", freshness)


async def test_brave_refuses_a_freshness_filter_without_asking_brave(etl: Etl) -> None:
    async with httpx2.AsyncClient(transport=etl.transport) as http:
        brave = Brave(
            http, SecretStr("brave-key"), retry_wait_seconds=0, request_interval_seconds=0
        )
        with pytest.raises(SearchFailed, match="Brave runs no Fresh Runs"):
            await brave.search(["a"], "jobs.lever.co", Answered(), pages=2, freshness="past_week")

    assert etl.outside.requests == []
