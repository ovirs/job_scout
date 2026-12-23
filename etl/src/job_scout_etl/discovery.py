"""Discovery: ask the webapp which Search Runs are due, run them, report each, and ask again
until none is (ADR 0001). The webapp decides what is due, from each Target Title's, ATS's and
search provider's frequency and the runs it recorded, and what each URL found means. The ETL
keeps nothing it finds.

A Search Run is one Search on one search host through one search provider: one query, of the
kind the webapp says (a Fresh Run, with its freshness filter, or a Full Sweep), reading at
most the pages it says and making at most the requests it says, retries included: what the
run holds of the provider's Monthly Cap. Its results are submitted in ranking order
(Endpoint 5) under the run id the webapp handed it out with, with the number of requests the
provider answered and of pages read. A run whose query fails is reported failed (Endpoint 6)
first, and what it found, if anything, is then submitted under the same id. It never stops
the other runs. A run is never run twice in one Discovery run, so a report the webapp did not
record cannot keep it asking for ever.

Each Discovery run asks under an id of its own, the same on each of its asks, so that the
webapp hands out to it, and holds for it, what no other Discovery run going on at the same
time is handed. With no search provider in use, or nothing due, nothing is searched or
reported: the webapp says why itself.

What a provider finds is cleaned of characters that cannot be stored (see `unstorable`), so
that one odd result fails nothing: a title is submitted without them, and a result whose link
holds one is left out and logged, since a changed link may lead elsewhere.
"""

import logging
import uuid
from collections.abc import Callable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass

from job_scout_etl import unstorable
from job_scout_etl.retries import Answered
from job_scout_etl.search_providers import (
    SearchFailed,
    SearchProvider,
    SearchProviderKey,
    SearchResult,
)
from job_scout_etl.webapp_api import DueRun, SearchRun, WebappApi

log = logging.getLogger(__name__)

# Connects to the search providers the keys are for, in their order
type Connect = Callable[
    [Sequence[SearchProviderKey]], AbstractAsyncContextManager[Sequence[SearchProvider]]
]


@dataclass(frozen=True)
class Discovered:
    """What a Discovery run did."""

    searches: int  # Searches run, on any host through any provider
    failed: int  # of those, the ones with a run reported failed


async def run(webapp: WebappApi, connect: Connect) -> Discovered:
    """Run the Search Runs the webapp says are due, through the providers `connect` makes for
    their keys, submitting each run's results and reporting each failed run, then ask again,
    until nothing new is due."""
    batch_id = str(uuid.uuid4())
    ran: set[tuple[int, str, str]] = set()
    searched: set[int] = set()
    failed: set[int] = set()
    while True:
        due = await webapp.due(batch_id)
        todo = [each for each in due.search_runs if each.combination not in ran]
        if not todo:
            _log_end(due.search_runs, ran, in_use=bool(due.search_providers))
            break
        async with connect(due.search_providers) as providers:
            by_name = {provider.name: provider for provider in providers}
            for each in todo:
                ran.add(each.combination)
                provider = by_name.get(each.provider)
                if provider is None:  # the webapp names one it hands no key for
                    log.warning(
                        "No key for %s, so Search %d was not run", each.provider, each.search_id
                    )
                    continue
                searched.add(each.search_id)
                if not await _run_on(webapp, provider, each):
                    failed.add(each.search_id)
    log.info("Ran %d Searches, %d failed", len(searched), len(failed))
    return Discovered(searches=len(searched), failed=len(failed))


def _log_end(due: Sequence[DueRun], ran: set[tuple[int, str, str]], *, in_use: bool) -> None:
    if due:
        log.warning("%d Search Runs are still due after this run, and were not run again", len(due))
    elif ran:
        return
    elif not in_use:
        log.info("Searched nothing: no Search Provider is in use in the webapp's Settings")
    else:
        log.info("Searched nothing: no Search Run is due")


async def _run_on(webapp: WebappApi, provider: SearchProvider, due: DueRun) -> bool:
    """Run the Search on its host through the provider and report the run, each URL it found
    once, in ranking order. Whether it went well."""
    answered = Answered(limit=due.max_requests)
    results: Sequence[SearchResult]
    error: str | None = None
    try:
        results = await provider.search(
            [due.target_title, due.location_word],
            due.host,
            answered,
            pages=due.max_pages,
            freshness=due.freshness,
        )
    except SearchFailed as failure:
        results, error = failure.found, str(failure)
    found: dict[str, SearchResult] = {}
    for result in _storable(results, provider.name, due.host):
        url = result.url.strip()
        if url and url not in found:
            found[url] = SearchResult(url=url, title=result.title)
    run = SearchRun(
        run_id=due.run_id,
        search_id=due.search_id,
        host=due.host,
        provider=provider.name,
        kind=due.kind,
        freshness=due.freshness,
        requests=answered.count,
        pages=answered.pages,
    )
    if error is not None:
        log.warning("Search %d failed on %s: %s", due.search_id, due.host, error)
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
