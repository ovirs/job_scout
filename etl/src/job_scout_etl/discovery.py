"""Discovery: run every active Search on every search host the webapp names, those of the
supported ATSs, through each search provider the user has given a key for, and hand the raw
results to the webapp, which decides what each URL means (ADR 0001). The ETL keeps nothing it
finds.

A Search's run on one provider is one query per search host, in the hosts' order, its
results submitted together in that order (Endpoint 5). When a query fails, the provider's run
of that Search stops there: what it found until then is still submitted, and the Search is
reported failed (Endpoint 6), after every provider's results, so its last run shows the
failure. A failed Search never stops the others. With no search provider to run on, or no
supported ATS to search, nothing is searched or reported: the webapp says so itself.

What a provider finds is cleaned of characters that cannot be stored (see `unstorable`), so
that one odd result fails nothing: a title is submitted without them, and a result whose link
holds one is left out and logged, since a changed link may lead elsewhere.
"""

import logging
from collections.abc import Sequence
from dataclasses import dataclass

from job_scout_etl import unstorable
from job_scout_etl.search_providers import SearchFailed, SearchProvider, SearchResult
from job_scout_etl.webapp_api import Search, Searches, WebappApi

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Discovered:
    """What a Discovery run did."""

    searches: int  # Searches run
    failed: int  # of those, the ones reported failed


async def run(webapp: WebappApi, plan: Searches, providers: Sequence[SearchProvider]) -> Discovered:
    """Run every Search of `plan` on every one of its hosts through each of `providers`,
    submitting each run's results to the webapp and reporting each failed Search."""
    if not providers:
        log.info("Searched nothing: no Search Provider has a key in the webapp's Settings")
        return Discovered(searches=0, failed=0)
    if not plan.search_hosts:
        log.info("Searched nothing: no ATS is supported yet")
        return Discovered(searches=0, failed=0)
    failed = 0
    for search in plan.searches:
        errors = []
        for provider in providers:
            found, error = await _run_on(provider, search, plan.search_hosts)
            if error is None or found:
                await webapp.submit_search_results(search.id, provider.name, found)
            if error is not None:
                errors.append(error)
        if errors:
            failed += 1
            log.warning("Search %d failed: %s", search.id, "; ".join(errors))
            await webapp.report_search_failure(search.id, "; ".join(errors))
    log.info("Ran %d Searches, %d failed", len(plan.searches), failed)
    return Discovered(searches=len(plan.searches), failed=failed)


async def _run_on(
    provider: SearchProvider, search: Search, hosts: Sequence[str]
) -> tuple[list[SearchResult], str | None]:
    """The Search's results on every host, through `provider`, each URL once, in ranking
    order; and why the run failed, if it did, with what it found before then."""
    found: dict[str, SearchResult] = {}
    error: str | None = None
    for host in hosts:
        results: Sequence[SearchResult]
        try:
            results = await provider.search([search.target_title, search.location_word], host)
        except SearchFailed as failure:
            results, error = failure.found, f"{failure} (on {host})"
        for result in _storable(results, provider.name, host):
            url = result.url.strip()
            if url and url not in found:
                found[url] = SearchResult(url=url, title=result.title)
        if error is not None:
            break
    return list(found.values()), error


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
