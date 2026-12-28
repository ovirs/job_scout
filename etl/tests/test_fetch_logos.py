"""`fetch_logos`, the last task of DAG 1: each due company's logo, read from its board's public
page on its ATS and handed to the webapp, which serves it to the browser."""

import json
from datetime import timedelta
from typing import Any

import httpx2
import psycopg
import pytest
from conftest import WEBAPP, Etl, support, watch, watchlist
from job_scout.config import Settings

from job_scout_etl import tasks
from job_scout_etl.tasks import LogosFetched

PNG = b"\x89PNG\r\n\x1a\n" + b"a square icon"
JPEG = b"\xff\xd8\xff\xe0" + b"a wordmark"
WEBP = b"RIFF\x20\x00\x00\x00WEBPVP8 " + b"a banner"
SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
LIMIT = 512 * 1024

IMAGES = "images.test"
SQUARE = f"https://{IMAGES}/square"
WORDMARK = f"https://{IMAGES}/wordmark"

ASHBY, GREENHOUSE, LEVER = "jobs.ashbyhq.com", "job-boards.greenhouse.io", "jobs.lever.co"

type Answer = httpx2.Response | httpx2.TransportError


# Made-up board pages, with what each ATS's own have around the logo


def ashby_page(square: str | None = None, wordmark: str | None = None, **data: Any) -> str:
    organization = {
        "name": "Acme",
        "theme": {"logoWordmarkImageUrl": wordmark, "logoSquareImageUrl": square},
    }
    app_data = {"environment": "production", "organization": organization, **data}
    return (
        '<html><head><meta property="og:image" content="https://images.test/social" /></head>'
        f'<body><script nonce="x">\nwindow.__appData = {json.dumps(app_data)};\n'
        "window.other = {};</script></body></html>"
    )


FOOTER = '<a class="footer-logo-link" href="/"><img src="https://images.test/footer"></a>'


def og_image(url: str) -> str:
    return f'<head><meta property="og:image" content="{url}"/></head>'


def greenhouse_page(logo: str | None = None) -> str:
    """The layout with the logo in the page's header."""
    if logo is None:
        return f"<html><body><main>{FOOTER}</main></body></html>"
    return (
        f'<html>{og_image(logo)}<body><a href="https://acme.test" class="logo">'
        f'<img src="{logo}" alt="Acme Logo" class=""/></a><main>'
        f'<a href="/jobs/1"><img src="https://images.test/perks"/></a>{FOOTER}</main></body></html>'
    )


def greenhouse_page_with_cover(logo: str) -> str:
    """The layout with the logo above the list of jobs."""
    return (
        f'<html>{og_image(logo)}<body><div class="image-container">'
        f'<img src="{logo}" alt="Acme Logo" class="logo"/></div>{FOOTER}</body></html>'
    )


def lever_page(logo: str | None = None, banner: str = "") -> str:
    header = f'<a href="/acme" class="main-header-logo"><img alt="Acme logo" src="{logo}"></a>'
    return (
        f'<html>{og_image(banner)}<body><div class="main-header">{header if logo else ""}</div>'
        '<img alt="Lever logo" src="/img/lever-logo.svg" class="footer-logo"></body></html>'
    )


class FakePages:
    """The ATSs' public board pages, by `host/board`, and the images they show, by URL. What is
    not given answers 404. A test can script the next answers to a URL, and reads the requests
    made."""

    def __init__(self, etl: Etl) -> None:
        self.answers: dict[str, httpx2.Response] = {}
        self.scripted: dict[str, list[Answer]] = {}
        self.requests: list[str] = []
        for host in (ASHBY, GREENHOUSE, LEVER, IMAGES):
            etl.outside.serve(host, self._handle)

    def page(self, board: str, html: str) -> None:
        self.answers[f"https://{board}"] = httpx2.Response(200, html=html)

    def image(self, url: str, content: bytes, content_type: str = "image/png") -> None:
        self.answers[url] = httpx2.Response(
            200, content=content, headers={"Content-Type": content_type}
        )

    def answer_next(self, url: str, *answers: Answer) -> None:
        self.scripted.setdefault(url, []).extend(answers)

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        url = str(request.url)
        self.requests.append(url)
        if scripted := self.scripted.get(url):
            answer = scripted.pop(0)
            if isinstance(answer, httpx2.TransportError):
                raise answer
            return answer
        given = self.answers.get(url)
        if given is None:
            return httpx2.Response(404, text="Not found")
        return httpx2.Response(given.status_code, headers=given.headers, content=given.content)


@pytest.fixture
def pages(etl: Etl) -> FakePages:
    return FakePages(etl)


@pytest.fixture
async def acme(etl: Etl, user: httpx2.AsyncClient, pages: FakePages) -> FakePages:
    """Acme, watched on Lever, with a logo on its page."""
    await support(user, "greenhouse", "ashby", "lever")
    await watch(user, "https://jobs.lever.co/acme")
    pages.page(f"{LEVER}/acme", lever_page(SQUARE))
    pages.image(SQUARE, PNG)
    return pages


async def fetch(etl: Etl) -> LogosFetched:
    return await tasks.fetch_logos(etl.settings, transport=etl.transport)


async def shown(user: httpx2.AsyncClient, board: str = "acme") -> bytes | None:
    """The logo the browser is given for the company, or None."""
    url = (await watchlist(user))[board]["logo_url"]
    if url is None:
        return None
    response = await user.get(url)
    assert response.status_code == 200
    return response.content


def days_pass(settings: Settings, days: int) -> None:
    with psycopg.connect(settings.database_url) as conn:
        conn.execute(
            "UPDATE watchlist_logos SET checked_at = checked_at - %s", (timedelta(days=days),)
        )


# Where each ATS shows the logo


@pytest.mark.parametrize(
    ("board", "page", "logo"),
    [
        (f"{ASHBY}/acme", ashby_page(square=SQUARE, wordmark=WORDMARK), PNG),
        (f"{ASHBY}/acme", ashby_page(wordmark=WORDMARK), JPEG),
        (f"{ASHBY}/acme", ashby_page(), None),
        (f"{ASHBY}/acme", ashby_page(organization=None), None),
        (f"{ASHBY}/acme", ashby_page(organization={"theme": None}), None),
        (f"{GREENHOUSE}/acme", greenhouse_page(SQUARE), PNG),
        (f"{GREENHOUSE}/acme", greenhouse_page_with_cover(SQUARE), PNG),
        (f"{GREENHOUSE}/acme", greenhouse_page(), None),
        (f"{LEVER}/acme", lever_page(SQUARE, banner=WORDMARK), PNG),
        (f"{LEVER}/acme", lever_page(banner=WORDMARK), JPEG),
        (f"{LEVER}/acme", lever_page(), None),
    ],
    ids=[
        "ashby-square",
        "ashby-wordmark",
        "ashby-none",
        "ashby-no-organization",
        "ashby-no-theme",
        "greenhouse-header",
        "greenhouse-cover",
        "greenhouse-none",
        "lever-header",
        "lever-banner",
        "lever-none",
    ],
)
async def test_the_logo_is_read_from_the_boards_page(
    etl: Etl,
    user: httpx2.AsyncClient,
    pages: FakePages,
    board: str,
    page: str,
    logo: bytes | None,
) -> None:
    await support(user, "greenhouse", "ashby", "lever")
    await watch(user, f"https://{board}")
    pages.page(board, page)
    pages.image(SQUARE, PNG)
    # Lever's images are served with no type of their own: the content tells
    pages.image(WORDMARK, JPEG, "application/octet-stream")

    fetched = await fetch(etl)

    assert fetched == LogosFetched(checked=1, logos=int(logo is not None), failed=0, left=0)
    assert await shown(user) == logo
    assert pages.requests[0] == f"https://{board}"
    assert len(pages.requests) == (1 if logo is None else 2)


async def test_a_logo_url_is_unescaped_and_read_from_the_page_it_is_on(
    etl: Etl, user: httpx2.AsyncClient, acme: FakePages
) -> None:
    acme.page(f"{LEVER}/acme", lever_page("/logos/acme.png?a=1&amp;b=2"))
    acme.image(f"https://{LEVER}/logos/acme.png?a=1&b=2", PNG)

    await fetch(etl)

    assert await shown(user) == PNG


async def test_a_board_name_with_a_space_has_a_page(
    etl: Etl, user: httpx2.AsyncClient, pages: FakePages
) -> None:
    await support(user, "ashby")
    await watch(user, "https://jobs.ashbyhq.com/solo%20funds")
    pages.page(f"{ASHBY}/solo%20funds", ashby_page(square=SQUARE))
    pages.image(SQUARE, PNG)

    await fetch(etl)

    assert await shown(user, "solo funds") == PNG


# Which image is used


@pytest.mark.parametrize(
    "unusable",
    [SVG, PNG.ljust(LIMIT + 1, b"\x00"), b"<html>Not an image</html>", b""],
    ids=["svg", "too-large", "html", "empty"],
)
async def test_an_image_that_cannot_be_used_gives_way_to_the_next_on_the_page(
    etl: Etl, user: httpx2.AsyncClient, acme: FakePages, unusable: bytes
) -> None:
    acme.image(SQUARE, unusable, "image/png")
    assert await fetch(etl) == LogosFetched(checked=1, logos=0, failed=0, left=0)
    assert await shown(user) is None

    await watch(user, "https://jobs.lever.co/globex")
    acme.page(f"{LEVER}/globex", lever_page(SQUARE, banner=WORDMARK))
    acme.image(WORDMARK, WEBP)

    assert await fetch(etl) == LogosFetched(checked=1, logos=1, failed=0, left=0)
    assert await shown(user, "globex") == WEBP


async def test_an_image_of_512_kb_is_used(
    etl: Etl, user: httpx2.AsyncClient, acme: FakePages
) -> None:
    acme.image(SQUARE, PNG.ljust(LIMIT, b"\x00"))

    await fetch(etl)

    assert await shown(user) == PNG.ljust(LIMIT, b"\x00")


async def test_an_image_gone_from_where_the_page_says_gives_way_to_the_next(
    etl: Etl, user: httpx2.AsyncClient, acme: FakePages
) -> None:
    acme.page(f"{LEVER}/acme", lever_page(f"https://{IMAGES}/gone", banner=WORDMARK))
    acme.image(WORDMARK, JPEG)

    await fetch(etl)

    assert await shown(user) == JPEG


async def test_only_images_served_over_https_are_asked_for(
    etl: Etl, user: httpx2.AsyncClient, acme: FakePages
) -> None:
    acme.page(f"{LEVER}/acme", lever_page("http://127.0.0.1/logo", banner="data:image/png;,"))

    assert await fetch(etl) == LogosFetched(checked=1, logos=0, failed=0, left=0)
    assert acme.requests == [f"https://{LEVER}/acme"]


# When a company is checked


async def test_the_first_run_checks_every_company_and_the_next_none_for_30_days(
    etl: Etl, user: httpx2.AsyncClient, acme: FakePages, webapp_settings: Settings
) -> None:
    await watch(user, "https://jobs.ashbyhq.com/globex")
    acme.page(f"{ASHBY}/globex", ashby_page())
    await watch(user, "https://job-boards.greenhouse.io/hooli")
    acme.page(f"{GREENHOUSE}/hooli", greenhouse_page(SQUARE))

    assert await fetch(etl) == LogosFetched(checked=3, logos=2, failed=0, left=0)

    acme.requests.clear()
    days_pass(webapp_settings, 29)
    assert await fetch(etl) == LogosFetched(checked=0, logos=0, failed=0, left=0)
    assert acme.requests == []

    days_pass(webapp_settings, 1)
    acme.image(SQUARE, JPEG)
    assert await fetch(etl) == LogosFetched(checked=3, logos=2, failed=0, left=0)
    assert await shown(user) == await shown(user, "hooli") == JPEG


@pytest.mark.parametrize("status", [301, 302, 404, 410])
async def test_a_company_with_no_page_of_its_own_on_the_ats_has_no_logo(
    etl: Etl, user: httpx2.AsyncClient, pages: FakePages, status: int
) -> None:
    await support(user, "greenhouse")
    await watch(user, "https://job-boards.greenhouse.io/acme")
    pages.answer_next(
        f"https://{GREENHOUSE}/acme",
        httpx2.Response(status, headers={"Location": "https://acme.test/careers"}),
    )

    assert await fetch(etl) == LogosFetched(checked=1, logos=0, failed=0, left=0)
    assert await fetch(etl) == LogosFetched(checked=0, logos=0, failed=0, left=0)
    assert pages.requests == [f"https://{GREENHOUSE}/acme"]  # not looked for on its own site


# When a logo cannot be fetched


def unavailable() -> list[Answer]:
    return [httpx2.Response(503) for _ in range(3)]


@pytest.mark.parametrize(
    ("url", "answers"),
    [
        (f"https://{LEVER}/acme", unavailable()),
        (f"https://{LEVER}/acme", [httpx2.ConnectTimeout("Timed out") for _ in range(3)]),
        (f"https://{LEVER}/acme", [httpx2.Response(403)]),
        (SQUARE, unavailable()),
        (SQUARE, [httpx2.Response(404)]),
        (SQUARE, [httpx2.ReadTimeout("Timed out") for _ in range(3)]),
    ],
    ids=["page-503", "page-timeout", "page-403", "image-503", "image-404", "image-timeout"],
)
async def test_a_logo_that_cannot_be_fetched_changes_nothing_and_is_tried_again(
    etl: Etl,
    user: httpx2.AsyncClient,
    acme: FakePages,
    webapp_settings: Settings,
    url: str,
    answers: list[Answer],
) -> None:
    await fetch(etl)
    before = await watchlist(user)
    days_pass(webapp_settings, 30)
    await watch(user, "https://jobs.lever.co/globex")
    acme.page(f"{LEVER}/globex", lever_page(WORDMARK))
    acme.image(WORDMARK, JPEG)
    acme.answer_next(url, *answers)

    # The others are fetched all the same
    assert await fetch(etl) == LogosFetched(checked=1, logos=1, failed=1, left=0)

    after = await watchlist(user)
    assert after["acme"] == before["acme"]  # its pull status and its logo
    assert (await shown(user), await shown(user, "globex")) == (PNG, JPEG)
    assert not [r for r in etl.webapp.requests if r.url.path == "/api/etl/boards/outcomes"]
    assert await fetch(etl) == LogosFetched(checked=1, logos=1, failed=0, left=0)


async def test_an_image_that_cannot_be_fetched_now_does_not_give_way_to_the_next(
    etl: Etl, user: httpx2.AsyncClient, acme: FakePages
) -> None:
    acme.page(f"{LEVER}/acme", lever_page(SQUARE, banner=WORDMARK))
    acme.image(WORDMARK, JPEG)
    acme.answer_next(SQUARE, *unavailable())

    assert (await fetch(etl)).failed == 1
    await fetch(etl)

    assert await shown(user) == PNG


async def test_a_request_the_ats_could_not_answer_is_retried(
    etl: Etl, user: httpx2.AsyncClient, acme: FakePages
) -> None:
    acme.answer_next(f"https://{LEVER}/acme", httpx2.Response(429), httpx2.Response(502))
    acme.answer_next(SQUARE, httpx2.ConnectError("Refused"), httpx2.Response(429))

    assert await fetch(etl) == LogosFetched(checked=1, logos=1, failed=0, left=0)
    assert await shown(user) == PNG


@pytest.mark.parametrize("url", [f"https://{LEVER}/acme", SQUARE], ids=["page", "image"])
async def test_an_ats_that_keeps_rate_limiting_is_left_for_the_next_run(
    etl: Etl, user: httpx2.AsyncClient, acme: FakePages, url: str
) -> None:
    for board in ("globex", "hooli"):
        await watch(user, f"https://jobs.lever.co/{board}")
        acme.page(f"{LEVER}/{board}", lever_page(SQUARE))
    await watch(user, "https://jobs.ashbyhq.com/initech")
    acme.page(f"{ASHBY}/initech", ashby_page(square=WORDMARK))
    acme.image(WORDMARK, JPEG)
    acme.answer_next(url, *(httpx2.Response(429) for _ in range(3)))

    assert await fetch(etl) == LogosFetched(checked=1, logos=1, failed=1, left=2)

    assert await shown(user, "initech") == JPEG  # on another ATS
    assert not [each for each in acme.requests if each.endswith(("/globex", "/hooli"))]
    assert await fetch(etl) == LogosFetched(checked=3, logos=3, failed=0, left=0)


@pytest.mark.parametrize(
    "page",
    ["<html>Down for maintenance</html>", "<script>window.__appData = {broken</script>"],
    ids=["no-data", "not-json"],
)
async def test_an_ashby_page_that_cannot_be_read_is_not_taken_for_one_without_a_logo(
    etl: Etl, user: httpx2.AsyncClient, pages: FakePages, page: str
) -> None:
    await support(user, "ashby")
    await watch(user, "https://jobs.ashbyhq.com/acme")
    pages.page(f"{ASHBY}/acme", page)

    assert await fetch(etl) == LogosFetched(checked=0, logos=0, failed=1, left=0)


async def test_a_company_removed_meanwhile_does_not_stop_the_others(
    etl: Etl, user: httpx2.AsyncClient, acme: FakePages
) -> None:
    await watch(user, "https://jobs.lever.co/globex")
    acme.page(f"{LEVER}/globex", lever_page(SQUARE))
    etl.webapp.fail_next(409, path="/api/etl/logos/checks")

    assert await fetch(etl) == LogosFetched(checked=1, logos=1, failed=1, left=0)


async def test_a_webapp_that_cannot_answer_fails_the_task(etl: Etl, acme: FakePages) -> None:
    etl.webapp.fail_next(503, 503, 503, path="/api/etl/logos/checks")

    with pytest.raises(Exception, match="503"):
        await fetch(etl)

    assert etl.webapp.requests[0].url.host == httpx2.URL(WEBAPP).host
