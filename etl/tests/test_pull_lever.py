"""`pull_lever`, a board-pull task of DAG 1: the ETL pulls every watched Lever site in one
request, pay included, and submits it to the webapp as a complete snapshot, which stores its
postings. A site that lists nothing is first checked on Lever's job site, so a site that is
gone is told apart from one that is empty."""

import gzip
import json
from typing import Any

import httpx2
import psycopg
import pytest
from conftest import Etl, postings, support, watch, watchlist
from job_scout.config import Settings

from job_scout_etl import tasks

LEVER_API = "api.lever.co"
LEVER_SITE = "jobs.lever.co"

# Lever's postings API and job site, faked


def posting_id(n: int) -> str:
    return f"00000000-0000-4000-8000-{n:012d}"


# 2026-12-01T14:00:00Z, as Lever gives a time: milliseconds since the epoch
CREATED_AT = 1_796_133_600_000


def job(
    n: int,
    title: str = "Data Engineer",
    *,
    location: str | None = "New York, NY",
    all_locations: list[str] | None = None,
    country: str | None = "US",
    workplace_type: str | None = "hybrid",
    opening: str | None = "<div>Acme builds data tools.</div>",
    body: str | None = "<div>Build <b>pipelines</b>.</div>",
    lists: list[dict[str, Any]] | None = None,
    additional: str | None = "",
    created_at: object = CREATED_AT,
    salary_range: dict[str, Any] | None = None,
    salary_description: str | None = None,
    site: str = "acme",
) -> dict[str, Any]:
    """One posting as `GET /v0/postings/{site}?mode=json` lists it."""
    return {
        "id": posting_id(n),
        "text": title,
        "categories": {
            "commitment": "Full-time",
            "department": "Engineering",
            "team": "Data",
            "location": location,
            "allLocations": [location] if all_locations is None and location else all_locations,
        },
        "country": country,
        "createdAt": created_at,
        "workplaceType": workplace_type,
        "opening": opening,
        "openingPlain": "Acme builds data tools.",
        "descriptionBody": body,
        "descriptionBodyPlain": "Build pipelines.",
        "description": f"{opening or ''}{body or ''}",
        "descriptionPlain": "Acme builds data tools.\nBuild pipelines.",
        "lists": [] if lists is None else lists,
        "additional": additional,
        "additionalPlain": "",
        "hostedUrl": f"https://jobs.lever.co/{site}/{posting_id(n)}",
        "applyUrl": f"https://jobs.lever.co/{site}/{posting_id(n)}/apply",
        **({} if salary_range is None else {"salaryRange": salary_range}),
        **({} if salary_description is None else {"salaryDescription": salary_description}),
    }


def salary(
    minimum: float | None = 150000,
    maximum: float | None = 200000,
    *,
    currency: str | None = "USD",
    interval: str | None = "per-year-salary",
) -> dict[str, Any]:
    """A posting's `salaryRange`, as Lever gives it."""
    return {"currency": currency, "interval": interval, "min": minimum, "max": maximum}


class FakeLever:
    """Lever's postings API, by site, and its job site, `jobs.lever.co/{site}`. A site given
    no postings lists none, as Lever's API does for a site it does not have; the job site
    answers 200 for a site given postings or marked empty, and 404 for any other. A test can
    script the next answers to a host, or to one site on it (`api.lever.co/acme`), and reads
    the requests made."""

    def __init__(self, etl: Etl) -> None:
        self.postings: dict[str, list[dict[str, Any]]] = {}
        self.empty: set[str] = set()
        self.scripted: dict[str, list[httpx2.Response | httpx2.TransportError]] = {}
        self.requests: list[httpx2.Request] = []
        etl.outside.serve(LEVER_API, self._api)
        etl.outside.serve(LEVER_SITE, self._site)

    def site(self, name: str, *postings: dict[str, Any]) -> None:
        self.postings[name] = list(postings)

    def answer_next(self, to: str, *answers: httpx2.Response | httpx2.TransportError) -> None:
        self.scripted.setdefault(to, []).extend(answers)

    def _scripted(self, request: httpx2.Request) -> httpx2.Response | None:
        self.requests.append(request)
        site = request.url.path.rstrip("/").rpartition("/")[2]
        answers = self.scripted.get(f"{request.url.host}/{site}") or self.scripted.get(
            request.url.host
        )
        if not answers:
            return None
        answer = answers.pop(0)
        if isinstance(answer, httpx2.TransportError):
            raise answer
        return answer

    def _api(self, request: httpx2.Request) -> httpx2.Response:
        assert request.method == "GET"
        parts = request.url.path.split("/")  # "", "v0", "postings", site
        assert parts[:3] == ["", "v0", "postings"] and len(parts) == 4, request.url
        if (answer := self._scripted(request)) is not None:
            return answer
        return httpx2.Response(200, json=self.postings.get(parts[3], []))

    def _site(self, request: httpx2.Request) -> httpx2.Response:
        assert request.method in ("HEAD", "GET")
        if (answer := self._scripted(request)) is not None:
            return answer
        name = request.url.path.strip("/")
        if name in self.postings or name in self.empty:
            return httpx2.Response(200, text="<html>Jobs</html>")
        return httpx2.Response(404, text="Page not found")

    def calls(self) -> list[str]:
        return [f"{r.method} {r.url}" for r in self.requests]


@pytest.fixture
def lever(etl: Etl) -> FakeLever:
    return FakeLever(etl)


async def pull(etl: Etl) -> tasks.BoardPulls:
    return await tasks.pull_lever(etl.settings, transport=etl.transport)


async def watching(user: httpx2.AsyncClient, url: str = "https://jobs.lever.co/acme") -> None:
    await support(user, "lever")
    await watch(user, url)


def sent_snapshots(etl: Etl) -> list[dict[str, Any]]:
    return [
        json.loads(gzip.decompress(r.content))
        for r in etl.webapp.requests
        if r.url.path == "/api/etl/boards/snapshots"
    ]


def description(stored: dict[str, dict[str, Any]], title: str = "Data Engineer") -> str:
    text = stored[title]["description"]
    assert isinstance(text, str)
    return text


# Pulling the sites


async def test_every_watched_lever_site_is_pulled_and_its_postings_stored(
    etl: Etl, user: httpx2.AsyncClient, lever: FakeLever
) -> None:
    await watching(user)
    lever.site(
        "acme",
        job(
            1,
            " Data Engineer \n",
            location="New York, NY",
            all_locations=["New York, NY", " Remote -  US ", "Austin, TX", "New York, NY"],
            workplace_type="hybrid",
            lists=[
                {"text": "What you'll do", "content": "<li>Build pipelines</li><li>Ship</li>"},
                {"text": "Requirements", "content": "<li>SQL &amp; Python</li>"},
            ],
            additional="<div>We sponsor visas.</div>",
        ),
        job(2, "Staff Software Engineer", location=None, country=None, workplace_type=None),
    )

    pulled = await pull(etl)

    assert pulled == tasks.BoardPulls(boards=1, failed=0)
    stored = await postings(user)
    assert set(stored) == {"Data Engineer", "Staff Software Engineer"}
    data = stored["Data Engineer"]
    assert data["source"] == "lever"
    assert data["company"] == "Acme"  # Lever names no company: the entry's name stays
    assert data["location_text"] == "New York, NY; Remote - US; Austin, TX"
    assert data["workplace_type"] == "hybrid"
    assert data["description"] == (
        "Acme builds data tools.\n\nBuild pipelines.\n\n"
        "What you'll do\n\n- Build pipelines\n- Ship\n\n"
        "Requirements\n\n- SQL & Python\n\n"
        "We sponsor visas."
    )
    assert data["url"] == f"https://jobs.lever.co/acme/{posting_id(1)}"
    assert data["ats_published_at"] == "2026-12-01T14:00:00Z"
    assert stored["Staff Software Engineer"]["location_text"] is None
    assert stored["Staff Software Engineer"]["workplace_type"] is None
    entry = (await watchlist(user))["acme"]
    assert entry["verified"] is True
    assert entry["last_pull_status"] == "ok"
    assert entry["company_name"] == "Acme"
    # One request for the whole site; a site that lists postings is not checked
    assert lever.calls() == ["GET https://api.lever.co/v0/postings/acme?mode=json"]


async def test_the_snapshot_is_sent_gzip_compressed_and_complete(
    etl: Etl, user: httpx2.AsyncClient, lever: FakeLever
) -> None:
    await watching(user)
    lever.site("acme", job(1))

    await pull(etl)

    [sent] = [r for r in etl.webapp.requests if r.url.path == "/api/etl/boards/snapshots"]
    assert sent.headers["Content-Encoding"] == "gzip"
    [snapshot] = sent_snapshots(etl)
    assert snapshot["ats"] == "lever"
    assert snapshot["ats_board"] == "acme"
    assert snapshot["complete"] is True
    assert snapshot["includes_descriptions"] is True
    assert snapshot["board_name"] is None
    [posting] = snapshot["postings"]
    assert posting["ats_posting_id"] == posting_id(1)
    assert posting["raw_payload"] == job(1)  # the posting as Lever sent it


async def test_a_site_is_pulled_by_its_lowercased_name_from_any_of_its_urls(
    etl: Etl, user: httpx2.AsyncClient, lever: FakeLever
) -> None:
    await watching(user, f"https://jobs.lever.co/Acme-Labs/{posting_id(1)}/apply")
    lever.site("acme-labs", job(1, site="acme-labs"))

    pulled = await pull(etl)

    assert pulled == tasks.BoardPulls(boards=1, failed=0)
    assert [r.url.path for r in lever.requests] == ["/v0/postings/acme-labs"]
    assert set(await postings(user)) == {"Data Engineer"}


async def test_only_lever_sites_are_pulled(
    etl: Etl, user: httpx2.AsyncClient, lever: FakeLever
) -> None:
    await support(user, "lever", "ashby")
    await watch(user, "https://jobs.ashbyhq.com/initech")
    await watch(user, "https://jobs.lever.co/acme")
    lever.site("acme", job(1))

    pulled = await pull(etl)

    assert pulled == tasks.BoardPulls(boards=1, failed=0)
    assert (await watchlist(user))["initech"]["last_pull_status"] is None


async def test_with_no_lever_site_watched_nothing_is_pulled(etl: Etl, lever: FakeLever) -> None:
    pulled = await pull(etl)

    assert pulled == tasks.BoardPulls(boards=0, failed=0)
    assert lever.requests == []


# The Envelope, mapped from each posting


@pytest.mark.parametrize(
    ("workplace_type", "stored"),
    [
        ("onsite", "onsite"),
        ("on-site", "onsite"),
        ("remote", "remote"),
        ("hybrid", "hybrid"),
        ("unspecified", None),
        (None, None),
        ("Remote", None),  # only Lever's own spelling
        ("flexible", None),
    ],
    ids=["onsite", "on-site", "remote", "hybrid", "unspecified", "null", "capitalised", "unknown"],
)
async def test_the_way_of_working_is_levers_workplace_type_alone(
    etl: Etl,
    user: httpx2.AsyncClient,
    lever: FakeLever,
    workplace_type: str | None,
    stored: str | None,
) -> None:
    await watching(user)
    lever.site("acme", job(1, workplace_type=workplace_type))

    await pull(etl)

    assert (await postings(user))["Data Engineer"]["workplace_type"] == stored


@pytest.mark.parametrize(
    ("location", "all_locations", "country", "stored"),
    [
        ("New York, NY", ["Austin, TX", "Remote"], "US", "Austin, TX; Remote"),
        ("New York, NY", [], "US", "New York, NY"),
        ("New York, NY", ["  ", ""], "US", "New York, NY"),
        ("  ", [], "US", "US"),
        (None, None, "GB", "GB"),
        (None, [], None, None),
    ],
    ids=[
        "all-locations",
        "no-all-locations",
        "blank-all-locations",
        "country",
        "only-country",
        "none",
    ],
)
async def test_the_location_is_every_location_else_the_location_else_the_country(
    etl: Etl,
    user: httpx2.AsyncClient,
    lever: FakeLever,
    location: str | None,
    all_locations: list[str] | None,
    country: str | None,
    stored: str | None,
) -> None:
    await watching(user)
    posting = job(1, location=location, country=country)
    posting["categories"]["allLocations"] = all_locations
    lever.site("acme", posting)

    await pull(etl)

    assert (await postings(user))["Data Engineer"]["location_text"] == stored


async def test_a_posting_without_categories_has_its_country_as_its_location(
    etl: Etl, user: httpx2.AsyncClient, lever: FakeLever
) -> None:
    await watching(user)
    posting = job(1, country="DE")
    del posting["categories"]
    lever.site("acme", posting)

    await pull(etl)

    assert (await postings(user))["Data Engineer"]["location_text"] == "DE"


@pytest.mark.parametrize(
    "created_at", [None, "2026-12-01", True, 1e300], ids=["null", "text", "bool", "out-of-range"]
)
async def test_a_posting_without_a_creation_time_has_no_publication_time(
    etl: Etl, user: httpx2.AsyncClient, lever: FakeLever, created_at: object
) -> None:
    await watching(user)
    posting = job(1)
    posting["createdAt"] = created_at
    lever.site("acme", posting)

    pulled = await pull(etl)

    assert pulled == tasks.BoardPulls(boards=1, failed=0)
    assert (await postings(user))["Data Engineer"]["ats_published_at"] is None


async def test_each_list_is_its_heading_and_its_items(
    etl: Etl, user: httpx2.AsyncClient, lever: FakeLever
) -> None:
    await watching(user)
    lever.site(
        "acme",
        job(
            1,
            opening=None,
            body="<p>Build pipelines.</p>",
            lists=[
                {"text": "Benefits", "content": "<ul><li>Health</li></ul>"},  # already a list
                {"text": "  ", "content": "<li>No heading</li>"},
                {"text": "Nothing listed", "content": ""},
                {"text": "<Perks> & more", "content": None},
            ],
            additional=None,
        ),
    )

    await pull(etl)

    assert description(await postings(user)) == (
        "Build pipelines.\n\nBenefits\n\n- Health\n\n- No heading\n\n"
        "Nothing listed\n\n<Perks> & more"
    )


async def test_a_posting_without_any_description_is_left_out_and_keeps_the_one_stored(
    etl: Etl, user: httpx2.AsyncClient, lever: FakeLever
) -> None:
    await watching(user)
    lever.site("acme", job(1), job(2, "Platform Engineer"))
    await pull(etl)

    undescribed = job(1)
    for part in ("opening", "descriptionBody", "lists", "additional"):
        del undescribed[part]
    lever.site("acme", undescribed, job(2, "Platform Engineer"))
    pulled = await pull(etl)

    assert pulled == tasks.BoardPulls(boards=1, failed=0)
    [_, snapshot] = sent_snapshots(etl)
    assert snapshot["complete"] is False
    data = (await postings(user))["Data Engineer"]
    assert data["description"] == "Acme builds data tools.\n\nBuild pipelines."
    assert data["closed_at"] is None


async def test_a_posting_with_an_empty_description_is_kept(
    etl: Etl, user: httpx2.AsyncClient, lever: FakeLever
) -> None:
    await watching(user)
    lever.site("acme", job(1, opening="", body="", additional=""))

    await pull(etl)

    [snapshot] = sent_snapshots(etl)
    assert snapshot["complete"] is True
    assert description(await postings(user)) == ""


async def test_a_posting_without_a_title_is_left_out_and_closes_nothing(
    etl: Etl, user: httpx2.AsyncClient, lever: FakeLever
) -> None:
    await watching(user)
    lever.site("acme", job(1), job(2, "Platform Engineer"))
    await pull(etl)

    lever.site("acme", job(1, "   "), job(2, "Platform Engineer"))
    pulled = await pull(etl)

    assert pulled == tasks.BoardPulls(boards=1, failed=0)
    assert (await postings(user))["Data Engineer"]["closed_at"] is None


async def test_a_posting_gone_from_the_site_closes(
    etl: Etl, user: httpx2.AsyncClient, lever: FakeLever
) -> None:
    await watching(user)
    lever.site("acme", job(1), job(2, "Platform Engineer"))
    await pull(etl)

    lever.site("acme", job(2, "Platform Engineer"))
    await pull(etl)

    stored = await postings(user)
    assert stored["Data Engineer"]["closed_at"] is not None
    assert stored["Platform Engineer"]["closed_at"] is None


# The pay, as a Compensation section after the description


@pytest.mark.parametrize(
    ("salary_range", "salary_description", "section"),
    [
        (salary(), None, "Compensation\n\nUSD 150,000 – 200,000 per year"),
        (
            salary(45, 60.5, currency="CAD", interval="per-hour-wage"),
            None,
            "Compensation\n\nCAD 45 – 60.5 per hour",
        ),
        (
            salary(5000, None, interval="per-month-salary"),
            None,
            "Compensation\n\nfrom USD 5,000 per month",
        ),
        (
            salary(None, 900, interval="per-week-salary"),
            None,
            "Compensation\n\nup to USD 900 per week",
        ),
        (salary(300, 300, interval="per-day-wage"), None, "Compensation\n\nUSD 300 per day"),
        (salary(10000, 10000, interval="one-time"), None, "Compensation\n\nUSD 10,000 one-time"),
        (salary(interval=None, currency=None), None, "Compensation\n\n150,000 – 200,000"),
        (
            salary(),
            "<div><p>Base pay depends on <b>location</b>.</p><p>Equity too.</p></div>",
            "Compensation\n\n- USD 150,000 – 200,000 per year\n"
            "- Base pay depends on location. Equity too.",
        ),
        (None, "<p>$150K – $200K + equity</p>", "Compensation\n\n$150K – $200K + equity"),
    ],
    ids=[
        "yearly",
        "hourly",
        "minimum-only",
        "maximum-only",
        "one-amount",
        "one-time",
        "no-currency-or-interval",
        "range-and-description",
        "description-only",
    ],
)
async def test_levers_pay_is_appended_as_a_compensation_section(
    etl: Etl,
    user: httpx2.AsyncClient,
    lever: FakeLever,
    salary_range: dict[str, Any] | None,
    salary_description: str | None,
    section: str,
) -> None:
    await watching(user)
    lever.site(
        "acme",
        job(1, opening=None, salary_range=salary_range, salary_description=salary_description),
    )

    await pull(etl)

    assert description(await postings(user)) == f"Build pipelines.\n\n{section}"


@pytest.mark.parametrize(
    ("salary_range", "salary_description"),
    [
        (None, None),
        (salary(None, None), "  "),
        ({"min": "a lot", "max": True}, "<p></p>"),
        ("$150K", 5),
    ],
    ids=["none", "empty", "unknown-amounts", "unknown-shape"],
)
async def test_a_posting_without_pay_keeps_its_description_as_it_is(
    etl: Etl,
    user: httpx2.AsyncClient,
    lever: FakeLever,
    salary_range: object,
    salary_description: object,
) -> None:
    await watching(user)
    posting = job(1, opening=None)
    posting["salaryRange"] = salary_range
    posting["salaryDescription"] = salary_description
    lever.site("acme", posting)

    pulled = await pull(etl)

    assert pulled == tasks.BoardPulls(boards=1, failed=0)
    assert description(await postings(user)) == "Build pipelines."


# A site that lists no postings: empty, or gone


async def test_an_empty_site_lever_still_has_is_submitted_as_an_empty_complete_snapshot(
    etl: Etl, user: httpx2.AsyncClient, lever: FakeLever
) -> None:
    await watching(user)
    lever.empty.add("acme")

    pulled = await pull(etl)

    assert pulled == tasks.BoardPulls(boards=1, failed=0)
    [snapshot] = sent_snapshots(etl)
    assert snapshot["complete"] is True
    assert snapshot["postings"] == []
    assert (await watchlist(user))["acme"]["last_pull_status"] == "ok"
    assert lever.calls() == [
        "GET https://api.lever.co/v0/postings/acme?mode=json",
        "HEAD https://jobs.lever.co/acme",
    ]


async def test_a_site_lever_no_longer_has_is_reported_failed_and_closes_nothing(
    etl: Etl, user: httpx2.AsyncClient, lever: FakeLever
) -> None:
    await watching(user)
    lever.site("acme", job(1))
    await pull(etl)

    del lever.postings["acme"]  # Lever answers `200 []`, and its job site 404
    pulled = await pull(etl)

    assert pulled == tasks.BoardPulls(boards=1, failed=1)
    assert len(sent_snapshots(etl)) == 1  # only the first pull's
    entry = (await watchlist(user))["acme"]
    assert entry["last_pull_status"] == "failed"
    assert entry["last_pull_error"] == (
        "Lever lists no postings for acme, and its job site https://jobs.lever.co/acme"
        " answered 404: the site is gone"
    )
    assert (await postings(user))["Data Engineer"]["closed_at"] is None
    assert lever.calls()[1:] == [
        "GET https://api.lever.co/v0/postings/acme?mode=json",
        "HEAD https://jobs.lever.co/acme",
    ]


@pytest.mark.parametrize(
    ("head", "found"),
    [
        (httpx2.Response(405), True),
        (httpx2.Response(405), False),
        (httpx2.Response(301, headers={"Location": "https://lever.co"}), True),
        (httpx2.ConnectError("Connection refused"), False),
    ],
    ids=["head-not-allowed-found", "head-not-allowed-gone", "head-redirected", "head-unanswered"],
)
async def test_a_head_that_does_not_tell_falls_back_to_a_get(
    etl: Etl,
    user: httpx2.AsyncClient,
    lever: FakeLever,
    head: httpx2.Response | httpx2.TransportError,
    found: bool,
) -> None:
    await watching(user)
    if found:
        lever.empty.add("acme")
    # Each HEAD attempt gets the answer, so the HEAD's retries are used up too
    lever.answer_next(LEVER_SITE, *[head] * (3 if isinstance(head, Exception) else 1))

    pulled = await pull(etl)

    assert pulled == tasks.BoardPulls(boards=1, failed=0 if found else 1)
    assert lever.calls()[-1] == "GET https://jobs.lever.co/acme"
    assert len(sent_snapshots(etl)) == (1 if found else 0)
    entry = (await watchlist(user))["acme"]
    assert entry["last_pull_status"] == ("ok" if found else "failed")


@pytest.mark.parametrize(
    ("answer", "attempts", "status", "error"),
    [
        (
            httpx2.Response(503, text="Unavailable"),
            3,
            "failed",
            "Lever lists no postings for acme, and its job site https://jobs.lever.co/acme"
            " answered 503 when checked",
        ),
        (
            httpx2.Response(302, headers={"Location": "https://lever.co"}),
            1,  # not retried, nor followed
            "failed",
            "Lever lists no postings for acme, and its job site https://jobs.lever.co/acme"
            " answered 302 when checked",
        ),
        (
            httpx2.Response(429, text="Slow down"),
            3,
            "rate_limited",
            "Lever lists no postings for acme, and its job site https://jobs.lever.co/acme"
            " answered 429 when checked",
        ),
        (
            httpx2.ConnectError("Connection refused"),
            3,
            "failed",
            "Lever could not be reached: ConnectError",
        ),
    ],
    ids=["unavailable", "redirected", "rate-limited", "unanswered"],
)
async def test_a_site_whose_check_tells_nothing_is_never_submitted_empty(
    etl: Etl,
    user: httpx2.AsyncClient,
    lever: FakeLever,
    answer: httpx2.Response | httpx2.TransportError,
    attempts: int,
    status: str,
    error: str,
) -> None:
    await watching(user)
    lever.site("acme", job(1))
    await pull(etl)

    lever.site("acme")  # Lever answers `200 []`
    lever.answer_next(LEVER_SITE, *[answer] * 2 * attempts)  # every HEAD and GET attempt
    pulled = await pull(etl)

    assert pulled == tasks.BoardPulls(boards=1, failed=1)
    assert len(sent_snapshots(etl)) == 1  # only the first pull's
    entry = (await watchlist(user))["acme"]
    assert entry["last_pull_status"] == status
    assert entry["last_pull_error"] == error
    assert (await postings(user))["Data Engineer"]["closed_at"] is None
    assert [c.split()[0] for c in lever.calls()[2:]] == ["HEAD"] * attempts + ["GET"] * attempts


# A failed pull


async def test_a_site_that_fails_is_reported_and_the_others_are_still_pulled(
    etl: Etl, user: httpx2.AsyncClient, lever: FakeLever
) -> None:
    await support(user, "lever")
    await watch(user, "https://jobs.lever.co/broken")
    await watch(user, "https://jobs.lever.co/acme")
    lever.site("acme", job(1))
    lever.answer_next(f"{LEVER_API}/broken", httpx2.Response(404, text="Document not found"))

    pulled = await pull(etl)

    assert pulled == tasks.BoardPulls(boards=2, failed=1)
    entries = await watchlist(user)
    assert entries["broken"]["last_pull_status"] == "failed"
    assert entries["broken"]["last_pull_error"] == "Lever answered 404: Document not found"
    assert entries["acme"]["last_pull_status"] == "ok"
    assert set(await postings(user)) == {"Data Engineer"}


async def test_a_request_lever_could_not_answer_is_retried(
    etl: Etl, user: httpx2.AsyncClient, lever: FakeLever
) -> None:
    await watching(user)
    lever.site("acme", job(1))
    lever.answer_next(LEVER_API, httpx2.Response(503), httpx2.ConnectError("Connection refused"))

    pulled = await pull(etl)

    assert pulled == tasks.BoardPulls(boards=1, failed=0)
    assert len(lever.requests) == 3
    assert set(await postings(user)) == {"Data Engineer"}


async def test_a_site_lever_keeps_rate_limiting_is_reported_rate_limited(
    etl: Etl, user: httpx2.AsyncClient, lever: FakeLever
) -> None:
    await watching(user)
    lever.site("acme", job(1))
    lever.answer_next(LEVER_API, *[httpx2.Response(429, text="Slow down")] * 3)

    pulled = await pull(etl)

    assert pulled == tasks.BoardPulls(boards=1, failed=1)
    entry = (await watchlist(user))["acme"]
    assert entry["last_pull_status"] == "rate_limited"
    assert entry["last_pull_error"] == "Lever answered 429: Slow down"


@pytest.mark.parametrize(
    "answer",
    [
        httpx2.Response(200, text="<html>Down for maintenance</html>"),
        httpx2.Response(200, json={"ok": False, "error": "Document not found"}),
        httpx2.Response(200, json=["not a posting"]),
        httpx2.Response(200, json=[{**job(1), "id": None}]),
        httpx2.Response(200, json=[{**job(1), "text": 5}]),
        httpx2.Response(200, json=[{**job(1), "categories": "Engineering"}]),
        httpx2.Response(200, json=[{**job(1), "categories": {"allLocations": "NYC"}}]),
        httpx2.Response(200, json=[{**job(1), "categories": {"location": ["NYC"]}}]),
        httpx2.Response(200, json=[{**job(1), "country": 1}]),
        httpx2.Response(200, json=[{**job(1), "descriptionBody": ["<p>"]}]),
        httpx2.Response(200, json=[{**job(1), "lists": "none"}]),
        httpx2.Response(200, json=[{**job(1), "lists": [{"text": 1, "content": ""}]}]),
        httpx2.Response(200, json=[{**job(1), "lists": [{"text": "A", "content": 1}]}]),
    ],
    ids=[
        "not-json",
        "not-a-list",
        "posting-not-an-object",
        "no-id",
        "title-not-text",
        "categories-not-an-object",
        "all-locations-not-a-list",
        "location-not-text",
        "country-not-text",
        "description-not-text",
        "lists-not-a-list",
        "list-heading-not-text",
        "list-content-not-text",
    ],
)
async def test_an_answer_of_an_unknown_shape_fails_the_pull(
    etl: Etl, user: httpx2.AsyncClient, lever: FakeLever, answer: httpx2.Response
) -> None:
    await watching(user)
    lever.answer_next(LEVER_API, answer)

    pulled = await pull(etl)

    assert pulled == tasks.BoardPulls(boards=1, failed=1)
    entry = (await watchlist(user))["acme"]
    assert entry["last_pull_status"] == "failed"
    assert entry["last_pull_error"].startswith("Lever answered with")
    assert await postings(user) == {}


# A site Discovery found, whose board the webapp checks before it takes the postings in


async def test_the_webapp_has_the_time_to_check_a_found_site_and_leaving_it_out_fails_nothing(
    etl: Etl, user: httpx2.AsyncClient, webapp_settings: Settings, lever: FakeLever
) -> None:
    await watching(user, "https://jobs.lever.co/acme-demo")
    await watching(user, "https://jobs.lever.co/globex")
    with psycopg.connect(webapp_settings.database_url) as conn:
        conn.execute("UPDATE watchlist_entries SET origin = 'discovery'")
    lever.site("acme-demo", job(1, site="acme-demo"))
    lever.site("globex", job(2, site="globex"))  # with no Google key, not checked yet

    assert await pull(etl) == tasks.BoardPulls(boards=2, failed=0)

    entries = await watchlist(user)
    assert entries["acme-demo"]["status"] == "rejected_by_discovery"
    assert (entries["globex"]["status"], entries["globex"]["last_pull_status"]) == (
        "active",
        "unchecked",
    )
    assert await postings(user) == {}
    sent = [r for r in etl.webapp.requests if r.url.path.endswith("/snapshots")]
    assert len(sent) == 2
    # Longer than the two minutes the webapp gives a check
    assert all(request.extensions["timeout"]["read"] > 120 for request in sent)
