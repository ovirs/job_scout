"""The ETL's task entrypoints: what each Airflow task runs. They hold no Airflow, so the
Seam 2 tests run them against the real webapp with every outside service faked.

Each takes the ETL's settings and, in tests, the HTTP transport every request goes through;
`discovery`, which may wait minutes for links to be resolved, also takes the clock it waits by.
"""

import httpx2

from job_scout_etl import board_pulls, logos, search_providers
from job_scout_etl import discovery as discovery_run
from job_scout_etl.adapters import ADAPTER_CLASSES, ADAPTERS
from job_scout_etl.ashby import Ashby
from job_scout_etl.board_pulls import BoardPulls, MakeAdapter
from job_scout_etl.clock import Clock, RealClock
from job_scout_etl.config import EtlSettings
from job_scout_etl.discovery import Discovered
from job_scout_etl.greenhouse import Greenhouse
from job_scout_etl.lever import Lever
from job_scout_etl.logos import LogosFetched
from job_scout_etl.webapp_api import WebappApi

__all__ = [
    "BoardPulls",
    "Discovered",
    "LogosFetched",
    "discovery",
    "fetch_logos",
    "pull_ashby",
    "pull_greenhouse",
    "pull_lever",
    "report_adapters",
]


async def report_adapters(
    settings: EtlSettings, *, transport: httpx2.AsyncBaseTransport | None = None
) -> list[str]:
    """Report the ATSs the ETL ships adapters for to the webapp, which from then on supports
    those and only those (Endpoint 7). Returns the supported ATSs the webapp answered with."""
    async with WebappApi.open(settings, transport=transport) as webapp:
        return await webapp.report_adapters(ADAPTERS)


async def discovery(
    settings: EtlSettings,
    *,
    transport: httpx2.AsyncBaseTransport | None = None,
    clock: Clock | None = None,
) -> Discovered:
    """Run the Search Runs that are due, each Search on one search host through one search
    provider (from Endpoint 4), submitting each run's raw results (Endpoint 5) and reporting
    each failed run (Endpoint 6), and ask again until none is due. With no search provider in
    use, or nothing due, nothing runs. A failed run does not stop the others, nor fail the
    task: only the webapp's not answering does."""
    async with WebappApi.open(settings, transport=transport) as webapp:
        return await discovery_run.run(
            webapp,
            lambda keys: search_providers.connect(
                keys, settings, clock=clock or RealClock(), transport=transport
            ),
        )


async def pull_greenhouse(
    settings: EtlSettings, *, transport: httpx2.AsyncBaseTransport | None = None
) -> BoardPulls:
    """Pull every watched Greenhouse board (from Endpoint 1) in one request each, and submit
    each as a complete snapshot, descriptions included (Endpoint 2), or report its failed pull
    (Endpoint 3). A board that fails does not stop the others, nor fail the task: only the
    webapp's not answering does."""
    return await _pull_boards(settings, Greenhouse, transport=transport)


async def pull_ashby(
    settings: EtlSettings, *, transport: httpx2.AsyncBaseTransport | None = None
) -> BoardPulls:
    """Pull every watched Ashby board (from Endpoint 1) in one request each, pay included, and
    submit each as a complete snapshot, descriptions included (Endpoint 2), or report its
    failed pull (Endpoint 3). A board that fails does not stop the others, nor fail the task:
    only the webapp's not answering does."""
    return await _pull_boards(settings, Ashby, transport=transport)


async def pull_lever(
    settings: EtlSettings, *, transport: httpx2.AsyncBaseTransport | None = None
) -> BoardPulls:
    """Pull every watched Lever site (from Endpoint 1) in one request each, pay included, and
    submit each as a complete snapshot, descriptions included (Endpoint 2), or report its
    failed pull (Endpoint 3). A site that lists no postings is submitted empty only once
    Lever's job site shows it; a site Lever no longer has is a failed pull. A site that fails
    does not stop the others, nor fail the task: only the webapp's not answering does."""
    return await _pull_boards(settings, Lever, transport=transport)


async def fetch_logos(
    settings: EtlSettings, *, transport: httpx2.AsyncBaseTransport | None = None
) -> LogosFetched:
    """Fetch the logo of every company that is due (from Endpoint 8) from its board's public
    page, and submit it, or that the page shows none (Endpoint 9). One that cannot be fetched
    is due again on the next run, and neither stops the others nor fails the task: only the
    webapp's not answering does."""
    async with (
        WebappApi.open(settings, transport=transport) as webapp,
        board_pulls.connect(transport=transport) as http,
    ):
        wait = settings.board_retry_wait_seconds
        adapters = [make_adapter(http, retry_wait_seconds=wait) for make_adapter in ADAPTER_CLASSES]
        return await logos.run(webapp, http, adapters, retry_wait_seconds=wait)


async def _pull_boards(
    settings: EtlSettings,
    make_adapter: MakeAdapter,
    *,
    transport: httpx2.AsyncBaseTransport | None,
) -> BoardPulls:
    """Pull every watched board on the ATS of the adapter `make_adapter` makes, through the
    board-pull flow every adapter shares."""
    async with (
        WebappApi.open(settings, transport=transport) as webapp,
        board_pulls.connect(transport=transport) as http,
    ):
        adapter = make_adapter(http, retry_wait_seconds=settings.board_retry_wait_seconds)
        return await board_pulls.run(webapp, adapter)
