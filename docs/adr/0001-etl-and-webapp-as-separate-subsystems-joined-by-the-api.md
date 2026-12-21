# ETL and webapp are separate subsystems joined only by the webapp's API

The ETL (Airflow) and the webapp (FastAPI + React) are separate subsystems, and the ETL reaches application data only through the webapp's HTTP API: it reads the Watchlist and bulk-upserts Job Postings there, and never connects to the application database. We chose this over a shared Postgres with per-subsystem schemas because we wanted the webapp to be the single writer and the boundary between the two to be an explicit contract, accepting the cost of ETL-only endpoints and bulk loads over HTTP.

Airflow is heavier than polling a Watchlist of ATS boards needs; it was chosen deliberately because learning Airflow is a goal of the project, not because the workload demands an orchestrator.

## Consequences

- The Job Posting upsert endpoint must be idempotent, keyed on the ATS, the company and the ATS's own posting id, so re-running a DAG never duplicates.
- The ETL authenticates to the API with a service credential, separate from user login.
- The ETL owns no data store beyond Airflow's metadata database; anything worth keeping (including raw ATS payloads) is sent to the webapp.
- All LLM calls live in the webapp, in a background worker; Airflow only ingests.
- Discovery runs in the ETL too (phase 2): it reads the Searches from the API, runs them against the search provider and submits the raw result URLs (with the result title when the provider's terms allow keeping it; the ETL does not fetch Lead pages). The webapp decides what each URL means (a Watchlist entry, a Lead or nothing), so URL patterns live in one place.
- The webapp also decides which searches run and when (phase 2): the schedule, the caps and the record of past Search Runs are application state, so the ETL asks the API what is due, runs it, and reports what it found and how many requests it used. Airflow only sets how often the ETL asks.
- The Search Providers' keys live in the application database too, and the API hands them to the ETL ([ADR 0006](0006-provider-keys-are-stored-per-owner-unencrypted.md)).
- The ETL's adapters alone decide which ATS are supported (phase 2): at the start of each run the ETL reports its adapter names to the API, and the webapp counts an ATS as supported only if it was in the last report. The webapp keeps the one list of known ATS and their URL patterns, with no supported flag of its own, so a supported ATS is never declared in two places.
- Thin-list ATSs use a generic two-pass contract (phase 2): Pass 1 submits list-only board snapshots without descriptions (`includes_descriptions: false`), and a periodic Pass 2 task reads postings awaiting descriptions from the webapp and submits fetched details back, keeping all external fetching in the ETL and all Screening criteria in the webapp.
