"""Fetching the companies' logos, each from its board's public page, once the boards are pulled:
the webapp says which companies are due (Endpoint 8), and is told what each page showed
(Endpoint 9). Where the page is, and where the logo on it, each ATS's adapter knows.

A check comes to an image, the first on the page that the webapp keeps, or to there being none:
the page shows none that it keeps, or the company has no page of its own on the ATS (a 404, or a
redirect that the adapter knows to lead to the company's own site). Anything else is a failed
fetch, which is only logged: the webapp keeps the logo it has, and the company is due again on
the next run. So nothing here is reported as a pull's outcome, and a company that fails never
stops the others, whatever its page holds.
Once an ATS still answers 429 after the retries, the rest of its companies are left for the next
run.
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
                found = await _check(webapp, http, adapter, board, wait=retry_wait_seconds)
            except RateLimited as limited:
                log.warning("Left %s's logos for the next run: %s", board.ats, limited)
                failed += 1
                left += len(due) - tried
                break
            except PullFailed as failure:
                log.warning("No logo for %s board %s: %s", board.ats, board.ats_board, failure)
                failed += 1
            else:
                checked += 1
                logos += found
    log.info("Checked %d logos: %d found, %d failed, %d left", checked, logos, failed, left)
    return LogosFetched(checked=checked, logos=logos, failed=failed, left=left)


async def _check(
    webapp: WebappApi,
    http: httpx2.AsyncClient,
    adapter: BoardAdapter,
    board: LogoDue,
    *,
    wait: float,
) -> bool:
    """Hand the webapp the images the board's page shows as the logo until it keeps one, or
    that there is none to keep. Whether it kept one. Raises `PullFailed` when that could not be
    told, having recorded nothing."""
    missing: PullFailed | None = None
    for url in await _logo_urls(http, adapter, board, wait=wait):
        try:
            image = await _image(http, adapter, board, url, wait=wait)
        except _NotThere as failure:
            missing = failure  # but the page's next one may be
            continue
        if image is not None and await _submit(webapp, board, image):
            return True
    if missing is not None:
        raise missing
    await _submit(webapp, board, None)
    return False


async def _logo_urls(
    http: httpx2.AsyncClient, adapter: BoardAdapter, board: LogoDue, *, wait: float
) -> list[str]:
    """Where the page has the company's logo, the best first; nowhere when the company has no
    page on the ATS. Raises `PullFailed`."""
    page_url = adapter.page_url(board.ats_board)
    try:
        page = await board_pulls.answer(http, board.ats, "GET", page_url, retry_wait_seconds=wait)
        if page.status_code in _NO_PAGE:
            return []
        if page.is_redirect:
            to = urljoin(page_url, page.headers["Location"])
            if adapter.is_own_site(to):
                return []
            raise PullFailed(f"{board.ats} sent its page elsewhere: {to[:300]!r}")
        if not page.is_success:
            raise board_pulls.refused(board.ats, page)
        return adapter.logo_urls(page.text)
    except PullFailed:
        raise
    except Exception as error:  # a page that cannot be read must not stop the others
        log.exception("Reading the page of %s board %s failed", board.ats, board.ats_board)
        raise PullFailed(f"Its page could not be read: {type(error).__name__}") from error


class _NotThere(PullFailed):
    """The image is not where the page says."""


async def _image(
    http: httpx2.AsyncClient, adapter: BoardAdapter, board: LogoDue, url: str, *, wait: float
) -> bytes | None:
    """The image, or None when it is too large to be kept. It is asked for only over HTTPS and
    from where the ATS keeps its logos, and no redirect is followed, so that a page cannot send
    the ETL anywhere else. Raises `PullFailed`."""
    try:
        url = urljoin(adapter.page_url(board.ats_board), url)
        where = urlsplit(url)
        # Its host as written, with no user or port beside it
        if where.scheme != "https" or not adapter.logo_hosts.fullmatch(where.netloc):
            raise _NotThere(f"The page has the logo where {board.ats} keeps none: {url[:300]!r}")
        answer = await board_pulls.answer(
            http, board.ats, "GET", url, retry_wait_seconds=wait, max_bytes=MAX_IMAGE_BYTES
        )
        if answer.is_success:
            return answer.content
        failure = board_pulls.refused(board.ats, answer)
        if answer.status_code == 429 or answer.is_server_error:
            raise failure
        raise _NotThere(str(failure))
    except retries.TooLarge:
        return None
    except PullFailed:
        raise
    except Exception as error:  # the page can hold anything as a URL, one no request takes too
        raise _NotThere(
            f"The logo cannot be fetched ({type(error).__name__}): {url[:300]!r}"
        ) from error


async def _submit(webapp: WebappApi, board: LogoDue, image: bytes | None) -> bool:
    """Hand the image, or that there is none, to the webapp. Whether it kept the image."""
    try:
        return await webapp.submit_logo_check(board, image)
    except WebappRefused as refused:
        if refused.status_code != 409:
            raise
        # No longer watched, since the webapp gave it as due
        raise PullFailed(f"The webapp refused it: {refused}") from refused
