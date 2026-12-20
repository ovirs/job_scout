"""The ETL's task entrypoints: what each Airflow task runs. They hold no Airflow, so the
Seam 2 tests run them against the real webapp with every outside service faked.

Each takes the ETL's settings and, in tests, the HTTP transport every request goes through.
"""

import httpx2

from job_scout_etl.adapters import ADAPTERS
from job_scout_etl.config import EtlSettings
from job_scout_etl.webapp_api import WebappApi


async def report_adapters(
    settings: EtlSettings, *, transport: httpx2.AsyncBaseTransport | None = None
) -> list[str]:
    """Report the ATSs the ETL ships adapters for to the webapp, which from then on supports
    those and only those (Endpoint 7). Returns the supported ATSs the webapp answered with."""
    async with WebappApi.open(settings, transport=transport) as webapp:
        return await webapp.report_adapters(ADAPTERS)
