"""The logo of each Watchlist company: which ones the ETL is to look for (Endpoint 8), what it
hands over (Endpoint 9), and what the browser is given."""

import base64
import re
from collections.abc import Iterator
from io import BytesIO
from typing import Any

import httpx
import pytest
from board_helpers import fail, ingested, pulled, snapshot, submit
from PIL import Image
from sqlalchemy import event
from sqlalchemy.engine import Engine
from test_discovery import a_search, filed, result
from test_etl_api import ETL, report_adapters
from test_watchlist import WAVE_1, watched, watchlist
from test_watchlist_view import sql

from job_scout.config import Settings

LIMIT = 512 * 1024


def drawn(kind: str, width: int = 64, height: int = 64, grey: int = 0) -> bytes:
    """An image of one grey, as a file of this kind (by Pillow's name)."""
    file = BytesIO()
    Image.new("L", (width, height), grey).save(file, kind)
    return file.getvalue()


PNG, JPEG, GIF, WEBP = (drawn(kind) for kind in ("PNG", "JPEG", "GIF", "WEBP"))

FOR_GOOD = "private, max-age=31536000, immutable"


@pytest.fixture
async def api(client_without_provider: httpx.AsyncClient) -> httpx.AsyncClient:
    """The API with Acme watched on Lever."""
    await report_adapters(client_without_provider, *WAVE_1)
    await watched(client_without_provider, "https://jobs.lever.co/acme")
    return client_without_provider


async def due(client: httpx.AsyncClient, ats: str = "lever") -> list[str]:
    """The boards whose company's logo is to be looked for."""
    response = await client.get("/api/etl/logos/due", params={"ats": ats}, headers=ETL)
    assert response.status_code == 200, response.text
    assert {each["ats"] for each in response.json()} <= {ats}
    return [each["ats_board"] for each in response.json()]


async def check(
    client: httpx.AsyncClient, image: bytes | None, *, ats: str = "lever", ats_board: str = "acme"
) -> httpx.Response:
    """Hand over what looking for the company's logo found."""
    encoded = None if image is None else base64.b64encode(image).decode()
    return await client.post(
        "/api/etl/logos/checks",
        json={"ats": ats, "ats_board": ats_board, "image": encoded},
        headers=ETL,
    )


async def kept(client: httpx.AsyncClient, image: bytes | None, **board: str) -> bool:
    response = await check(client, image, **board)
    assert response.status_code == 200, response.text
    answer: bool = response.json()["kept"]
    return answer


async def acme(client: httpx.AsyncClient) -> dict[str, Any]:
    (entry,) = [each for each in await watchlist(client) if each["ats_board"] == "acme"]
    return entry


async def logo_url(client: httpx.AsyncClient) -> str:
    url = (await acme(client))["logo_url"]
    assert isinstance(url, str)
    return url


def days_pass(settings: Settings, days: float) -> None:
    sql(
        settings,
        "UPDATE watchlist_logos SET checked_at = checked_at - make_interval(secs => %s)",
        days * 24 * 60 * 60,
    )


# What the browser is given


@pytest.mark.parametrize(
    ("image", "content_type"),
    [(PNG, "image/png"), (JPEG, "image/jpeg"), (GIF, "image/gif"), (WEBP, "image/webp")],
    ids=["png", "jpeg", "gif", "webp"],
)
async def test_a_logo_is_served_from_the_url_its_company_gives(
    api: httpx.AsyncClient, image: bytes, content_type: str
) -> None:
    assert await kept(api, image)

    response = await api.get(await logo_url(api))

    assert (response.status_code, response.content) == (200, image)
    assert response.headers["Content-Type"] == content_type
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["Cache-Control"] == FOR_GOOD


async def test_every_read_of_a_company_gives_its_logo(api: httpx.AsyncClient) -> None:
    await kept(api, PNG)
    entry = await acme(api)

    alone = await api.get(f"/api/watchlist/{entry['id']}")
    renamed = await api.patch(f"/api/watchlist/{entry['id']}", json={"company_name": "Acme Inc"})

    assert re.fullmatch(rf"/api/watchlist/{entry['id']}/logo\?v=\w+", entry["logo_url"])
    assert alone.json()["logo_url"] == renamed.json()["logo_url"] == entry["logo_url"]


async def test_a_company_without_a_logo_gives_no_url(api: httpx.AsyncClient) -> None:
    before = await acme(api)

    assert not await kept(api, None)

    after = await acme(api)
    assert before["logo_url"] is after["logo_url"] is None
    response = await api.get(f"/api/watchlist/{after['id']}/logo")
    assert (response.status_code, response.headers["Cache-Control"]) == (404, "no-cache")


async def test_a_changed_logo_gets_a_new_url_and_the_old_one_never_keeps_it(
    api: httpx.AsyncClient,
) -> None:
    await kept(api, PNG)
    old = await logo_url(api)
    await kept(api, PNG)
    assert await logo_url(api) == old  # the same image, however often it is checked

    await kept(api, JPEG)

    new = await logo_url(api)
    assert new != old
    assert (await api.get(new)).headers["Cache-Control"] == FOR_GOOD
    for url in (old, old.partition("?")[0]):
        response = await api.get(url)
        assert (response.content, response.headers["Cache-Control"]) == (JPEG, "no-cache")


async def test_a_logo_gone_from_the_board_page_is_gone_here(api: httpx.AsyncClient) -> None:
    await kept(api, PNG)

    await kept(api, None)

    assert (await acme(api))["logo_url"] is None


async def test_a_removed_or_unknown_company_has_no_logo(api: httpx.AsyncClient) -> None:
    await kept(api, PNG)
    url = await logo_url(api)

    await api.delete(f"/api/watchlist/{(await acme(api))['id']}")

    assert (await api.get(url)).status_code == 404
    assert (await api.get("/api/watchlist/999/logo")).status_code == 404


@pytest.fixture
def statements(api: httpx.AsyncClient) -> Iterator[list[str]]:
    """The SQL run from here on."""
    run: list[str] = []

    def note(_conn: Any, _cursor: Any, statement: str, *_: Any) -> None:
        run.append(statement)

    event.listen(Engine, "before_cursor_execute", note)
    yield run
    event.remove(Engine, "before_cursor_execute", note)


async def test_reading_the_watchlist_never_loads_the_images(
    api: httpx.AsyncClient, statements: list[str]
) -> None:
    await kept(api, PNG)
    url = await logo_url(api)
    statements.clear()

    await acme(api)
    await api.get(url.partition("/logo")[0])

    assert any("watchlist_logos.version" in each for each in statements)
    assert not any("watchlist_logos.image" in each for each in statements)


# Which images are kept


@pytest.mark.parametrize(
    "image",
    [
        b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
        b'<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg"/>',
        b"<!DOCTYPE html><title>Not found</title>",
        drawn("ICO"),
        drawn("BMP"),
        b"",
        PNG.ljust(LIMIT + 1, b"\x00"),
        PNG[:16] + b"no image at all",
        PNG[: len(PNG) // 2],
        JPEG[: len(JPEG) // 2],
        GIF[:12],
        WEBP[:-10],
        drawn("PNG", 6000, 6000),
    ],
    ids=[
        "svg",
        "svg-with-prolog",
        "html",
        "ico",
        "bmp",
        "empty",
        "too-large",
        "png-in-name-only",
        "png-cut-short",
        "jpeg-cut-short",
        "gif-cut-short",
        "webp-cut-short",
        "too-many-pixels",
    ],
)
async def test_an_image_that_cannot_be_kept_changes_nothing(
    api: httpx.AsyncClient, image: bytes
) -> None:
    assert not await kept(api, image)
    assert await due(api) == ["acme"]  # the page may show another

    await kept(api, PNG)
    before = await acme(api)
    assert not await kept(api, image)

    assert await acme(api) == before


async def test_an_image_of_512_kb_is_kept(api: httpx.AsyncClient) -> None:
    largest = PNG.ljust(LIMIT, b"\x00")

    assert await kept(api, largest)

    assert (await api.get(await logo_url(api))).content == largest


# When a logo is looked for


async def test_every_company_already_watched_is_due(api: httpx.AsyncClient) -> None:
    await watched(api, "https://jobs.lever.co/globex")
    await watched(api, "https://jobs.ashbyhq.com/hooli")

    assert await due(api) == ["acme", "globex"]
    assert await due(api, "ashby") == ["hooli"]
    assert await due(api, "greenhouse") == []


@pytest.mark.parametrize("image", [PNG, None], ids=["a-logo", "no-logo"])
async def test_a_company_checked_is_due_again_after_30_days(
    api: httpx.AsyncClient, settings: Settings, image: bytes | None
) -> None:
    await kept(api, image)
    assert await due(api) == []

    days_pass(settings, 29.9)
    assert await due(api) == []
    days_pass(settings, 0.1)
    assert await due(api) == ["acme"]

    await kept(api, image)
    assert await due(api) == []


async def test_only_companies_that_are_pulled_are_due(api: httpx.AsyncClient) -> None:
    removed = await watched(api, "https://jobs.lever.co/globex")
    await api.delete(f"/api/watchlist/{removed['id']}")
    await fail(api, 7)
    assert (await acme(api))["status"] == "broken"

    assert await due(api) == []
    for ats_board in ("acme", "globex", "never-watched"):
        assert (await check(api, PNG, ats_board=ats_board)).status_code == 409


async def test_a_company_discovery_found_is_due_only_once_its_board_was_checked(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    await filed(api, await a_search(api), result("https://jobs.lever.co/globex"))
    assert await due(api) == ["acme"]

    # With no Google key its board cannot be checked yet
    undecided = await submit(api, snapshot(pulled("p1"), ats_board="globex"))
    assert undecided.json()["board"] == "undecided"
    assert await due(api) == ["acme"]

    accepted = (
        '\'{"outcome": "accepted", "decided_at": "2026-12-27T00:00:00Z", "pull_id": "1"}\'::jsonb'
    )
    sql(
        settings,
        f"UPDATE watchlist_entries SET board_decision = {accepted} WHERE ats_board = 'globex'",
    )
    assert await due(api) == ["acme", "globex"]

    sql(
        settings,
        "UPDATE watchlist_entries SET status = 'rejected_by_discovery' WHERE ats_board = 'globex'",
    )
    assert await due(api) == ["acme"]


async def test_a_company_discovery_found_that_the_user_pasted_is_due(
    api: httpx.AsyncClient,
) -> None:
    await filed(api, await a_search(api), result("https://jobs.lever.co/globex"))

    await watched(api, "https://jobs.lever.co/globex")  # never to be checked

    assert await due(api) == ["acme", "globex"]


async def test_a_logo_check_changes_nothing_about_the_pulls(api: httpx.AsyncClient) -> None:
    await ingested(api, pulled("p1"))
    await fail(api, 3)
    before = await acme(api)

    await kept(api, PNG)
    await kept(api, None)

    assert await acme(api) == before
    await fail(api, 4)
    assert (await acme(api))["status"] == "broken"  # the seventh in a row


async def test_an_image_that_is_not_base64_is_refused(api: httpx.AsyncClient) -> None:
    body = {"ats": "lever", "ats_board": "acme", "image": "?"}

    response = await api.post("/api/etl/logos/checks", json=body, headers=ETL)

    assert response.status_code == 422
    assert await due(api) == ["acme"]
