"""The line saying which commit the app was built from and when, in the browser: at the
sidebar's foot on a wide screen, nowhere on a narrow one, and just "dev" on a dev server,
which no Docker build stamped."""

import asyncio
import os
import re
from collections.abc import AsyncIterator

import httpx
import pytest
from conftest import FRONTEND, serve_frontend, set_up_defaults, set_up_provider, vite
from playwright.async_api import Browser, Locator, Page, expect

pytestmark = pytest.mark.browser

COMMIT = "e8629f0c1d2b3a4958677685940312a4b5c6d7e8"
BUILT_AT = "2026-12-24T10:00:00Z"
TWO_HOURS_LATER = "2026-12-24T12:00:00Z"


@pytest.fixture(scope="module")
async def _built_frontend_url(
    _browser_api: str, tmp_path_factory: pytest.TempPathFactory
) -> AsyncIterator[str]:
    """The frontend built with the values its Dockerfile gives the build."""
    built = str(tmp_path_factory.mktemp("frontend"))
    build = await asyncio.create_subprocess_exec(
        vite(),
        "build",
        "--outDir",
        built,
        cwd=FRONTEND,
        env={**os.environ, "VITE_APP_COMMIT": COMMIT, "VITE_APP_BUILT_AT": BUILT_AT},
        stdout=asyncio.subprocess.DEVNULL,
    )
    assert await build.wait() == 0
    async with serve_frontend(_browser_api, "preview", "--outDir", built) as url:
        yield url


@pytest.fixture
async def built_page(
    api_url: str, _built_frontend_url: str, _chromium: Browser
) -> AsyncIterator[Page]:
    context = await _chromium.new_context(
        base_url=_built_frontend_url, locale="en-US", timezone_id="UTC"
    )
    page = await context.new_page()
    await page.clock.set_fixed_time(TWO_HOURS_LATER)
    try:
        yield page
    finally:
        await context.close()


@pytest.fixture(autouse=True)
async def _set_up(api_url: str) -> None:
    async with httpx.AsyncClient(base_url=api_url) as client:
        await set_up_provider(client)
        await set_up_defaults(client)


def app_version(page: Page) -> Locator:
    return page.get_by_role("group", name="App version")


async def test_a_wide_screen_shows_the_commit_and_the_build_time_at_the_sidebars_foot(
    built_page: Page,
) -> None:
    await built_page.set_viewport_size({"width": 1280, "height": 1000})
    await built_page.goto("/#/")

    line = app_version(built_page)
    await expect(line).to_have_text("e8629f0 · updated 2 hours ago")
    await expect(line.get_by_role("link", name="e8629f0")).to_have_attribute(
        "href", f"https://github.com/ovirs/job_scout/commit/{COMMIT}"
    )
    await expect(line.get_by_text("2 hours ago")).to_have_attribute(
        "title", re.compile(r"^12/24/2026, 10:00:00\sAM$")
    )
    box = await line.bounding_box()
    assert box is not None
    assert 950 < box["y"] + box["height"] <= 1000


async def test_a_narrow_screen_does_not_show_it(built_page: Page) -> None:
    await built_page.set_viewport_size({"width": 390, "height": 844})
    for hash in ("#/", "#/settings"):
        await built_page.goto(f"/{hash}")

        await expect(built_page.get_by_role("navigation", name="Main")).to_be_visible()
        await expect(built_page.get_by_text("e8629f0")).to_be_hidden()
        assert await built_page.evaluate("document.documentElement.scrollWidth") <= 390


async def test_a_dev_server_shows_just_dev(page: Page) -> None:
    await page.goto("/#/")

    line = app_version(page)
    await expect(line).to_have_text("dev")
    await expect(line.get_by_role("link")).to_have_count(0)
