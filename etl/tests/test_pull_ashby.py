"""`pull_ashby`, a board-pull task of DAG 1: the ETL pulls every watched Ashby board in one
request, pay included, and submits it to the webapp as a complete snapshot, which stores its
postings."""

import gzip
import json
from typing import Any

import httpx2
import pytest
from conftest import Etl, postings, support, watch, watchlist

from job_scout_etl import tasks

ASHBY_API = "api.ashbyhq.com"

# Ashby's job posting API, faked


def posting_id(n: int) -> str:
    return f"00000000-0000-4000-8000-{n:012d}"


def job(
    n: int,
    title: str = "Data Engineer",
    *,
    location: str | None = "New York, NY",
    secondary: tuple[str, ...] = (),
    workplace_type: str | None = "Hybrid",
    is_remote: bool = True,
    description: str | None = "<p>Build pipelines.</p>",
    published_at: str | None = "2026-12-01T14:00:00.000+00:00",
    compensation: dict[str, Any] | None = None,
    is_listed: bool = True,
    board: str = "acme",
) -> dict[str, Any]:
    """One job as `GET /posting-api/job-board/{name}?includeCompensation=true` lists it."""
    return {
        "id": posting_id(n),
        "title": title,
        "department": "Engineering",
        "team": "Data",
        "employmentType": "FullTime",
        "location": location,
        "secondaryLocations": [
            {"location": name, "address": {"postalAddress": {"addressLocality": name}}}
            for name in secondary
        ],
        "publishedAt": published_at,
        "isListed": is_listed,
        "isRemote": is_remote,
        "workplaceType": workplace_type,
        "address": {"postalAddress": {"addressLocality": "New York"}},
        "jobUrl": f"https://jobs.ashbyhq.com/{board}/{posting_id(n)}",
        "applyUrl": f"https://jobs.ashbyhq.com/{board}/{posting_id(n)}/application",
        "descriptionHtml": description,
        "descriptionPlain": "Build pipelines.",
        "shouldDisplayCompensationOnJobPostings": compensation is not None,
        **({} if compensation is None else {"compensation": compensation}),
    }


def salary(
    summary: str | None = "$81K – $87K",
    *,
    minimum: float | None = 81000,
    maximum: float | None = 87000,
    currency: str | None = "USD",
    interval: str = "1 YEAR",
    kind: str = "Salary",
) -> dict[str, Any]:
    """One part of a pay zone, as Ashby lists it."""
    return {
        "id": "c-1",
        "summary": summary,
        "compensationType": kind,
        "interval": interval,
        "currencyCode": currency,
        "minValue": minimum,
        "maxValue": maximum,
    }


def equity(minimum: float, maximum: float) -> dict[str, Any]:
    """A share of the company, as a percentage, with no summary of its own."""
    return salary(
        None,
        minimum=minimum,
        maximum=maximum,
        currency=None,
        interval="NONE",
        kind="EquityPercentage",
    )


def tier(
    summary: str | None, *components: dict[str, Any], title: str | None = None
) -> dict[str, Any]:
    """One pay zone, as Ashby lists it."""
    return {
        "id": "t-1",
        "tierSummary": summary,
        "title": title,
        "additionalInformation": None,
        "components": list(components),
    }


def pay(summary: str | None, *tiers: dict[str, Any]) -> dict[str, Any]:
    """A job's `compensation`, as `includeCompensation=true` adds it."""
    return {
        "compensationTierSummary": summary,
        "scrapeableCompensationSalarySummary": summary,
        "compensationTiers": list(tiers),
        "summaryComponents": [],
    }


class FakeAshby:
    """Ashby's job posting API: each board's jobs, by job board name. A board given none is
    not found. A test can make a board's next requests fail, and reads the requests made."""

    def __init__(self, etl: Etl) -> None:
        self.jobs: dict[str, list[dict[str, Any]]] = {}
        self.scripted: dict[str, list[httpx2.Response | httpx2.TransportError]] = {}
        self.requests: list[httpx2.Request] = []
        etl.outside.serve(ASHBY_API, self._handle)

    def board(self, name: str, *jobs: dict[str, Any]) -> None:
        self.jobs[name] = list(jobs)

    def answer_next(self, name: str, *answers: httpx2.Response | httpx2.TransportError) -> None:
        self.scripted.setdefault(name, []).extend(answers)

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        assert request.method == "GET"
        parts = request.url.path.split("/")  # "", "posting-api", "job-board", name
        assert parts[:3] == ["", "posting-api", "job-board"] and len(parts) == 4, request.url
        name = parts[3]
        if self.scripted.get(name):
            answer = self.scripted[name].pop(0)
            if isinstance(answer, httpx2.TransportError):
                raise answer
            return answer
        if name not in self.jobs:
            return httpx2.Response(404, text="Not Found")
        return httpx2.Response(200, json={"apiVersion": "1", "jobs": self.jobs[name]})


@pytest.fixture
def ashby(etl: Etl) -> FakeAshby:
    return FakeAshby(etl)


async def pull(etl: Etl) -> tasks.BoardPulls:
    return await tasks.pull_ashby(etl.settings, transport=etl.transport)


async def watching(user: httpx2.AsyncClient, url: str = "https://jobs.ashbyhq.com/acme") -> None:
    await support(user, "ashby")
    await watch(user, url)


def description(stored: dict[str, dict[str, Any]], title: str = "Data Engineer") -> str:
    text = stored[title]["description"]
    assert isinstance(text, str)
    return text


# Pulling the boards


async def test_every_watched_ashby_board_is_pulled_and_its_postings_stored(
    etl: Etl, user: httpx2.AsyncClient, ashby: FakeAshby
) -> None:
    await watching(user)
    ashby.board(
        "acme",
        job(
            1,
            " Data Engineer \n",
            location=" New York, NY ",
            secondary=("Remote - US", "New York, NY", "Austin, TX", " Remote -  US "),
            workplace_type="Hybrid",
            description="<h2>About</h2><p>Build <b>pipelines</b>.</p><ul><li>SQL</li></ul>",
        ),
        job(2, "Staff Software Engineer", location=None, workplace_type=None),
    )

    pulled = await pull(etl)

    assert pulled == tasks.BoardPulls(boards=1, failed=0)
    stored = await postings(user)
    assert set(stored) == {"Data Engineer", "Staff Software Engineer"}
    data = stored["Data Engineer"]
    assert data["source"] == "ashby"
    assert data["company"] == "Acme"  # Ashby names no company: the entry's name stays
    # The location, then each secondary location not already named, in order
    assert data["location_text"] == "New York, NY; Remote - US; Austin, TX"
    assert data["workplace_type"] == "hybrid"
    assert data["description"] == "About\n\nBuild pipelines.\n\n- SQL"
    assert data["url"] == f"https://jobs.ashbyhq.com/acme/{posting_id(1)}"
    assert data["ats_published_at"] == "2026-12-01T14:00:00Z"
    assert stored["Staff Software Engineer"]["location_text"] is None
    assert stored["Staff Software Engineer"]["workplace_type"] is None
    entry = (await watchlist(user))["acme"]
    assert entry["verified"] is True
    assert entry["last_pull_status"] == "ok"
    assert entry["company_name"] == "Acme"
    # One request for the whole board, with the pay
    assert [str(r.url) for r in ashby.requests] == [
        "https://api.ashbyhq.com/posting-api/job-board/acme?includeCompensation=true"
    ]


async def test_the_snapshot_is_sent_gzip_compressed_and_complete(
    etl: Etl, user: httpx2.AsyncClient, ashby: FakeAshby
) -> None:
    await watching(user)
    ashby.board("acme", job(1))

    await pull(etl)

    [sent] = [r for r in etl.webapp.requests if r.url.path == "/api/etl/boards/snapshots"]
    assert sent.headers["Content-Encoding"] == "gzip"
    snapshot = json.loads(gzip.decompress(sent.content))
    assert snapshot["ats"] == "ashby"
    assert snapshot["ats_board"] == "acme"
    assert snapshot["complete"] is True
    assert snapshot["includes_descriptions"] is True
    assert snapshot["board_name"] is None
    [posting] = snapshot["postings"]
    assert posting["ats_posting_id"] == posting_id(1)
    assert posting["raw_payload"] == job(1)  # the job as Ashby sent it


async def test_a_board_is_pulled_by_its_job_board_name_lowercased(
    etl: Etl, user: httpx2.AsyncClient, ashby: FakeAshby
) -> None:
    await watching(user, f"https://jobs.ashbyhq.com/Acme.Labs/{posting_id(1)}/application")
    ashby.board("acme.labs", job(1, board="Acme.Labs"))

    pulled = await pull(etl)

    assert pulled == tasks.BoardPulls(boards=1, failed=0)
    assert [r.url.path for r in ashby.requests] == ["/posting-api/job-board/acme.labs"]
    assert set(await postings(user)) == {"Data Engineer"}


async def test_a_board_with_spaces_in_its_name_is_pulled_by_its_name_encoded(
    etl: Etl, user: httpx2.AsyncClient, ashby: FakeAshby
) -> None:
    await watching(user, "https://jobs.ashbyhq.com/solo%20funds")
    ashby.board("solo funds", job(1, board="solo%20funds"))

    pulled = await pull(etl)

    assert pulled == tasks.BoardPulls(boards=1, failed=0)
    assert [str(r.url) for r in ashby.requests] == [
        "https://api.ashbyhq.com/posting-api/job-board/solo%20funds?includeCompensation=true"
    ]
    assert set(await postings(user)) == {"Data Engineer"}
    assert (await watchlist(user))["solo funds"]["last_pull_status"] == "ok"


async def test_only_ashby_boards_are_pulled(
    etl: Etl, user: httpx2.AsyncClient, ashby: FakeAshby
) -> None:
    await support(user, "ashby", "greenhouse")
    await watch(user, "https://job-boards.greenhouse.io/initech")
    await watch(user, "https://jobs.ashbyhq.com/acme")
    ashby.board("acme", job(1))

    pulled = await pull(etl)

    assert pulled == tasks.BoardPulls(boards=1, failed=0)
    assert (await watchlist(user))["initech"]["last_pull_status"] is None


async def test_with_no_ashby_board_watched_nothing_is_pulled(etl: Etl, ashby: FakeAshby) -> None:
    pulled = await pull(etl)

    assert pulled == tasks.BoardPulls(boards=0, failed=0)
    assert ashby.requests == []


# The Envelope, mapped from each job


@pytest.mark.parametrize(
    ("workplace_type", "is_remote", "stored"),
    [
        ("OnSite", False, "onsite"),
        ("Remote", True, "remote"),
        ("Hybrid", True, "hybrid"),
        (None, True, None),  # `isRemote` is true for hybrid jobs too: never read
        (None, False, None),
        ("remote", True, None),  # only Ashby's own spelling
        ("Flexible", True, None),
    ],
    ids=["onsite", "remote", "hybrid", "null-remote", "null", "lowercase", "unknown"],
)
async def test_the_way_of_working_is_ashbys_workplace_type_alone(
    etl: Etl,
    user: httpx2.AsyncClient,
    ashby: FakeAshby,
    workplace_type: str | None,
    is_remote: bool,
    stored: str | None,
) -> None:
    await watching(user)
    ashby.board("acme", job(1, workplace_type=workplace_type, is_remote=is_remote))

    await pull(etl)

    assert (await postings(user))["Data Engineer"]["workplace_type"] == stored


@pytest.mark.parametrize(
    ("location", "secondary", "stored"),
    [
        ("New York, NY", (), "New York, NY"),
        (None, ("Austin, TX", "Remote"), "Austin, TX; Remote"),
        ("  ", ("", "Austin, TX", "Austin, TX"), "Austin, TX"),
        (None, (), None),
    ],
    ids=["primary-only", "secondary-only", "blank-and-repeated", "none"],
)
async def test_the_location_is_every_location_named_once_in_order(
    etl: Etl,
    user: httpx2.AsyncClient,
    ashby: FakeAshby,
    location: str | None,
    secondary: tuple[str, ...],
    stored: str | None,
) -> None:
    await watching(user)
    ashby.board("acme", job(1, location=location, secondary=secondary))

    await pull(etl)

    assert (await postings(user))["Data Engineer"]["location_text"] == stored


async def test_a_job_without_an_id_is_known_by_the_end_of_its_link(
    etl: Etl, user: httpx2.AsyncClient, ashby: FakeAshby
) -> None:
    await watching(user)
    unnamed = {**job(1), "jobUrl": f"https://jobs.ashbyhq.com/acme/{posting_id(9)}/"}
    del unnamed["id"]
    ashby.board("acme", unnamed)

    await pull(etl)

    [sent] = [r for r in etl.webapp.requests if r.url.path == "/api/etl/boards/snapshots"]
    [posting] = json.loads(gzip.decompress(sent.content))["postings"]
    assert posting["ats_posting_id"] == posting_id(9)


async def test_an_unlisted_job_is_not_on_the_board_and_closes(
    etl: Etl, user: httpx2.AsyncClient, ashby: FakeAshby
) -> None:
    await watching(user)
    ashby.board("acme", job(1), job(2, "Platform Engineer"))
    await pull(etl)

    ashby.board("acme", job(1, is_listed=False), job(2, "Platform Engineer"))
    pulled = await pull(etl)

    assert pulled == tasks.BoardPulls(boards=1, failed=0)
    stored = await postings(user)
    assert stored["Data Engineer"]["closed_at"] is not None
    assert stored["Platform Engineer"]["closed_at"] is None


async def test_an_unlisted_job_never_seen_is_not_stored(
    etl: Etl, user: httpx2.AsyncClient, ashby: FakeAshby
) -> None:
    await watching(user)
    ashby.board("acme", job(1, "Hidden Role", is_listed=False), job(2))

    await pull(etl)

    assert set(await postings(user)) == {"Data Engineer"}


@pytest.mark.parametrize("html", ["missing", None], ids=["missing", "null"])
async def test_a_job_without_its_description_is_left_out_and_keeps_the_one_stored(
    etl: Etl, user: httpx2.AsyncClient, ashby: FakeAshby, html: str | None
) -> None:
    await watching(user)
    ashby.board("acme", job(1), job(2, "Platform Engineer"))
    await pull(etl)

    undescribed = job(1)
    if html == "missing":
        del undescribed["descriptionHtml"]
    else:
        undescribed["descriptionHtml"] = None
    ashby.board("acme", undescribed, job(2, "Platform Engineer"))
    pulled = await pull(etl)

    assert pulled == tasks.BoardPulls(boards=1, failed=0)
    data = (await postings(user))["Data Engineer"]
    assert data["description"] == "Build pipelines."
    assert data["closed_at"] is None


async def test_a_job_without_a_title_is_left_out_and_closes_nothing(
    etl: Etl, user: httpx2.AsyncClient, ashby: FakeAshby
) -> None:
    await watching(user)
    ashby.board("acme", job(1), job(2, "Platform Engineer"))
    await pull(etl)

    ashby.board("acme", job(1, "   "), job(2, "Platform Engineer"))
    pulled = await pull(etl)

    assert pulled == tasks.BoardPulls(boards=1, failed=0)
    assert (await postings(user))["Data Engineer"]["closed_at"] is None


# The pay, as a Compensation section after the description


@pytest.mark.parametrize(
    ("compensation", "section"),
    [
        (
            pay(
                "$81K – $87K • 0.5% – 1.75%",
                tier("$81K – $87K • 0.5% – 1.75%", salary(), title="US"),
            ),
            "Compensation\n\n$81K – $87K • 0.5% – 1.75%",
        ),
        (
            pay(
                "$120K – $200K",
                tier("$150K – $200K", salary(), title="Zone A"),
                tier("$120K – $160K", salary(), title="Zone B"),
            ),
            "Compensation\n\n- Zone A: $150K – $200K\n- Zone B: $120K – $160K",
        ),
        (
            pay(None, tier(None, salary(), salary("0.5% – 1.75%", kind="EquityPercentage"))),
            "Compensation\n\n$81K – $87K • 0.5% – 1.75%",
        ),
        (
            pay(
                None,
                tier(
                    None,
                    salary(None),
                    salary(None, minimum=0.5, maximum=1.75, currency=None, kind="EquityPercentage"),
                    salary(None, minimum=45, maximum=None, interval="1 HOUR", kind="Bonus"),
                    salary(None, minimum=None, maximum=None, kind="Commission"),
                ),
            ),
            "Compensation\n\nSalary: USD 81,000 – 87,000 per year • Equity: 0.5 – 1.75% • "
            "Bonus: from USD 45 per hour • Commission",
        ),
        (
            pay(None, tier(None, salary(None, minimum=2500.5, maximum=2500.5, interval="2 WEEK"))),
            "Compensation\n\nSalary: USD 2,500.5 per 2 weeks",
        ),
        (
            # A small share of equity keeps every decimal Ashby gave: never rounded to 0%
            pay(None, tier(None, equity(0.001, 0.004)), tier(None, equity(0.0025, 0.0125))),
            "Compensation\n\n- Equity: 0.001 – 0.004%\n- Equity: 0.0025 – 0.0125%",
        ),
        (
            pay(None, tier(None, salary(None, minimum=1e-7, maximum=152_000.125))),
            "Compensation\n\nSalary: USD 0.0000001 – 152,000.125 per year",
        ),
    ],
    ids=[
        "one-zone",
        "several-zones",
        "component-summaries",
        "components-formatted",
        "one-amount",
        "small-equity",
        "every-decimal",
    ],
)
async def test_ashbys_pay_is_appended_as_a_compensation_section(
    etl: Etl,
    user: httpx2.AsyncClient,
    ashby: FakeAshby,
    compensation: dict[str, Any],
    section: str,
) -> None:
    await watching(user)
    ashby.board("acme", job(1, compensation=compensation))

    await pull(etl)

    assert description(await postings(user)) == f"Build pipelines.\n\n{section}"


@pytest.mark.parametrize(
    "compensation",
    [
        None,
        pay(None),
        pay("  ", tier(None), tier("", salary(None, minimum=None, maximum=None, kind=""))),
        {"compensationTiers": "none", "compensationTierSummary": 5},
        "$81K",
    ],
    ids=["none", "empty", "blank", "unknown-shape", "not-an-object"],
)
async def test_a_job_without_pay_keeps_its_description_as_it_is(
    etl: Etl, user: httpx2.AsyncClient, ashby: FakeAshby, compensation: object
) -> None:
    await watching(user)
    unpaid = job(1)
    if compensation is not None:
        unpaid["compensation"] = compensation
    ashby.board("acme", unpaid)

    pulled = await pull(etl)

    assert pulled == tasks.BoardPulls(boards=1, failed=0)
    assert description(await postings(user)) == "Build pipelines."


async def test_the_pay_of_a_job_with_an_empty_description_is_its_description(
    etl: Etl, user: httpx2.AsyncClient, ashby: FakeAshby
) -> None:
    await watching(user)
    ashby.board("acme", job(1, description="", compensation=pay("$81K – $87K")))

    await pull(etl)

    assert description(await postings(user)) == "Compensation\n\n$81K – $87K"


# A failed pull


async def test_a_board_that_fails_is_reported_and_the_others_are_still_pulled(
    etl: Etl, user: httpx2.AsyncClient, ashby: FakeAshby
) -> None:
    await support(user, "ashby")
    await watch(user, "https://jobs.ashbyhq.com/gone")  # no longer on Ashby
    await watch(user, "https://jobs.ashbyhq.com/acme")
    ashby.board("acme", job(1))

    pulled = await pull(etl)

    assert pulled == tasks.BoardPulls(boards=2, failed=1)
    entries = await watchlist(user)
    assert entries["gone"]["last_pull_status"] == "failed"
    assert entries["gone"]["last_pull_error"] == "Ashby answered 404: Not Found"
    assert entries["acme"]["last_pull_status"] == "ok"
    assert set(await postings(user)) == {"Data Engineer"}


async def test_a_request_ashby_could_not_answer_is_retried(
    etl: Etl, user: httpx2.AsyncClient, ashby: FakeAshby
) -> None:
    await watching(user)
    ashby.board("acme", job(1))
    ashby.answer_next("acme", httpx2.Response(503), httpx2.ConnectError("Connection refused"))

    pulled = await pull(etl)

    assert pulled == tasks.BoardPulls(boards=1, failed=0)
    assert len(ashby.requests) == 3
    assert set(await postings(user)) == {"Data Engineer"}


async def test_a_board_ashby_keeps_rate_limiting_is_reported_rate_limited(
    etl: Etl, user: httpx2.AsyncClient, ashby: FakeAshby
) -> None:
    await watching(user)
    ashby.board("acme", job(1))
    ashby.answer_next("acme", *[httpx2.Response(429, text="Slow down")] * 3)

    pulled = await pull(etl)

    assert pulled == tasks.BoardPulls(boards=1, failed=1)
    entry = (await watchlist(user))["acme"]
    assert entry["last_pull_status"] == "rate_limited"
    assert entry["last_pull_error"] == "Ashby answered 429: Slow down"


@pytest.mark.parametrize(
    "answer",
    [
        httpx2.Response(200, text="<html>Down for maintenance</html>"),
        httpx2.Response(200, json={"jobs": "none"}),
        httpx2.Response(200, json={"jobs": ["not a job"]}),
        httpx2.Response(200, json={"jobs": [{**job(1), "id": None, "jobUrl": None}]}),
        httpx2.Response(200, json={"jobs": [{**job(1), "title": 5}]}),
        httpx2.Response(200, json={"jobs": [{**job(1), "location": {"name": "NYC"}}]}),
        httpx2.Response(200, json={"jobs": [{**job(1), "secondaryLocations": "NYC"}]}),
        httpx2.Response(200, json={"jobs": [{**job(1), "descriptionHtml": ["<p>"]}]}),
    ],
    ids=[
        "not-json",
        "no-list",
        "job-not-an-object",
        "no-id",
        "title-not-text",
        "location-not-text",
        "secondary-not-a-list",
        "description-not-text",
    ],
)
async def test_an_answer_of_an_unknown_shape_fails_the_pull(
    etl: Etl, user: httpx2.AsyncClient, ashby: FakeAshby, answer: httpx2.Response
) -> None:
    await watching(user)
    ashby.answer_next("acme", answer)

    pulled = await pull(etl)

    assert pulled == tasks.BoardPulls(boards=1, failed=1)
    entry = (await watchlist(user))["acme"]
    assert entry["last_pull_status"] == "failed"
    assert entry["last_pull_error"].startswith("Ashby answered with")
    assert await postings(user) == {}
