"""Each company's logo on the Watchlist page, in the table and in the company's own view, or its
initials without one. What is stored and served is tested through the API."""

import re
from io import BytesIO
from typing import Literal

import httpx
import pytest
from PIL import Image
from playwright.async_api import Locator, Page, expect
from test_browser_watchlist import names, opened, row
from test_etl_api import report_adapters
from test_logos import drawn, kept
from test_watchlist import watched

pytestmark = pytest.mark.browser


ICON, WORDMARK = drawn("PNG"), drawn("PNG", 600, 60, grey=255)


@pytest.fixture
async def api(api_url: str, client: httpx.AsyncClient) -> httpx.AsyncClient:
    """The API behind the page, with two companies watched on Lever: Acme Robotics, open as the
    page loads, and Globex."""
    await report_adapters(client, "lever")
    await watched(client, "https://jobs.lever.co/acme-robotics")
    await watched(client, "https://jobs.lever.co/globex")
    return client


def logo(place: Locator) -> Locator:
    return place.locator(".company-logo")


async def loaded(place: Locator) -> None:
    await expect(place.locator("img")).to_have_js_property("complete", True)
    assert await place.locator("img").evaluate("image => image.naturalWidth") > 0


async def whole(place: Locator) -> None:
    """The logo is all inside its box, neither cropped nor stretched."""
    image = place.locator("img")
    box, drawn_in = await logo(place).bounding_box(), await image.bounding_box()
    assert box is not None and drawn_in is not None
    assert box["x"] <= drawn_in["x"] and box["y"] <= drawn_in["y"]
    assert drawn_in["x"] + drawn_in["width"] <= box["x"] + box["width"]
    assert drawn_in["y"] + drawn_in["height"] <= box["y"] + box["height"]
    assert await image.evaluate("image => getComputedStyle(image).objectFit") == "contain"


async def opened_company(page: Page, company: str) -> Locator:
    await row(page, company).click()
    return opened(page, company).locator("header")


async def fetched_logos(page: Page) -> list[bool]:
    """Each logo the page asked for, by whether it came over the network, not from the cache."""
    found: list[bool] = await page.evaluate(
        "performance.getEntriesByType('resource')"
        ".filter(each => each.name.includes('/logo?'))"
        ".map(each => each.transferSize > 0)"
    )
    return found


async def test_a_company_shows_its_logo_in_the_table_and_in_its_own_view(
    page: Page, api: httpx.AsyncClient
) -> None:
    await kept(api, ICON, ats_board="acme-robotics")
    asked: list[str] = []
    page.on("request", lambda request: asked.append(request.url))

    await page.goto("/#/watchlist")

    for place in (row(page, "Acme Robotics"), opened(page, "Acme Robotics").locator("header")):
        await loaded(place)
        await expect(place.locator("img")).to_have_attribute("alt", "")
        await expect(logo(place)).to_have_text("")
    origin = page.url.partition("/#")[0]
    assert {url for url in asked if not url.startswith((origin, "data:", "blob:"))} == set()


async def test_a_company_without_a_logo_shows_its_initials_and_asks_for_none(
    page: Page, api: httpx.AsyncClient
) -> None:
    asked: list[str] = []
    page.on("request", lambda request: asked.append(request.url))

    await page.goto("/#/watchlist")

    await expect(logo(row(page, "Acme Robotics"))).to_have_text("AR")
    await expect(logo(opened(page, "Acme Robotics").locator("header"))).to_have_text("AR")
    await expect(logo(row(page, "Globex"))).to_have_text("G")
    # The name is beside them, so they are not read out
    await expect(names(page).first).to_have_accessible_name("Acme Robotics Not pulled yet")
    assert not [url for url in asked if "/logo?" in url]


async def test_a_logo_that_does_not_load_gives_way_to_the_initials(
    page: Page, api: httpx.AsyncClient
) -> None:
    await kept(api, ICON, ats_board="acme-robotics")
    await page.route("**/logo?*", lambda route: route.fulfill(status=503))

    await page.goto("/#/watchlist")

    await expect(logo(row(page, "Acme Robotics"))).to_have_text("AR")
    await expect(logo(opened(page, "Acme Robotics").locator("header"))).to_have_text("AR")


async def test_icons_wordmarks_and_initials_fit_the_same_box(
    page: Page, api: httpx.AsyncClient
) -> None:
    # Each a name of one word: one that wraps makes its row taller, whatever its logo
    for board in ("hooli", "initech"):
        await watched(api, f"https://jobs.lever.co/{board}")
    await kept(api, ICON, ats_board="initech")
    await kept(api, WORDMARK, ats_board="globex")
    await page.goto("/#/watchlist")
    for company in ("Initech", "Globex"):
        for place in (row(page, company), await opened_company(page, company)):
            await loaded(place)
            await whole(place)

    companies = [row(page, name) for name in ("Initech", "Globex", "Hooli")]
    boxes = [await logo(each).bounding_box() for each in companies]
    rows = [await each.bounding_box() for each in companies]

    assert len({(box["x"], box["width"], box["height"]) for box in boxes if box}) == 1
    assert len({round(each["height"]) for each in rows if each}) == 1


type Colour = tuple[int, int, int]


def mark(colour: Colour, right: Colour | None = None) -> bytes:
    """A logo on a transparent image, in one colour or with another on its right half."""
    image = Image.new("RGBA", (64, 32))
    image.paste(colour, (8, 8, 56, 24))
    image.paste(right or colour, (32, 8, 56, 24))
    file = BytesIO()
    image.save(file, "PNG")
    return file.getvalue()


WHITE, NEAR_BLACK, NONE = "rgb(255, 255, 255)", "rgb(24, 24, 27)", "rgba(0, 0, 0, 0)"


@pytest.mark.parametrize(
    ("image", "on_a_light_page", "on_a_dark_page"),
    [
        (mark((20, 20, 20)), NONE, WHITE),
        (mark((20, 40, 110)), NONE, WHITE),
        (mark((250, 250, 250)), NEAR_BLACK, NONE),
        (mark((230, 60, 50)), NONE, NONE),
        (mark((20, 20, 20), (190, 230, 90)), NONE, WHITE),  # half of it is lost on black
        (ICON, NONE, NONE),  # it fills its image, so it brings a background of its own
        (WORDMARK, NONE, NONE),
    ],
    ids=["black", "dark-blue", "white", "red", "black-and-lime", "opaque-black", "opaque-white"],
)
async def test_a_logo_gets_a_background_only_where_the_page_would_hide_it(
    page: Page, api: httpx.AsyncClient, image: bytes, on_a_light_page: str, on_a_dark_page: str
) -> None:
    await kept(api, image, ats_board="acme-robotics")
    schemes: tuple[tuple[Literal["light", "dark"], str], ...] = (
        ("light", on_a_light_page),
        ("dark", on_a_dark_page),
    )
    await page.goto("/#/watchlist")

    for scheme, background in schemes:
        await page.emulate_media(color_scheme=scheme)
        for place in (row(page, "Acme Robotics"), opened(page, "Acme Robotics").locator("header")):
            await loaded(place)
            await expect(logo(place)).to_have_css("background-color", background)
            await whole(place)


async def test_the_browser_keeps_a_logo_until_it_changes(
    page: Page, api: httpx.AsyncClient
) -> None:
    await kept(api, ICON, ats_board="acme-robotics")
    await page.goto("/#/watchlist")
    await loaded(row(page, "Acme Robotics"))
    assert True in await fetched_logos(page)
    first = await row(page, "Acme Robotics").locator("img").get_attribute("src")
    assert first is not None

    await page.goto("about:blank")
    await page.goto("/#/watchlist")
    await loaded(row(page, "Acme Robotics"))
    assert True not in await fetched_logos(page)

    await kept(api, WORDMARK, ats_board="acme-robotics")
    await page.goto("about:blank")
    await page.goto("/#/watchlist")

    image = row(page, "Acme Robotics").locator("img")
    await expect(image).not_to_have_attribute("src", re.compile(re.escape(first)))
    await expect(image).to_have_js_property("naturalWidth", 600)
