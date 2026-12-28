"""Fetching the companies' logos, each from its board's public page, once the boards are pulled:
the webapp says which companies are due (Endpoint 8), and is told what each page showed
(Endpoint 9). Where the page is, and where the logo on it, each ATS's adapter knows.

A check comes to an image, or to there being none: the page shows none that can be used, or the
company has no page of its own on the ATS (a 404, or a redirect, as when it embeds the board in
its own site). Anything else is a failed fetch, which is only logged: the webapp keeps the logo
it has, and the company is due again on the next run. So nothing here is reported as a pull's
outcome, and a company that fails never stops the others. Once an ATS still answers 429 after
the retries, the rest of its companies are left for the next run.
"""

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

import httpx2

from job_scout_etl import board_pulls, retries
from job_scout_etl.board_pulls import BoardAdapter, PullFailed, RateLimited
from job_scout_etl.webapp_api import LogoDue, WebappApi, WebappRefused

log = logging.getLogger(__name__)

# The largest image the webapp keeps: a larger one is not read to its end
MAX_IMAGE_BYTES = 512 * 1024

# How the images the webapp keeps begin, except WebP; it checks them itself, and here they only
# tell whether to try the page's next image
_IMAGE_STARTS = (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a")

# The board has no page on the ATS
_NO_PAGE = frozenset({404, 410})


@dataclass(frozen=True)
class LogosFetched:
    """What a run did, of the companies that were due."""

    checked: int  # those whose check was recorded
    logos: int  # of those, the ones with a logo
    failed: int  # those whose logo could not be fetched
    left: int  # those not tried, their ATS having put the ETL off


async def run(
    webapp: WebappApi,
    http: httpx2.AsyncClient,
    adapters: Sequence[BoardAdapter],
    *,
    retry_wait_seconds: float,
) -> LogosFetched:
    """Fetch the logo of every company that is due, one after the other, ATS by ATS."""
    checked = logos = failed = left = 0
    for adapter in adapters:
        due = await webapp.logos_due(adapter.ats)
        for tried, board in enumerate(due, start=1):
            try:
                image = await _logo(http, adapter, board, retry_wait_seconds=retry_wait_seconds)
            except RateLimited as limited:
                log.warning("Left %s's logos for the next run: %s", board.ats, limited)
                failed += 1
                left += len(due) - tried
                break
            except PullFailed as failure:
                log.warning("No logo fetched for %s board %s: %s", *_named(board), failure)
                failed += 1
                continue
            except Exception:  # what could not be read must not stop the others
                log.exception("Reading the logo of %s board %s failed", *_named(board))
                failed += 1
                continue
            try:
                logos += await webapp.submit_logo_check(board, image)
            except WebappRefused as refused:
                if refused.status_code != 409:
                    raise
                # No longer watched, since the webapp gave it as due
                log.warning(
                    "The webapp refused the logo of %s board %s: %s", *_named(board), refused
                )
                failed += 1
                continue
            checked += 1
    log.info("Checked %d logos: %d found, %d failed, %d left", checked, logos, failed, left)
    return LogosFetched(checked=checked, logos=logos, failed=failed, left=left)


def _named(board: LogoDue) -> tuple[str, str]:
    return board.ats, board.ats_board


async def _logo(
    http: httpx2.AsyncClient, adapter: BoardAdapter, board: LogoDue, *, retry_wait_seconds: float
) -> bytes | None:
    """The first image the board's page shows as the logo that can be used, or None when there
    is none. Raises `PullFailed` when that could not be told."""
    page_url = adapter.page_url(board.ats_board)
    page = await board_pulls.answer(
        http, board.ats, "GET", page_url, retry_wait_seconds=retry_wait_seconds
    )
    if page.is_redirect or page.status_code in _NO_PAGE:
        return None
    if not page.is_success:
        raise board_pulls.refused(board.ats, page)
    missing: PullFailed | None = None
    for url in adapter.logo_urls(page.text):
        url = urljoin(page_url, url)
        if urlsplit(url).scheme != "https":
            continue
        try:
            answer = await board_pulls.answer(
                http,
                board.ats,
                "GET",
                url,
                retry_wait_seconds=retry_wait_seconds,
                max_bytes=MAX_IMAGE_BYTES,
                follow_redirects=True,
            )
        except retries.TooLarge:
            continue
        if answer.is_success:
            if _usable(answer.content):
                return answer.content
            continue
        failure = board_pulls.refused(board.ats, answer)
        if answer.status_code == 429 or not answer.is_client_error:
            raise failure
        missing = failure  # it is not there, but the page's next one may be
    if missing is not None:
        raise missing
    return None


def _usable(image: bytes) -> bool:
    return image.startswith(_IMAGE_STARTS) or (image[:4] == b"RIFF" and image[8:12] == b"WEBP")
