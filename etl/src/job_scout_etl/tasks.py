"""The ETL's task entrypoints: what each Airflow task runs. They hold no Airflow, so the
Seam 2 tests run them against the real webapp with every outside service faked.

Each takes the ETL's settings and, in tests, the HTTP transport every request goes through.
"""

import httpx2

from job_scout_etl import discovery as discovery_run
from job_scout_etl import search_providers
from job_scout_etl.adapters import ADAPTERS
from job_scout_etl.config import EtlSettings
from job_scout_etl.discovery import Discovered
from job_scout_etl.webapp_api import WebappApi

__all__ = ["Discovered", "discovery", "report_adapters"]


async def report_adapters(
    settings: EtlSettings, *, transport: httpx2.AsyncBaseTransport | None = None
) -> list[str]:
    """Report the ATSs the ETL ships adapters for to the webapp, which from then on supports
    those and only those (Endpoint 7). Returns the supported ATSs the webapp answered with."""
    async with WebappApi.open(settings, transport=transport) as webapp:
        return await webapp.report_adapters(ADAPTERS)


async def discovery(
    settings: EtlSettings, *, transport: httpx2.AsyncBaseTransport | None = None
) -> Discovered:
    """Run every active Search on every search host of the supported ATSs through each search
    provider the user has given a key for (all from Endpoint 4), submitting each run's raw
    results (Endpoint 5) and reporting each failed Search (Endpoint 6). With no key or no
    supported ATS, nothing runs. A failed Search does not stop the others, nor fail the task:
    only the webapp's not answering does."""
    async with WebappApi.open(settings, transport=transport) as webapp:
        plan = await webapp.searches()
        async with search_providers.connect(
            plan.search_providers, settings, transport=transport
        ) as providers:
            return await discovery_run.run(webapp, plan, providers)
