"""The ATS adapters the ETL ships. The ETL reports them to the webapp at the start of every
run, and the webapp supports exactly the ATSs the latest report names (ADR 0001), so an ATS
is never declared supported in two places."""

from job_scout_etl.ashby import Ashby
from job_scout_etl.greenhouse import Greenhouse
from job_scout_etl.lever import Lever

# Each ATS's adapter. A new one is added here.
ADAPTER_CLASSES: tuple[type[Greenhouse | Ashby | Lever], ...] = (Greenhouse, Ashby, Lever)

# The ATSs the ETL has Pipelines for, by the name the webapp's known-ATS registry gives each,
# the same name each adapter pulls its Watchlist entries by
ADAPTERS: tuple[str, ...] = tuple(adapter.ats for adapter in ADAPTER_CLASSES)
