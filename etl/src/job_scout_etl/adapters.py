"""The ATS adapters the ETL ships. The ETL reports them to the webapp at the start of every
run, and the webapp supports exactly the ATSs the latest report names (ADR 0001), so an ATS
is never declared supported in two places."""

from job_scout_etl import ashby, greenhouse, lever

# The ATSs the ETL has Pipelines for, by the name the webapp's known-ATS registry gives each,
# the same name each adapter pulls its Watchlist entries by. Each adapter adds its ATS here.
ADAPTERS: tuple[str, ...] = (greenhouse.ATS, ashby.ATS, lever.ATS)
