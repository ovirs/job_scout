"""Discovery: run every active Search on every search host the webapp names, those of the
supported ATSs, through each search provider the user has given a key for, and hand the raw
results to the webapp, which decides what each URL means (ADR 0001). The ETL keeps nothing it
finds.

Each Search on each host through each provider is a Search Run: one query, its results
submitted in ranking order (Endpoint 5) under an id made here, with the number of requests the
provider answered. A run whose query fails is reported failed (Endpoint 6) first, and what it
found, if anything, is then submitted under the same id. It never stops the Search's other
runs, nor the other Searches. With no search provider to run on, or no supported ATS to search,
nothing is searched or reported: the webapp says so itself.

What a provider finds is cleaned of characters that cannot be stored (see `unstorable`), so
that one odd result fails nothing: a title is submitted without them, and a result whose link
holds one is left out and logged, since a changed link may lead elsewhere.
"""

import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass

from job_scout_etl import unstorable
from job_scout_etl.retries import Answered
from job_scout_etl.search_providers import SearchFailed, SearchProvider, SearchResult
from job_scout_etl.webapp_api import Search, Searches, SearchRun, WebappApi

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Discovered:
    """What a Discovery run did."""

    searches: int  # Searches run
    failed: int  # of those, the ones with a run reported failed


async def run(webapp: WebappApi, plan: Searches, providers: Sequence[SearchProvider]) -> Discovered:
    """Run every Search of `plan` on every one of its hosts through each of `providers`,
    submitting each run's results to the webapp and reporting each failed run."""
    if not providers:
        log.info("Searched nothing: no Search Provider has a key in the webapp's Settings")
        return Discovered(searches=0, failed=0)
    if not plan.search_hosts:
        log.info("Searched nothing: no ATS is supported yet")
        return Discovered(searches=0, failed=0)
    failed = 0
    for search in plan.searches:
        succeeded = [
            await _run_on(webapp, provider, search, host)
            for provider in providers
            for host in plan.search_hosts
        ]
        if not all(succeeded):
            failed += 1
    log.info("Ran %d Searches, %d failed", len(plan.searches), failed)
    return Discovered(searches=len(plan.searches), failed=failed)


async def _run_on(webapp: WebappApi, provider: SearchProvider, search: Search, host: str) -> bool:
    """Run the Search on the host through the provider and report the run, each URL it found
    once, in ranking order. Whether it went well."""
    answered = Answered()
    results: Sequence[SearchResult]
    error: str | None = None
    try:
        results = await provider.search([search.target_title, search.location_word], host, answered)
    except SearchFailed as failure:
        results, error = failure.found, str(failure)
    found: dict[str, SearchResult] = {}
    for result in _storable(results, provider.name, host):
        url = result.url.strip()
        if url and url not in found:
            found[url] = SearchResult(url=url, title=result.title)
    run = SearchRun(
        run_id=str(uuid.uuid4()),
        search_id=search.id,
        host=host,
        provider=provider.name,
        kind="full",
        requests=answered.count,
    )
    if error is not None:
        log.warning("Search %d failed on %s: %s", search.id, host, error)
        await webapp.report_search_failure(run, error)
    if error is None or found:
        await webapp.submit_search_results(run, list(found.values()))
    return error is None


def _storable(results: Sequence[SearchResult], provider: str, host: str) -> list[SearchResult]:
    """The results that can be stored, in the same order, their titles cleaned: one with
    nothing left is None. Those left out for their link are counted in the log."""
    kept = [
        SearchResult(url=result.url, title=_storable_title(result.title))
        for result in results
        if not unstorable.is_in(result.url)
    ]
    if len(kept) < len(results):
        log.warning(
            "Left out %d of %d results from %s on %s: their links hold characters that cannot"
            " be stored",
            len(results) - len(kept),
            len(results),
            provider,
            host,
        )
    return kept


def _storable_title(title: str | None) -> str | None:
    if title is None or not unstorable.is_in(title):
        return title
    return unstorable.left_out_of(title).strip() or None
