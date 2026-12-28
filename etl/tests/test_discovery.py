"""`discovery`, DAG 1's second task: the ETL runs the Search Runs the webapp says are due, each
Search on one search host through one search provider, asking again until none is, and
submits each run's raw results to the webapp, which files them into the Watchlist and
Leads."""

import asyncio
import itertools
import json
import logging
import time
from collections.abc import AsyncIterator, Callable, Iterable
from typing import Any

import httpx2
import psycopg
import pytest
from conftest import ETL_TOKEN, WEBAPP, Etl, watchlist
from job_scout.config import Settings
from pydantic import SecretStr

from job_scout_etl import tasks
from job_scout_etl.config import EtlSettings
from job_scout_etl.retries import Answered
from job_scout_etl.search_providers import ATTEMPTS, Brave, SearchFailed
from job_scout_etl.webapp_api import WebappApi, WebappRefused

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
    return sorted(await watchlist(user))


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


def organic(hits: Iterable[dict[str, Any]], *, start: int = 1) -> list[dict[str, Any]]:
    """The hits as Serper answers them, whatever else they hold included."""
    return [
        {
            "snippet": "never kept",
            **{name: value for name, value in h.items() if name != "url"},
            "title": h["title"] or "",
            "link": h["url"],
            "position": i,
        }
        for i, h in enumerate(hits, start=start)
    ]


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
    `organic` results with their title and snippet; and `POST /resolve` with `organic` results,
    answering the same with the links in `real_links` replaced."""

    def __init__(self, etl: Etl) -> None:
        super().__init__(etl, SERPER)
        self.filters: list[str | None] = []  # each request's `tbs`, in order: None for none
        self.real_links: dict[str, str] = {}  # what each Google link leads to, once resolved
        # How the next calls to /resolve are answered, one each, in order: with this response,
        # raising this error, or resolving only these links. Later ones resolve all they can
        self.resolves_next: list[Scripted | list[str]] = []
        self.retry_after: object = 48
        self.credits = 0
        self.resolve_calls: list[list[dict[str, Any]]] = []  # the results each call was given
        self.resolve_keys: list[str] = []
        self.on_resolve: Callable[[], None] = lambda: None  # called as each call comes

    def leads_to(self, url: str, token: str) -> str:
        """A Google link that `/resolve` finds the real one of."""
        self.real_links[goto(token)] = url
        return goto(token)

    @property
    def asked_to_resolve(self) -> list[list[str]]:
        """The links each call to `/resolve` was given."""
        return [[item["link"] for item in call] for call in self.resolve_calls]

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        if request.url.path != "/resolve":
            return super()._handle(request)
        assert request.method == "POST"
        items = json.loads(request.content)["organic"]
        self.resolve_calls.append(items)
        self.resolve_keys.append(request.headers["X-API-KEY"])
        self.on_resolve()
        answer = self.resolves_next.pop(0) if self.resolves_next else list(self.real_links)
        if isinstance(answer, httpx2.TransportError):
            raise answer
        if isinstance(answer, httpx2.Response):
            return answer
        found = {link: self.real_links[link] for link in answer}
        body: dict[str, Any] = {
            "organic": [{**item, "link": found.get(item["link"], item["link"])} for item in items],
            "credits": self.credits,
        }
        if any(item["link"] not in found for item in items):
            body["retryAfter"] = self.retry_after
        return as_json(body)

    def _read(self, request: httpx2.Request) -> tuple[str, int, str]:
        assert (request.method, request.url.path) == ("POST", "/search")
        body = json.loads(request.content)
        self.filters.append(body.get("tbs"))
        return body["q"], body["page"], request.headers["X-API-KEY"]

    def _answer(self, request: httpx2.Request, q: str, page: int) -> httpx2.Response:
        size = json.loads(request.content)["num"]
        start = (page - 1) * size
        found = organic(self.results.get(q, [])[start : start + size], start=start + 1)
        return httpx2.Response(200, json={"searchParameters": {"q": q}, "organic": found})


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
    return await tasks.discovery(etl.settings, transport=etl.transport, clock=etl.clock)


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


@pytest.mark.parametrize(
    ("encoding", "content_type"),
    [
        ("utf-8", "text/plain; charset=utf-8"),
        ("utf-16", "text/plain; charset=utf-16"),
        ("utf-16-le", "text/plain"),
        ("utf-16-be", "text/plain; charset=utf-8"),
    ],
    ids=["utf-8", "utf-16", "utf-16-unsaid", "utf-16-said-to-be-utf-8"],
)
@pytest.mark.parametrize("provider", ["serper", "brave"])
async def test_a_key_a_provider_echoes_in_its_error_is_kept_out_of_the_report_and_log(
    etl: Etl,
    user: httpx2.AsyncClient,
    serper: FakeSerper,
    brave: FakeBrave,
    provider: str,
    encoding: str,
    content_type: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await support(user, "greenhouse")
    await searches_for(user, "remote")
    key = "sk-live-0123456789abcdef"
    fake = serper if provider == "serper" else brave
    fake.answer_next(
        query("remote", "job-boards.greenhouse.io"),
        httpx2.Response(
            403,
            content=f"Invalid API key {key}: check your key {key}".encode(encoding),
            headers={"Content-Type": content_type},
        ),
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
    assert key not in caplog.text.replace("\x00", "")
    assert "[key]" in caplog.text


class CutInTheKey(httpx2.AsyncByteStream):
    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield b"Invalid API key sk-live-0123"
        raise httpx2.ReadTimeout("Timed out")


@pytest.mark.parametrize("provider", ["serper", "brave"])
async def test_an_error_that_breaks_off_within_the_key_shows_no_part_of_it(
    etl: Etl,
    user: httpx2.AsyncClient,
    serper: FakeSerper,
    brave: FakeBrave,
    provider: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await support(user, "greenhouse")
    await searches_for(user, "remote")
    fake = serper if provider == "serper" else brave
    fake.answer_next(
        query("remote", "job-boards.greenhouse.io"), httpx2.Response(403, stream=CutInTheKey())
    )

    with caplog.at_level(logging.DEBUG):
        await save_keys(user, **{provider: "sk-live-0123456789abcdef"})
        await discover(etl)

    assert await last_runs(user) == {
        "remote": (
            "failed",
            f"{provider.capitalize()} answered 403 (on job-boards.greenhouse.io)",
        )
    }
    assert "sk-live" not in caplog.text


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
    return as_json({"organic": organic(hits)})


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


# Google's links, which Serper may give instead of a result's own, and resolves when asked


def goto(token: str) -> str:
    """A result's link as Serper may give it: one of Google's, which does not say where it
    leads."""
    return f"https://www.google.com/goto?url={token}&gsessionid=abc"


GREENHOUSE = "job-boards.greenhouse.io"


def shown(token: str, *path: str, host: str = f"https://{GREENHOUSE}") -> dict[str, Any]:
    """A result with a Google link, which Serper shows at that path on its site."""
    return {**hit(goto(token), f"Job {token}"), "displayedLink": " › ".join([host, *path])}


def urls(run: dict[str, Any]) -> list[str]:
    return [result["url"] for result in run["results"]]


async def test_google_links_are_replaced_with_the_real_ones_serper_resolves_them_to(
    etl: Etl, user: httpx2.AsyncClient, serper: FakeSerper, caplog: pytest.LogCaptureFixture
) -> None:
    await support(user, "workday")
    ids = await searches_for(user, "remote")
    # Two results appear both ways: Job 1 by its own link and then as one of Google's, Job 2
    # as one of Google's and then by its own link
    two = serper.leads_to(workday(2)["url"], "two")
    one = serper.leads_to(workday(1)["url"], "one")
    four = serper.leads_to(workday(4)["url"], "four")
    q = query("remote", "myworkdayjobs.com")
    serper.finds(
        q, workday(1), hit(two, "Two"), workday(3), hit(one, "One again"), hit(four), workday(2)
    )
    await save_keys(user, serper="serper-key")

    with caplog.at_level(logging.INFO):
        await discover(etl)

    (run,) = submitted(etl)
    assert run["results"] == [
        {"url": workday(1)["url"], "title": "Job 1"},
        {"url": workday(2)["url"], "title": "Two"},
        {"url": workday(3)["url"], "title": "Job 3"},
        {"url": workday(4)["url"], "title": None},
    ]
    # One call, given only the results with one of Google's links, as the search returned them
    assert serper.asked_to_resolve == [[two, one, four]]
    assert serper.resolve_calls[0][0] == {
        "title": "Two",
        "link": two,
        "snippet": "never kept",
        "position": 2,
    }
    assert serper.resolve_keys == ["serper-key"]
    assert etl.clock.waits == []
    # Neither Google nor the pages the links lead to are ever asked
    assert {request.url.host for request in etl.outside.requests} == {SERPER}
    # Resolving is no request of the run's
    assert (run["requests"], run["pages"]) == (1, 1)
    assert await last_runs(user) == {"remote": ("ok", None)}
    assert (
        f"Search {ids['remote']} on myworkdayjobs.com: of Serper's 3 Google links, 3 were"
        " resolved, 0 replaced by their board and 0 left out" in caplog.text
    )


async def test_the_links_serper_leaves_are_asked_for_again_once_it_says_to(
    etl: Etl, user: httpx2.AsyncClient, serper: FakeSerper
) -> None:
    await support(user, "workday")
    await searches_for(user, "remote")
    links = [serper.leads_to(workday(n)["url"], str(n)) for n in range(5)]
    serper.finds(query("remote", "myworkdayjobs.com"), *[hit(link) for link in links])
    serper.resolves_next = [[links[1], links[3]], [links[0]]]
    asked_at: list[float] = []
    serper.on_resolve = lambda: asked_at.append(etl.clock.now())
    await save_keys(user, serper="serper-key")

    assert await discover(etl) == tasks.Discovered(searches=1, failed=0)

    assert serper.asked_to_resolve == [links, [links[0], links[2], links[4]], [links[2], links[4]]]
    assert [later - earlier for earlier, later in itertools.pairwise(asked_at)] == [48, 48]
    (run,) = submitted(etl)
    assert urls(run) == [workday(n)["url"] for n in range(5)]


@pytest.mark.parametrize(
    ("limit", "retry_after", "calls"),
    [(300, 100, 3), (300, 48, 7), (300, 300, 1), (60, 48, 2), (0, 48, 0)],
)
async def test_a_link_not_resolved_within_the_time_limit_is_replaced_by_its_board(
    etl: Etl,
    user: httpx2.AsyncClient,
    serper: FakeSerper,
    caplog: pytest.LogCaptureFixture,
    limit: float,
    retry_after: int,
    calls: int,
) -> None:
    await support(user, "greenhouse")
    ids = await searches_for(user, "remote")
    etl.settings = etl.settings.model_copy(update={"search_resolve_limit_seconds": limit})
    serper.retry_after = retry_after
    serper.finds(
        query("remote", GREENHOUSE),
        shown("a", "initech", "jobs"),
        greenhouse(1),
        shown("b", "globex", "jobs"),
        shown("c", "initech", "jobs"),
    )
    await save_keys(user, serper="serper-key")

    with caplog.at_level(logging.INFO):
        assert await discover(etl) == tasks.Discovered(searches=1, failed=0)

    # It gives up as soon as no other call would fit
    assert len(serper.resolve_calls) == calls
    assert etl.clock.waits == [retry_after] * max(calls - 1, 0)
    (run,) = submitted(etl)
    # In ranking order, and Initech's board once
    assert run["results"] == [
        {"url": f"https://{GREENHOUSE}/initech", "title": "Job a"},
        greenhouse(1),
        {"url": f"https://{GREENHOUSE}/globex", "title": "Job b"},
    ]
    assert await boards(user) == ["acme", "globex", "initech"]
    assert (
        f"Search {ids['remote']} on {GREENHOUSE}: of Serper's 3 Google links, 0 were resolved,"
        " 3 replaced by their board and 0 left out" in caplog.text
    )


async def test_a_board_is_taken_from_what_serper_shows_only_when_it_names_one_for_sure(
    etl: Etl, user: httpx2.AsyncClient, serper: FakeSerper
) -> None:
    await support(user, "greenhouse")
    await searches_for(user, "remote")
    named = {
        "a": (f"https://{GREENHOUSE} › acme › jobs", f"https://{GREENHOUSE}/acme"),
        "b": (f"http://{GREENHOUSE} › plain-http", f"https://{GREENHOUSE}/plain-http"),
        "c": ("https://boards.greenhouse.io › lyft › jobs", "https://boards.greenhouse.io/lyft"),
        "d": (
            "https://jobs.ashbyhq.com › mem.ai › c2ba6c50-...",
            "https://jobs.ashbyhq.com/mem.ai",
        ),
        "e": ("https://jobs.ashbyhq.com › solo funds", "https://jobs.ashbyhq.com/solo%20funds"),
        "f": ("https://jobs.lever.co › BDG › apply", "https://jobs.lever.co/BDG"),
        "s": ("https://jobs.ashbyhq.com › mem%20labs", "https://jobs.ashbyhq.com/mem%20labs"),
    }
    unnamed: dict[str, object] = {
        "g": f"https://{GREENHOUSE}",
        "h": f"https://{GREENHOUSE} › jobs",
        "i": "https://boards.greenhouse.io › embed › job_app › utm_...",
        "j": "https://jobs.lever.co › apply",
        "k": "https://boards.greenhouse.io › ... › Data Engineering",
        "l": "https://jobs.ashbyhq.com › forward-dep...",
        "m": "https://jobs.lever.co › …",
        "n": "https://jobs.lever.co › initech…",
        "o": "https://jobs.lever.co › half\ud83d",
        "p": "https://acme.wd1.myworkdayjobs.com › Careers",  # a Lead needs its posting's URL
        "q": None,
        "r": 12,
        "t": "https://jobs.lever.co › %61pply",
        "u": "https://jobs.lever.co › acme%2E%2E%2E",
        "v": "https://jobs.lever.co › acme%E2%80%A6",
        "w": "https://jobs.lever.co › %20",
    }
    everything = {**{token: display for token, (display, _) in named.items()}, **unnamed}
    hits = [{**hit(goto(token), token), "displayedLink": d} for token, d in everything.items()]
    # In raw JSON, which can escape half an emoji: full pages, and a short one
    serper.answer_next(
        query("remote", GREENHOUSE),
        *[serper_page(*hits[start : start + 10]) for start in range(0, len(hits), 10)],
    )
    await save_keys(user, serper="serper-key")

    await discover(etl)

    (run,) = submitted(etl)
    assert {r["title"]: r["url"] for r in run["results"]} == {
        token: url for token, (_, url) in named.items()
    }


@pytest.mark.parametrize("board_shown_first", [True, False])
async def test_a_google_link_found_twice_is_asked_once_and_takes_the_board_either_result_shows(
    etl: Etl, user: httpx2.AsyncClient, serper: FakeSerper, board_shown_first: bool
) -> None:
    await support(user, "greenhouse")
    await searches_for(user, "remote")
    board, none = shown("twice", "initech", "jobs"), hit(goto("twice"))
    pair = [board, none] if board_shown_first else [none, board]
    first, again = [
        {**h, "title": title} for h, title in zip(pair, ("First", "Again"), strict=True)
    ]
    serper.finds(query("remote", GREENHOUSE), first, greenhouse(1), again)
    serper.retry_after = 300
    await save_keys(user, serper="serper-key")

    assert await discover(etl) == tasks.Discovered(searches=1, failed=0)

    assert serper.asked_to_resolve == [[goto("twice")]]
    (run,) = submitted(etl)
    # Where it was first found, under the title it had there
    assert run["results"] == [
        {"url": f"https://{GREENHOUSE}/initech", "title": "First"},
        greenhouse(1),
    ]


async def test_a_link_on_an_ats_with_no_adapter_is_left_out_when_not_resolved(
    etl: Etl, user: httpx2.AsyncClient, serper: FakeSerper, caplog: pytest.LogCaptureFixture
) -> None:
    await support(user, "workday")
    await searches_for(user, "remote")
    resolved = serper.leads_to(workday(1)["url"], "one")
    serper.finds(
        query("remote", "myworkdayjobs.com"),
        shown("lost", "Careers", host="https://acme.wd1.myworkdayjobs.com"),
        hit(resolved, "One"),
    )
    await save_keys(user, serper="serper-key")

    with caplog.at_level(logging.WARNING):
        await discover(etl)

    (run,) = submitted(etl)
    assert urls(run) == [workday(1)["url"]]
    assert (
        "of Serper's 2 Google links, 1 were resolved, 0 replaced by their board and 1 left out"
        in caplog.text
    )


@pytest.mark.parametrize(("lost", "fails"), [(2, False), (3, True)])
async def test_a_query_fails_when_more_than_half_of_its_google_links_are_left_out(
    etl: Etl,
    user: httpx2.AsyncClient,
    serper: FakeSerper,
    webapp_settings: Settings,
    lost: int,
    fails: bool,
) -> None:
    await support(user, "greenhouse")
    await searches_for(user, "remote")
    # One is resolved and one replaced by its board: both are kept
    resolved = serper.leads_to(greenhouse(1)["url"], "one")
    serper.finds(
        query("remote", GREENHOUSE),
        greenhouse(2),
        *[shown(f"lost{n}", "jobs") for n in range(lost)],
        hit(resolved, "Greenhouse job 1"),
        shown("board", "initech", "jobs"),
    )
    await save_keys(user, serper="serper-key")

    assert await discover(etl) == tasks.Discovered(searches=1, failed=1 if fails else 0)

    error = (
        "3 of Serper's 5 Google links were left out: they were not resolved, and name no board"
        f" (on {GREENHOUSE})"
    )
    assert await last_runs(user) == {"remote": ("failed", error) if fails else ("ok", None)}
    # What it found is submitted either way, as the same run's
    (run,) = submitted(etl)
    assert urls(run) == [
        greenhouse(2)["url"],
        greenhouse(1)["url"],
        f"https://{GREENHOUSE}/initech",
    ]
    assert [failure["run_id"] for failure in reported_failed(etl)] == [run["run_id"]] * fails
    assert len(recorded(webapp_settings)) == 2  # one on each Greenhouse host


KEY = "sk-live-0123456789abcdef"


@pytest.mark.parametrize(
    ("failure", "why", "wait"),
    [
        (httpx2.ConnectError("Refused"), "ConnectError", 30),
        (httpx2.ReadTimeout("Timed out"), "ReadTimeout", 30),
        (httpx2.Response(429, json={"retryAfter": 90}), "it answered 429", 90),
        (httpx2.Response(503, text=f"Unavailable: {KEY}"), "it answered 503", 30),
        (httpx2.Response(200, text=f"<html>{KEY}</html>"), "of an unknown shape", 30),
        (httpx2.Response(200, json=[KEY]), "of an unknown shape", 30),
        (httpx2.Response(200, json={"organic": KEY}), "of an unknown shape", 30),
        (httpx2.Response(200, json={"organic": [KEY, KEY]}), "of an unknown shape", 30),
        (
            httpx2.Response(200, json={"organic": [{"link": KEY}], "retryAfter": 40}),
            "it answered with 1 results for 2",
            40,
        ),
        (
            httpx2.Response(
                200, headers={"Content-Encoding": "gzip"}, stream=httpx2.ByteStream(b"{}")
            ),
            "DecodingError",
            30,
        ),
    ],
    ids=[
        "connection-refused",
        "timeout",
        "429",
        "503",
        "not-json",
        "not-an-object",
        "not-a-list",
        "not-objects",
        "another-length",
        "undecodable",
    ],
)
async def test_a_call_to_resolve_that_fails_is_made_again_and_fails_nothing(
    etl: Etl,
    user: httpx2.AsyncClient,
    serper: FakeSerper,
    caplog: pytest.LogCaptureFixture,
    failure: Scripted,
    why: str,
    wait: float,
) -> None:
    await support(user, "workday")
    await searches_for(user, "remote")
    links = [serper.leads_to(workday(n)["url"], str(n)) for n in range(2)]
    serper.finds(query("remote", "myworkdayjobs.com"), *[hit(link) for link in links])
    serper.resolves_next = [failure]
    await save_keys(user, serper=KEY)

    with caplog.at_level(logging.DEBUG):
        assert await discover(etl) == tasks.Discovered(searches=1, failed=0)

    assert serper.asked_to_resolve == [links, links]
    assert etl.clock.waits == [wait]
    (run,) = submitted(etl)
    assert urls(run) == [workday(n)["url"] for n in range(2)]
    assert run["requests"] == 1
    assert "Serper resolved no links: " in caplog.text
    assert why in caplog.text
    assert KEY not in caplog.text


@pytest.mark.parametrize("status", [302, 400, 401, 403, 501])
async def test_a_refused_call_to_resolve_is_not_made_again(
    etl: Etl,
    user: httpx2.AsyncClient,
    serper: FakeSerper,
    caplog: pytest.LogCaptureFixture,
    status: int,
) -> None:
    await support(user, "greenhouse")
    await searches_for(user, "remote")
    serper.finds(query("remote", GREENHOUSE), shown("a", "initech", "jobs"), shown("b", "jobs"))
    serper.resolves_next = [httpx2.Response(status, text=f"No: {KEY}")]
    await save_keys(user, serper=KEY)

    with caplog.at_level(logging.DEBUG):
        assert await discover(etl) == tasks.Discovered(searches=1, failed=0)

    assert (len(serper.resolve_calls), etl.clock.waits) == (1, [])
    (run,) = submitted(etl)
    assert urls(run) == [f"https://{GREENHOUSE}/initech"]
    assert KEY not in caplog.text


async def test_calls_to_resolve_that_never_answer_end_with_the_time_limit(
    etl: Etl, user: httpx2.AsyncClient, serper: FakeSerper, caplog: pytest.LogCaptureFixture
) -> None:
    def hang() -> None:
        etl.clock.time += 60
        raise TimeoutError  # what cuts off a call that goes on too long

    await support(user, "greenhouse")
    await searches_for(user, "remote")
    serper.finds(query("remote", GREENHOUSE), shown("a", "jobs"))
    serper.on_resolve = hang
    await save_keys(user, serper=KEY)

    with caplog.at_level(logging.DEBUG):
        assert await discover(etl) == tasks.Discovered(searches=1, failed=1)

    # 60 seconds each, and 30 between them: the fourth, begun at 270 seconds, is given the 30
    # that are left, and is the last
    assert len(serper.resolve_calls) == 4
    assert caplog.text.count("no answer in 60 seconds") == 3
    assert caplog.text.count("no answer in 30 seconds") == 1
    (failure,) = reported_failed(etl)
    assert failure["error"].startswith("1 of Serper's 1 Google links were left out")
    assert KEY not in caplog.text + failure["error"]


@pytest.mark.parametrize(
    "answered",
    [
        None,
        12,
        "",
        goto("another"),
        "https://www.google.com/sorry/index?continue=x",
        "https://[acme",
        "https://acme.com:bad/jobs/1",
        "/jobs/1",
    ],
)
async def test_what_is_no_real_link_in_serpers_answer_counts_as_not_resolved(
    etl: Etl, user: httpx2.AsyncClient, serper: FakeSerper, answered: object
) -> None:
    await support(user, "greenhouse")
    await searches_for(user, "remote")
    link = serper.leads_to(greenhouse(1)["url"], "one")
    serper.finds(query("remote", GREENHOUSE), hit(link))
    # With no `retryAfter` either, as when Serper takes them all for resolved
    serper.resolves_next = [httpx2.Response(200, json={"organic": [{"link": answered}]})]
    await save_keys(user, serper="serper-key")

    await discover(etl)

    assert (serper.asked_to_resolve, etl.clock.waits) == ([[link], [link]], [30])
    assert urls(submitted(etl)[0]) == [greenhouse(1)["url"]]


@pytest.mark.parametrize(
    ("retry_after", "wait"),
    [(0, 5), (0.5, 5), (37.5, 37.5), (-1, 30), ("soon", 30), (None, 30), (True, 30)],
)
async def test_an_odd_wait_from_serper_never_makes_the_etl_ask_without_pause(
    etl: Etl, user: httpx2.AsyncClient, serper: FakeSerper, retry_after: object, wait: float
) -> None:
    await support(user, "greenhouse")
    await searches_for(user, "remote")
    serper.finds(query("remote", GREENHOUSE), hit(serper.leads_to(greenhouse(1)["url"], "one")))
    serper.resolves_next = [[]]
    serper.retry_after = retry_after
    await save_keys(user, serper="serper-key")

    await discover(etl)

    assert etl.clock.waits == [wait]


async def test_many_links_are_resolved_thirty_a_call_each_call_asked_again_on_its_own(
    etl: Etl, user: httpx2.AsyncClient, serper: FakeSerper
) -> None:
    await support(user, "workday")
    await searches_for(user, "remote")
    links = [serper.leads_to(workday(n)["url"], str(n)) for n in range(45)]
    serper.finds(query("remote", "myworkdayjobs.com"), *[hit(link) for link in links])
    serper.resolves_next = [links[1:30]]
    await save_keys(user, serper="serper-key")

    await discover(etl)

    # The two calls are independent, so the first one's rest may be asked for before the second
    calls = serper.asked_to_resolve
    assert calls[0] == links[:30]
    assert sorted(calls[1:], key=len) == [links[:1], links[30:]]
    assert urls(submitted(etl)[0]) == [workday(n)["url"] for n in range(45)]


async def test_waiting_for_one_querys_links_holds_up_no_other_query(
    etl: Etl, user: httpx2.AsyncClient, serper: FakeSerper, webapp_settings: Settings
) -> None:
    await support(user, "ashby", "lever")
    ids = await searches_for(user, "remote", "New York")
    ashby = "https://jobs.ashbyhq.com/initech/0b4f6d3e-1111-2222-3333-444455556666"
    first, second = serper.leads_to(ashby, "first"), serper.leads_to(lever(2)["url"], "second")
    serper.finds(query("remote", "jobs.ashbyhq.com"), hit(first))
    serper.finds(query("remote", "jobs.lever.co"), lever(1))
    serper.finds(query("New York", "jobs.lever.co"), hit(second))
    serper.resolves_next = [[]]  # the first query's link is left for later; the other is not
    await save_keys(user, serper="serper-key")
    etl.clock.hold()

    discovering = asyncio.create_task(discover(etl))
    async with asyncio.timeout(30):
        while len(submitted(etl, empty=True)) < 3:
            assert not discovering.done()
            await asyncio.sleep(0.001)

    # Every query was searched, and every other run reported, while the first one's link waits
    assert len(queries(serper.asked)) == 4
    assert (len(serper.resolve_calls), etl.clock.waits) == (2, [48])
    assert ashby not in str(submitted(etl))
    # The webapp is not asked again what is due before the first run is reported too
    assert asked_what_is_due(etl) == 1

    etl.clock.release()
    assert await discovering == tasks.Discovered(searches=2, failed=0)

    paths = [r.url.path for r in etl.webapp.requests if r.url.path.startswith("/api/etl/searches")]
    assert paths == [
        "/api/etl/searches/due",
        *["/api/etl/searches/results"] * 4,
        "/api/etl/searches/due",
    ]
    runs = submitted(etl, empty=True)
    assert (runs[-1]["search_id"], runs[-1]["host"]) == (ids["remote"], "jobs.ashbyhq.com")
    assert urls(runs[-1]) == [ashby]
    assert len({run["run_id"] for run in runs}) == 4
    assert len(recorded(webapp_settings)) == 4


async def test_a_report_the_webapp_refuses_loses_no_other_run_already_searched(
    etl: Etl, user: httpx2.AsyncClient, serper: FakeSerper
) -> None:
    await support(user, "greenhouse", "lever")
    await searches_for(user, "remote")
    serper.finds(query("remote", GREENHOUSE), hit(serper.leads_to(greenhouse(1)["url"], "one")))
    serper.resolves_next = [[]]
    await save_keys(user, serper="serper-key")
    etl.clock.hold()
    # The second run, with no links to wait for, is refused while the first still waits
    path = "/api/etl/searches/results"
    etl.webapp.fail_next(422, path=path)

    discovering = asyncio.create_task(discover(etl))
    async with asyncio.timeout(30):
        while not posted(etl, path) or not etl.clock.waits:
            await asyncio.sleep(0.001)
    etl.clock.release()
    with pytest.raises(WebappRefused, match="422"):
        await discovering

    # No more is searched, and the first is still reported
    assert queries(serper.asked) == [
        query("remote", GREENHOUSE),
        query("remote", "boards.greenhouse.io"),
    ]
    assert urls(posted(etl, path)[-1]) == [greenhouse(1)["url"]]
    assert await boards(user) == ["acme"]


async def test_a_run_that_used_up_its_requests_still_resolves_its_links(
    etl: Etl, user: httpx2.AsyncClient, serper: FakeSerper, webapp_settings: Settings
) -> None:
    async def used() -> int:
        usage = (await user.get("/api/search-providers/usage")).json()
        (requests,) = [u["requests"] for u in usage if u["search_provider"] == "serper"]
        return int(requests)

    await support(user, "workday")
    await searches_for(user, "remote")
    await save_keys(user, serper="serper-key")
    await set_pages(user, "serper", 2)
    before = await used()
    links = [serper.leads_to(workday(n)["url"], str(n)) for n in range(10)]
    serper.answer_next(
        query("remote", "myworkdayjobs.com"),
        serper_page(*[hit(link, "Job") for link in links]),
        httpx2.Response(503),
    )
    serper.resolves_next = [links[:4], links[4:7]]

    await discover(etl)

    assert (len(serper.asked), len(serper.resolve_calls)) == (2, 3)
    (run,) = submitted(etl)
    assert urls(run) == [workday(n)["url"] for n in range(10)]
    assert recorded(webapp_settings) == [("myworkdayjobs.com", "serper", 2, 10, 1, "failed")]
    assert await used() - before == 2


async def test_credits_taken_for_resolving_are_logged(
    etl: Etl, user: httpx2.AsyncClient, serper: FakeSerper, caplog: pytest.LogCaptureFixture
) -> None:
    await support(user, "workday")
    ids = await searches_for(user, "remote")
    link = serper.leads_to(workday(1)["url"], "one")
    serper.finds(query("remote", "myworkdayjobs.com"), hit(link))
    serper.credits = 2
    await save_keys(user, serper="serper-key")

    with caplog.at_level(logging.WARNING):
        await discover(etl)

    assert (
        f"Search {ids['remote']} on myworkdayjobs.com: Serper took credits to resolve links,"
        " which it did not before: 2" in caplog.text
    )
    assert submitted(etl)[0]["requests"] == 1


@pytest.mark.parametrize("resolves", [True, False])
async def test_what_serper_found_before_a_page_failed_is_filed_by_its_real_links(
    etl: Etl,
    user: httpx2.AsyncClient,
    serper: FakeSerper,
    webapp_settings: Settings,
    resolves: bool,
) -> None:
    await support(user, "workday")
    await searches_for(user, "remote")
    link = serper.leads_to(workday(1)["url"], "one") if resolves else goto("one")
    serper.answer_next(
        query("remote", "myworkdayjobs.com"),
        serper_page(hit(link, "Job 1"), *[workday(n) for n in range(2, 11)]),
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
    # The page's failure is shown, and the links lost when there were too many
    lost = (
        ""
        if resolves
        else "; 1 of Serper's 1 Google links were left out: they were not resolved, and name no"
        " board"
    )
    assert await last_runs(user) == {
        "remote": ("failed", f"Serper answered 403: No credit{lost} (on myworkdayjobs.com)")
    }
    assert len(reported_failed(etl)) == 1


@UNSTORABLE
async def test_a_result_cut_in_an_emoji_is_resolved_as_serper_gave_it(
    etl: Etl, user: httpx2.AsyncClient, serper: FakeSerper, character: str
) -> None:
    await support(user, "workday")
    await searches_for(user, "remote")
    link = serper.leads_to(workday(1)["url"], "one")
    serper.answer_next(
        query("remote", "myworkdayjobs.com"),
        serper_page({**hit(link, f"Staff{character}"), "snippet": f"We are {character}"}),
    )
    await save_keys(user, serper="serper-key")

    await discover(etl)

    (run,) = submitted(etl)
    assert run["results"] == [{"url": workday(1)["url"], "title": "Staff"}]
    assert serper.resolve_calls[0][0]["snippet"] == f"We are {character}"


@UNSTORABLE
async def test_a_querys_only_google_link_does_not_fail_its_search_when_it_cannot_be_stored(
    etl: Etl,
    user: httpx2.AsyncClient,
    serper: FakeSerper,
    character: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await support(user, "workday")
    await searches_for(user, "remote")
    serper.answer_next(
        query("remote", "myworkdayjobs.com"),
        serper_page(hit(goto(f"bad{character}"), "Bad"), workday(1)),
    )
    await save_keys(user, serper="serper-key")

    with caplog.at_level(logging.WARNING):
        assert await discover(etl) == tasks.Discovered(searches=1, failed=0)

    (run,) = submitted(etl)
    assert run["results"] == [workday(1)]
    assert serper.resolve_calls == []
    assert "Left out 1 of 2 results from serper on myworkdayjobs.com" in caplog.text
    assert await last_runs(user) == {"remote": ("ok", None)}


async def test_a_malformed_real_link_is_sent_unchanged_for_the_webapp_to_judge(
    etl: Etl, user: httpx2.AsyncClient, serper: FakeSerper
) -> None:
    await support(user, "workday")
    await searches_for(user, "remote")
    serper.finds(query("remote", "myworkdayjobs.com"), hit("https://[acme"), workday(1))
    await save_keys(user, serper="serper-key")

    await discover(etl)

    assert urls(submitted(etl)[0]) == ["https://[acme", workday(1)["url"]]
    assert serper.resolve_calls == []
    assert await last_runs(user) == {"remote": ("ok", None)}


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
