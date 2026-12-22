"""`pull_greenhouse`, a board-pull task of DAG 1: the ETL pulls every watched Greenhouse board
in one request and submits it to the webapp as a complete snapshot, which stores its
postings."""

import gzip
import json
from typing import Any

import httpx2
import pytest
from conftest import ETL_TOKEN, Etl

from job_scout_etl import tasks
from job_scout_etl.webapp_api import WebappRefused

ETL = {"Authorization": f"Bearer {ETL_TOKEN}"}

GREENHOUSE_API = "boards-api.greenhouse.io"


# The webapp, set up as the user (and, for what the ETL would report, the ETL) would


async def support(user: httpx2.AsyncClient, *ats: str) -> None:
    """Report adapters for `ats`, as an ETL with those adapters would."""
    response = await user.post("/api/etl/adapters", json={"adapters": list(ats)}, headers=ETL)
    assert response.status_code == 200, response.text


async def watch(user: httpx2.AsyncClient, url: str) -> None:
    response = await user.post("/api/watchlist", json={"url": url})
    assert response.status_code == 201, response.text


async def watchlist(user: httpx2.AsyncClient) -> dict[str, dict[str, Any]]:
    """The Watchlist entries, by board."""
    response = await user.get("/api/watchlist")
    return {entry["ats_board"]: entry for entry in response.json()}


async def postings(user: httpx2.AsyncClient) -> dict[str, dict[str, Any]]:
    """The stored Job Postings, by title."""
    response = await user.get("/api/job-postings")
    return {posting["title"]: posting for posting in response.json()}


# Greenhouse's Job Board API, faked


def job(
    id: int,
    title: str = "Data Engineer",
    *,
    content: str = "&lt;p&gt;Build pipelines.&lt;/p&gt;",
    location: str | None = "New York, NY",
    company_name: str = "Acme",
    internal_job_id: int | None = 1,
    first_published: str | None = "2026-12-01T09:00:00-05:00",
) -> dict[str, Any]:
    """One job as `GET /v1/boards/{token}/jobs?content=true` lists it: `content` is its HTML
    description with the HTML entity-escaped, as Greenhouse sends it."""
    return {
        "id": id,
        "internal_job_id": internal_job_id,
        "title": title,
        "updated_at": "2026-12-10T12:00:00-05:00",
        "requisition_id": "R-1",
        "location": None if location is None else {"name": location},
        "absolute_url": f"https://job-boards.greenhouse.io/acme/jobs/{id}",
        "metadata": None,
        "data_compliance": [],
        "company_name": company_name,
        "first_published": first_published,
        "language": "en",
        "content": content,
        "departments": [],
        "offices": [],
    }


class FakeGreenhouse:
    """Greenhouse's Job Board API: each board's jobs, by token. A board given none is not
    found. A test can make a board's next requests fail, and reads the requests made."""

    def __init__(self, etl: Etl) -> None:
        self.jobs: dict[str, list[dict[str, Any]]] = {}
        self.names: dict[str, str] = {}
        self.scripted: dict[str, list[httpx2.Response | httpx2.TransportError]] = {}
        self.requests: list[httpx2.Request] = []
        etl.outside.serve(GREENHOUSE_API, self._handle)

    def board(self, token: str, *jobs: dict[str, Any], name: str = "Acme") -> None:
        self.jobs[token] = list(jobs)
        self.names[token] = name

    def answer_next(self, token: str, *answers: httpx2.Response | httpx2.TransportError) -> None:
        self.scripted.setdefault(token, []).extend(answers)

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        assert request.method == "GET"
        parts = request.url.path.split("/")  # "", "v1", "boards", token[, "jobs"]
        assert parts[:3] == ["", "v1", "boards"], request.url
        token = parts[3]
        if self.scripted.get(token):
            answer = self.scripted[token].pop(0)
            if isinstance(answer, httpx2.TransportError):
                raise answer
            return answer
        if token not in self.jobs:
            return httpx2.Response(404, json={"status": 404, "error": "Job not found"})
        if parts[4:] == ["jobs"]:
            jobs = self.jobs[token]
            return httpx2.Response(200, json={"jobs": jobs, "meta": {"total": len(jobs)}})
        assert parts[4:] == [], request.url
        return httpx2.Response(200, json={"name": self.names[token], "content": "<p>Hi</p>"})


@pytest.fixture
def greenhouse(etl: Etl) -> FakeGreenhouse:
    return FakeGreenhouse(etl)


async def pull(etl: Etl) -> tasks.BoardPulls:
    return await tasks.pull_greenhouse(etl.settings, transport=etl.transport)


# Pulling the boards


async def test_every_watched_greenhouse_board_is_pulled_and_its_postings_stored(
    etl: Etl, user: httpx2.AsyncClient, greenhouse: FakeGreenhouse
) -> None:
    await support(user, "greenhouse")
    await watch(user, "https://job-boards.greenhouse.io/acme")
    greenhouse.board(
        "acme",
        job(
            101,
            "  Data Engineer \n",
            location=" New York, NY ",
            content="&lt;p&gt;Build pipelines.&lt;/p&gt;",
            company_name="Acme Corp",
        ),
        job(102, "Staff Software Engineer", location=None),
    )

    pulled = await pull(etl)

    assert pulled == tasks.BoardPulls(boards=1, failed=0)
    stored = await postings(user)
    assert set(stored) == {"Data Engineer", "Staff Software Engineer"}
    data = stored["Data Engineer"]
    assert data["source"] == "greenhouse"
    assert data["company"] == "Acme Corp"
    assert data["location_text"] == "New York, NY"
    assert data["workplace_type"] is None
    assert data["description"] == "Build pipelines."
    assert data["url"] == "https://job-boards.greenhouse.io/acme/jobs/101"
    assert data["ats_published_at"] == "2026-12-01T14:00:00Z"
    assert stored["Staff Software Engineer"]["location_text"] is None
    entry = (await watchlist(user))["acme"]
    assert entry["verified"] is True
    assert entry["last_pull_status"] == "ok"
    assert entry["company_name"] == "Acme Corp"
    # One request for the whole board, with the descriptions
    assert [str(r.url) for r in greenhouse.requests] == [
        "https://boards-api.greenhouse.io/v1/boards/acme/jobs?content=true"
    ]


async def test_the_snapshot_is_sent_gzip_compressed_and_complete(
    etl: Etl, user: httpx2.AsyncClient, greenhouse: FakeGreenhouse
) -> None:
    await support(user, "greenhouse")
    await watch(user, "https://job-boards.greenhouse.io/acme")
    greenhouse.board("acme", job(101))

    await pull(etl)

    [sent] = [r for r in etl.webapp.requests if r.url.path == "/api/etl/boards/snapshots"]
    assert sent.headers["Content-Encoding"] == "gzip"
    snapshot = json.loads(gzip.decompress(sent.content))
    assert snapshot["ats"] == "greenhouse"
    assert snapshot["ats_board"] == "acme"
    assert snapshot["complete"] is True
    assert snapshot["includes_descriptions"] is True
    [posting] = snapshot["postings"]
    assert posting["ats_posting_id"] == "101"
    assert posting["raw_payload"] == job(101)  # the job as Greenhouse sent it


async def test_posts_of_one_job_stay_separate_and_prospect_posts_are_kept(
    etl: Etl, user: httpx2.AsyncClient, greenhouse: FakeGreenhouse
) -> None:
    await support(user, "greenhouse")
    await watch(user, "https://job-boards.greenhouse.io/acme")
    greenhouse.board(
        "acme",
        # One job posted twice, in two cities
        job(201, "Data Engineer", location="New York, NY", internal_job_id=7),
        job(202, "Data Engineer", location="Austin, TX", internal_job_id=7),
        # A prospect post, which belongs to no job
        job(203, "Future Opportunities", internal_job_id=None),
    )

    await pull(etl)

    response = await user.get("/api/job-postings")
    assert sorted((p["title"], p["location_text"]) for p in response.json()) == [
        ("Data Engineer", "Austin, TX"),
        ("Data Engineer", "New York, NY"),
        ("Future Opportunities", "New York, NY"),
    ]


@pytest.mark.parametrize(
    "url",
    [
        "https://job-boards.greenhouse.io/acme",
        "https://boards.greenhouse.io/acme/jobs/101",
        "https://boards.greenhouse.io/embed/job_board?for=acme",
        "https://job-boards.greenhouse.io/embed/job_app?for=acme&token=101",
    ],
    ids=["job-boards", "boards", "embedded-board", "embedded-posting"],
)
async def test_a_board_watched_from_any_greenhouse_url_is_pulled_by_its_token(
    etl: Etl, user: httpx2.AsyncClient, greenhouse: FakeGreenhouse, url: str
) -> None:
    await support(user, "greenhouse")
    await watch(user, url)
    greenhouse.board("acme", job(101))

    await pull(etl)

    assert [r.url.path for r in greenhouse.requests] == ["/v1/boards/acme/jobs"]
    assert set(await postings(user)) == {"Data Engineer"}


async def test_only_greenhouse_boards_are_pulled(
    etl: Etl, user: httpx2.AsyncClient, greenhouse: FakeGreenhouse
) -> None:
    await support(user, "greenhouse", "lever")
    await watch(user, "https://jobs.lever.co/initech")
    await watch(user, "https://job-boards.greenhouse.io/acme")
    greenhouse.board("acme", job(101))

    pulled = await pull(etl)

    assert pulled == tasks.BoardPulls(boards=1, failed=0)
    assert (await watchlist(user))["initech"]["last_pull_status"] is None


async def test_with_no_greenhouse_board_watched_nothing_is_pulled(
    etl: Etl, user: httpx2.AsyncClient, greenhouse: FakeGreenhouse
) -> None:
    pulled = await pull(etl)

    assert pulled == tasks.BoardPulls(boards=0, failed=0)
    assert greenhouse.requests == []


# The descriptions, as plain text

RICH = (
    "<h2>About Acme</h2>"
    "<p>We build <strong>rockets</strong>&nbsp;&amp; <a href='https://acme.test'>more</a>."
    "</p>\n<p>Line one<br>line two</p>"
    "<h3>What you'll do</h3>"
    "<ul><li>Design   systems</li><li><p>Ship code</p></li>"
    "<li>Mentor<ul><li>juniors</li><li>peers</li></ul></li></ul>"
    "<p>Steps:</p><ol><li>Apply</li><li>Interview</li></ol>"
    "<div><span>Pay: $150,000 &ndash; $200,000 USD</span></div>"
    "<script>track()</script><style>p {}</style><!-- hidden -->"
    "<p>Fran&ccedil;ais &#8212; caf&eacute; &quot;ok&quot; &lt;3</p>"
    "<p>   </p>"
)

RICH_TEXT = (
    "About Acme\n\n"
    "We build rockets & more.\n\n"
    "Line one\nline two\n\n"
    "What you'll do\n\n"
    "- Design systems\n- Ship code\n- Mentor\n  - juniors\n  - peers\n\n"
    "Steps:\n\n"
    "1. Apply\n2. Interview\n\n"
    "Pay: $150,000 – $200,000 USD\n\n"
    'Français — café "ok" <3'
)


async def test_a_description_becomes_plain_text_with_its_headings_paragraphs_and_lists(
    etl: Etl, user: httpx2.AsyncClient, greenhouse: FakeGreenhouse
) -> None:
    await support(user, "greenhouse")
    await watch(user, "https://job-boards.greenhouse.io/acme")
    # Greenhouse escapes the HTML's own entities too: `&amp;` arrives as `&amp;amp;`
    greenhouse.board("acme", job(101, content=html_escape(RICH)))

    await pull(etl)

    assert (await postings(user))["Data Engineer"]["description"] == RICH_TEXT


@pytest.mark.parametrize(
    ("content", "text"),
    [
        ("", ""),
        ("Just text, no tags", "Just text, no tags"),
        ("<p>One</p><p>Two</p>", "One\n\nTwo"),
        ("<div><p>Nested</p><p>blocks</p></div>", "Nested\n\nblocks"),
        ("<ul><li></li><li>Only item</li></ul>", "- Only item"),
        ("<pre>  keep\n    this</pre>", "  keep\n    this"),
        (
            "<table><tr><td>Base</td><td>$1</td></tr><tr><td>Bonus</td></tr></table>",
            "Base $1\n\nBonus",
        ),
        ("<p>Unclosed <b>bold", "Unclosed bold"),
        (
            "<html><head><title>Acme</title><body><h1>Data Engineer</h1><p>Do things</p>",
            "Data Engineer\n\nDo things",
        ),
        (
            "<head><meta charset='utf-8'><title>Acme</title><h1>Data Engineer</h1>",
            "Data Engineer",
        ),
        ("<html><head><title>Acme</title>Build pipelines.</html>", "Build pipelines."),
        (
            "<html><head><title>Acme</title>Visa sponsorship unavailable.<p>Apply now</p></html>",
            "Visa sponsorship unavailable.\n\nApply now",
        ),
        (
            "<html><head><title>Acme</title><template><p>Hidden text</p></template></head>"
            "<body><p>Build pipelines.</p></body></html>",
            "Build pipelines.",
        ),
        (
            "<p>We build <noscript><p>Enable JS</p></noscript> great tools.</p>",
            "We build great tools.",
        ),
        ("<ol><li>One</li><noscript><li>Hidden</li></noscript><li>Two</li></ol>", "1. One\n2. Two"),
        ("<template><pre>x</template><p>  hello   world</p>", "hello world"),
        ("<noscript><ul><li>Enable JS</noscript><p>Actual description.</p>", "Actual description."),
    ],
    ids=[
        "empty",
        "text",
        "paragraphs",
        "nested-blocks",
        "empty-item",
        "pre",
        "table",
        "broken",
        "head-left-open-before-body",
        "head-left-open",
        "head-left-open-before-text",
        "head-left-open-before-text-and-a-block",
        "block-in-a-template-in-the-head",
        "tags-in-noscript",
        "items-in-noscript",
        "pre-in-template",
        "list-in-noscript",
    ],
)
async def test_every_description_is_converted_in_full(
    etl: Etl, user: httpx2.AsyncClient, greenhouse: FakeGreenhouse, content: str, text: str
) -> None:
    await support(user, "greenhouse")
    await watch(user, "https://job-boards.greenhouse.io/acme")
    greenhouse.board("acme", job(101, content=html_escape(content)))

    await pull(etl)

    assert (await postings(user))["Data Engineer"]["description"] == text


async def test_a_long_description_is_kept_whole(
    etl: Etl, user: httpx2.AsyncClient, greenhouse: FakeGreenhouse
) -> None:
    await support(user, "greenhouse")
    await watch(user, "https://job-boards.greenhouse.io/acme")
    paragraphs = [f"Paragraph {i} " + "word " * 200 for i in range(60)]
    greenhouse.board(
        "acme", job(101, content=html_escape("".join(f"<p>{p}</p>" for p in paragraphs)))
    )

    await pull(etl)

    stored = (await postings(user))["Data Engineer"]["description"]
    assert stored == "\n\n".join(p.strip() for p in paragraphs)


def html_escape(markup: str) -> str:
    """HTML as Greenhouse sends it in `content`: entity-escaped."""
    return (
        markup.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


# A failed pull


async def test_a_board_that_fails_is_reported_and_the_others_are_still_pulled(
    etl: Etl, user: httpx2.AsyncClient, greenhouse: FakeGreenhouse
) -> None:
    await support(user, "greenhouse")
    await watch(user, "https://job-boards.greenhouse.io/gone")  # no longer on Greenhouse
    await watch(user, "https://job-boards.greenhouse.io/acme")
    greenhouse.board("acme", job(101))

    pulled = await pull(etl)

    assert pulled == tasks.BoardPulls(boards=2, failed=1)
    entries = await watchlist(user)
    assert entries["gone"]["last_pull_status"] == "failed"
    assert entries["gone"]["last_pull_error"].startswith("Greenhouse answered 404")
    assert entries["gone"]["verified"] is False
    assert entries["acme"]["last_pull_status"] == "ok"
    assert set(await postings(user)) == {"Data Engineer"}


@pytest.mark.parametrize(
    "failure",
    [
        httpx2.Response(503, text="Service Unavailable"),
        httpx2.Response(502),
        httpx2.ConnectError("Connection refused"),
        httpx2.ReadTimeout("Timed out"),
    ],
    ids=["503", "502", "connection-refused", "timeout"],
)
async def test_a_request_greenhouse_could_not_answer_is_retried(
    etl: Etl,
    user: httpx2.AsyncClient,
    greenhouse: FakeGreenhouse,
    failure: httpx2.Response | httpx2.TransportError,
) -> None:
    await support(user, "greenhouse")
    await watch(user, "https://job-boards.greenhouse.io/acme")
    greenhouse.board("acme", job(101))
    greenhouse.answer_next("acme", failure, failure)

    pulled = await pull(etl)

    assert pulled == tasks.BoardPulls(boards=1, failed=0)
    assert len(greenhouse.requests) == 3
    assert set(await postings(user)) == {"Data Engineer"}


async def test_a_board_greenhouse_still_cannot_answer_after_the_last_attempt_fails(
    etl: Etl, user: httpx2.AsyncClient, greenhouse: FakeGreenhouse
) -> None:
    await support(user, "greenhouse")
    await watch(user, "https://job-boards.greenhouse.io/acme")
    greenhouse.board("acme", job(101))
    greenhouse.answer_next("acme", *[httpx2.ConnectError("Connection refused")] * 3)

    pulled = await pull(etl)

    assert pulled == tasks.BoardPulls(boards=1, failed=1)
    entry = (await watchlist(user))["acme"]
    assert entry["last_pull_status"] == "failed"
    assert entry["last_pull_error"] == "Greenhouse could not be reached: ConnectError"


async def test_a_board_greenhouse_keeps_rate_limiting_is_reported_rate_limited(
    etl: Etl, user: httpx2.AsyncClient, greenhouse: FakeGreenhouse
) -> None:
    await support(user, "greenhouse")
    await watch(user, "https://job-boards.greenhouse.io/acme")
    greenhouse.board("acme", job(101))
    greenhouse.answer_next("acme", *[httpx2.Response(429, text="Slow down")] * 3)

    pulled = await pull(etl)

    assert pulled == tasks.BoardPulls(boards=1, failed=1)
    entry = (await watchlist(user))["acme"]
    assert entry["last_pull_status"] == "rate_limited"
    assert entry["last_pull_error"] == "Greenhouse answered 429: Slow down"


@pytest.mark.parametrize(
    "answer",
    [
        httpx2.Response(200, text="<html>Down for maintenance</html>"),
        httpx2.Response(200, json={"jobs": "none"}),
        httpx2.Response(200, json={"jobs": [{"title": "No id"}]}),
        httpx2.Response(200, json={"jobs": [{**job(101), "location": "New York"}]}),
    ],
    ids=["not-json", "no-list", "no-id", "location-not-an-object"],
)
async def test_an_answer_of_an_unknown_shape_fails_the_pull(
    etl: Etl, user: httpx2.AsyncClient, greenhouse: FakeGreenhouse, answer: httpx2.Response
) -> None:
    await support(user, "greenhouse")
    await watch(user, "https://job-boards.greenhouse.io/acme")
    greenhouse.board("acme", job(101))
    greenhouse.answer_next("acme", answer)

    pulled = await pull(etl)

    assert pulled == tasks.BoardPulls(boards=1, failed=1)
    entry = (await watchlist(user))["acme"]
    assert entry["last_pull_status"] == "failed"
    assert entry["last_pull_error"].startswith("Greenhouse answered with")
    assert await postings(user) == {}


async def test_a_snapshot_the_webapp_refuses_is_reported_as_a_failed_pull(
    etl: Etl, user: httpx2.AsyncClient, greenhouse: FakeGreenhouse
) -> None:
    await support(user, "greenhouse")
    await watch(user, "https://job-boards.greenhouse.io/acme")
    await watch(user, "https://job-boards.greenhouse.io/globex")
    greenhouse.board("acme", job(101))
    greenhouse.board("globex", job(301, "Platform Engineer"))
    etl.webapp.fail_next(422, path="/api/etl/boards/snapshots")

    pulled = await pull(etl)

    assert pulled == tasks.BoardPulls(boards=2, failed=1)
    entries = await watchlist(user)
    assert entries["acme"]["last_pull_status"] == "failed"
    assert entries["acme"]["last_pull_error"].startswith("The webapp refused the snapshot (422)")
    assert entries["globex"]["last_pull_status"] == "ok"


@pytest.mark.parametrize(
    "failures",
    [[429] * 3, [401], [403]],
    ids=["rate-limited", "credential-refused", "forbidden"],
)
async def test_a_refusal_that_is_not_about_the_board_fails_the_task(
    etl: Etl, user: httpx2.AsyncClient, greenhouse: FakeGreenhouse, failures: list[int]
) -> None:
    await support(user, "greenhouse")
    await watch(user, "https://job-boards.greenhouse.io/acme")
    greenhouse.board("acme", job(101))
    etl.webapp.fail_next(*failures, path="/api/etl/boards/snapshots")

    with pytest.raises(WebappRefused) as refused:
        await pull(etl)

    assert refused.value.status_code == failures[0]
    assert (await watchlist(user))["acme"]["last_pull_status"] is None  # not the board's fault


async def test_a_board_whose_answer_the_etl_cannot_read_fails_alone(
    etl: Etl, user: httpx2.AsyncClient, greenhouse: FakeGreenhouse
) -> None:
    await support(user, "greenhouse")
    await watch(user, "https://job-boards.greenhouse.io/acme")
    await watch(user, "https://job-boards.greenhouse.io/globex")
    # An entity too long for Python to read as a number
    greenhouse.board("acme", job(101, content="&amp;#" + "9" * 5000 + ";"))
    greenhouse.board("globex", job(301, "Platform Engineer"))

    pulled = await pull(etl)

    assert pulled == tasks.BoardPulls(boards=2, failed=1)
    entries = await watchlist(user)
    assert entries["acme"]["last_pull_status"] == "failed"
    assert entries["acme"]["last_pull_error"].startswith("The ETL could not read the board")
    assert entries["globex"]["last_pull_status"] == "ok"


async def test_a_webapp_that_cannot_answer_fails_the_task(
    etl: Etl, user: httpx2.AsyncClient, greenhouse: FakeGreenhouse
) -> None:
    await support(user, "greenhouse")
    await watch(user, "https://job-boards.greenhouse.io/acme")
    greenhouse.board("acme", job(101))
    etl.webapp.fail_next(503, 503, 503, path="/api/etl/boards/snapshots")

    with pytest.raises(WebappRefused) as refused:
        await pull(etl)

    assert refused.value.status_code == 503


async def test_a_retried_snapshot_is_stored_once(
    etl: Etl, user: httpx2.AsyncClient, greenhouse: FakeGreenhouse
) -> None:
    await support(user, "greenhouse")
    await watch(user, "https://job-boards.greenhouse.io/acme")
    greenhouse.board("acme", job(101))
    # Stored, but the answer is lost: the retry sends the same pull again
    etl.webapp.fail_next(httpx2.ReadTimeout("Timed out"), path="/api/etl/boards/snapshots")

    pulled = await pull(etl)

    assert pulled == tasks.BoardPulls(boards=1, failed=0)
    sent = [r for r in etl.webapp.requests if r.url.path == "/api/etl/boards/snapshots"]
    assert len(sent) == 2
    pull_ids = {json.loads(gzip.decompress(r.content))["pull_id"] for r in sent}
    assert len(pull_ids) == 1
    assert len(await postings(user)) == 1


# What a pull changes


async def test_a_posting_gone_from_the_board_closes_and_one_back_reopens(
    etl: Etl, user: httpx2.AsyncClient, greenhouse: FakeGreenhouse
) -> None:
    await support(user, "greenhouse")
    await watch(user, "https://job-boards.greenhouse.io/acme")
    greenhouse.board("acme", job(101), job(102, "Platform Engineer"))
    await pull(etl)

    greenhouse.board("acme", job(102, "Platform Engineer"))
    await pull(etl)
    assert (await postings(user))["Data Engineer"]["closed_at"] is not None

    greenhouse.board("acme", job(101), job(102, "Platform Engineer"))
    await pull(etl)
    assert (await postings(user))["Data Engineer"]["closed_at"] is None


async def test_a_board_that_sends_fewer_jobs_than_it_counts_closes_nothing(
    etl: Etl, user: httpx2.AsyncClient, greenhouse: FakeGreenhouse
) -> None:
    await support(user, "greenhouse")
    await watch(user, "https://job-boards.greenhouse.io/acme")
    greenhouse.board("acme", job(101), job(102, "Platform Engineer"))
    await pull(etl)

    cut_short = {"jobs": [job(102, "Platform Engineer")], "meta": {"total": 2}}
    greenhouse.answer_next("acme", httpx2.Response(200, json=cut_short))
    pulled = await pull(etl)

    assert pulled == tasks.BoardPulls(boards=1, failed=0)
    assert (await postings(user))["Data Engineer"]["closed_at"] is None


@pytest.mark.parametrize("content", ["missing", None], ids=["missing", "null"])
async def test_a_job_without_its_description_is_left_out_and_keeps_the_one_stored(
    etl: Etl, user: httpx2.AsyncClient, greenhouse: FakeGreenhouse, content: str | None
) -> None:
    await support(user, "greenhouse")
    await watch(user, "https://job-boards.greenhouse.io/acme")
    greenhouse.board("acme", job(101), job(102, "Platform Engineer"))
    await pull(etl)

    undescribed = job(101)
    if content == "missing":
        del undescribed["content"]
    else:
        undescribed["content"] = None
    greenhouse.board("acme", undescribed, job(102, "Platform Engineer"))
    pulled = await pull(etl)

    assert pulled == tasks.BoardPulls(boards=1, failed=0)
    data = (await postings(user))["Data Engineer"]
    assert data["description"] == "Build pipelines."
    assert data["closed_at"] is None


async def test_a_job_without_a_title_is_left_out_and_closes_nothing(
    etl: Etl, user: httpx2.AsyncClient, greenhouse: FakeGreenhouse
) -> None:
    await support(user, "greenhouse")
    await watch(user, "https://job-boards.greenhouse.io/acme")
    greenhouse.board("acme", job(101), job(102, "Platform Engineer"))
    await pull(etl)

    # A title of nothing but characters that cannot be stored is none either
    greenhouse.board("acme", job(101, "   "), job(102, "\x00 "), job(103, "Platform Engineer"))
    pulled = await pull(etl)

    assert pulled == tasks.BoardPulls(boards=1, failed=0)
    assert (await postings(user))["Data Engineer"]["closed_at"] is None


async def test_characters_that_cannot_be_stored_are_left_out_and_keep_nothing_out(
    etl: Etl, user: httpx2.AsyncClient, greenhouse: FakeGreenhouse
) -> None:
    await support(user, "greenhouse")
    await watch(user, "https://job-boards.greenhouse.io/acme")
    # Half an emoji, as JSON can escape it, and a NUL
    raw = json.dumps(
        {"jobs": [job(101, "Data\x00 Engineer", content="&lt;p&gt;Fun \ud83d&lt;/p&gt;")]}
    )
    greenhouse.answer_next("acme", httpx2.Response(200, content=raw.encode()))

    pulled = await pull(etl)

    assert pulled == tasks.BoardPulls(boards=1, failed=0)
    assert (await postings(user))["Data Engineer"]["description"] == "Fun"


# The company's name


async def test_the_company_is_named_from_the_jobs_without_asking_the_board(
    etl: Etl, user: httpx2.AsyncClient, greenhouse: FakeGreenhouse
) -> None:
    await support(user, "greenhouse")
    await watch(user, "https://job-boards.greenhouse.io/acme")
    greenhouse.board("acme", job(101, company_name="Acme Rockets"), name="Not asked")

    await pull(etl)

    assert (await watchlist(user))["acme"]["company_name"] == "Acme Rockets"
    assert [r.url.path for r in greenhouse.requests] == ["/v1/boards/acme/jobs"]


@pytest.mark.parametrize("jobs", [[], [job(101, company_name="")]], ids=["empty", "unnamed"])
async def test_an_unverified_board_whose_jobs_name_no_company_is_asked_its_name(
    etl: Etl, user: httpx2.AsyncClient, greenhouse: FakeGreenhouse, jobs: list[dict[str, Any]]
) -> None:
    await support(user, "greenhouse")
    await watch(user, "https://job-boards.greenhouse.io/acme")
    greenhouse.board("acme", *jobs, name="Acme Rockets")

    await pull(etl)

    assert (await watchlist(user))["acme"]["company_name"] == "Acme Rockets"
    assert [r.url.path for r in greenhouse.requests] == [
        "/v1/boards/acme/jobs",
        "/v1/boards/acme",
    ]


async def test_a_verified_board_is_never_asked_its_name(
    etl: Etl, user: httpx2.AsyncClient, greenhouse: FakeGreenhouse
) -> None:
    await support(user, "greenhouse")
    await watch(user, "https://job-boards.greenhouse.io/acme")
    greenhouse.board("acme", job(101, company_name="Acme Rockets"))
    await pull(etl)  # verifies it
    greenhouse.requests.clear()

    greenhouse.board("acme", job(101, company_name=""), name="Renamed")
    await pull(etl)

    assert [r.url.path for r in greenhouse.requests] == ["/v1/boards/acme/jobs"]
    assert (await watchlist(user))["acme"]["company_name"] == "Acme Rockets"


async def test_a_board_name_greenhouse_does_not_give_fails_nothing(
    etl: Etl, user: httpx2.AsyncClient, greenhouse: FakeGreenhouse
) -> None:
    await support(user, "greenhouse")
    await watch(user, "https://job-boards.greenhouse.io/acme-corp")
    greenhouse.board("acme-corp", job(101, company_name=""))
    # The jobs answer at once; the board's name never comes
    greenhouse.answer_next(
        "acme-corp",
        httpx2.Response(200, json={"jobs": [job(101, company_name="")], "meta": {"total": 1}}),
        *[httpx2.Response(500)] * 3,
    )

    pulled = await pull(etl)

    assert pulled == tasks.BoardPulls(boards=1, failed=0)
    entry = (await watchlist(user))["acme-corp"]
    assert entry["last_pull_status"] == "ok"
    assert entry["company_name"] == "Acme Corp"  # from the board's slug, as before


async def test_a_company_the_user_renamed_keeps_its_name(
    etl: Etl, user: httpx2.AsyncClient, greenhouse: FakeGreenhouse
) -> None:
    await support(user, "greenhouse")
    await watch(user, "https://job-boards.greenhouse.io/acme")
    entry = (await watchlist(user))["acme"]
    renamed = await user.patch(f"/api/watchlist/{entry['id']}", json={"company_name": "ACME"})
    assert renamed.status_code == 200, renamed.text
    greenhouse.board("acme", job(101, company_name="Acme Rockets"))

    await pull(etl)

    assert (await postings(user))["Data Engineer"]["company"] == "ACME"
