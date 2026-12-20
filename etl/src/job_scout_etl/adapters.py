"""The ATS adapters the ETL ships. The ETL reports them to the webapp at the start of every
run, and the webapp supports exactly the ATSs the latest report names (ADR 0001), so an ATS
is never declared supported in two places."""

# The ATSs the ETL has Pipelines for, by the name the webapp's known-ATS registry gives each.
# None yet: each adapter adds its ATS's name here.
ADAPTERS: tuple[str, ...] = ()
