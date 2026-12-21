# Cost controls: proposed tickets

Drafts, not filed yet. Each becomes a sub-issue of #114, labelled `ready-for-agent` unless it says otherwise, with the spec linked. Agents do not set mode labels, so without `full-send` a ticket stops before merge. Section names refer to [spec.md](spec.md).

## Stage 1: first test, Greenhouse only

Runs with the existing #127, #130, #131, #134 and #138.

### A1. Discovery: turn Serper's Google redirect links into real links

Serper returned 751 of 1,064 results as `https://www.google.com/goto?url=…` on 2026-12-20. The webapp drops those, so most of a run is lost. See *Discovery and Search providers* → Real links.

- [ ] The ETL replaces each `google.com/goto` link with the link it leads to before Endpoint 5, by following the redirect (one request, answered 302, target never fetched) or with Serper's `/resolve` endpoint if a check shows it works and costs nothing.
- [ ] Real links are sent unchanged, order is kept, and a URL that appears both ways is sent once.
- [ ] Redirects are resolved a few at a time. One that cannot be resolved is left out and counted in the task's log; it does not fail the Search. If none of a query's redirects resolve, the Search is reported failed.
- [ ] Seam 2 tests cover a mixed page, a redirect that fails, and a malformed link.

Blocked by: nothing.

### A2. Serper and Brave keys in Settings

See stories 55, *Discovery and Search providers* → Keys, ADR 0001 and ADR 0006.

- [ ] Settings has a Search Providers section to add, replace and remove each key, as for LLM Providers. The user-facing API returns keys masked.
- [ ] Saving a key checks it with one search request; a refused key is not saved and the reason is shown.
- [ ] Endpoint 4 returns the Search Providers that have a key, with the key; the ETL runs those and only those.
- [ ] `SERPER_API_KEY` and `BRAVE_API_KEY` are gone from the ETL's settings and `compose.yaml`; one left in `.env` is ignored.
- [ ] The frontend's Caddy refuses `/api/etl/*` with 404, tested on the built image or documented with a command. Keys never appear in logs, task results or XComs.
- [ ] With no key set, Discovery makes no search and Settings and the Searches screen say so.
- [ ] README updated.

Blocked by: nothing.

### A3. Search only the ATSs that have an adapter

See *Discovery and Search providers* → Which ATSs are searched.

- [ ] Endpoint 4 returns the search hosts of supported ATSs only, so an ATS is first searched on the run that first reports its adapter.
- [ ] With no supported ATS, Discovery makes no search request and does not mark Searches as failed.
- [ ] The Searches screen shows which ATSs are searched. README updated.

Blocked by: nothing.

### A4. Record every Search Run and its requests

See *Discovery and Search providers* → Search Runs are recorded, and Endpoints 5 and 6.

- [ ] Endpoints 5 and 6 take one Search Run per Search, host and Search Provider, with `run_id`, `host`, `kind` (`full` for now) and `requests` (answered by the provider, retries included). A retried submission is counted once.
- [ ] Each Search Run is stored with its time, requests, results, companies added, companies left out by the limit, status and error. Runs are kept when their Search is soft-deleted.
- [ ] A Watchlist entry records the Search Run that found it first, and whether it belongs to its ATS's First Run (*Usage, costs and limits* → First Run).
- [ ] One host failing does not stop the Search's other hosts. The Searches screen shows the last run per Search as before, failed if any of its latest runs failed.

Blocked by: A2, A3 (same endpoints).

### A5. Record the tokens of every LLM call

See *Usage, costs and limits* → What is recorded, Automatic or user-started. Past usage cannot be recovered, so this comes before Screening.

- [ ] Each adapter returns the tokens its Provider reports: input, cache read, cache write and output. Refused, malformed and retried calls are recorded too, when the Provider answered.
- [ ] Each call is stored with owner, Provider, model, effort, step, time, outcome, the Job Posting if any, whether it was automatic or user-started, and whether it belongs to a First Run.
- [ ] Existing steps are recorded: Clipping extraction, Evaluation, Cover Letter and location search words. The recording is ready for the Decisions calls of #130 and #134.
- [ ] No page yet; the API returns this month's tokens per Provider, model and step, which Settings shows as a plain table.

Blocked by: nothing.

### A6. User-started work first, several tasks at once

See *Usage, costs and limits* → Order, and story 63.

- [ ] The worker runs `WORKER_CONCURRENCY` tasks at once (4 by default).
- [ ] User-started runs start before any queued automatic run. Automatic Extraction and Evaluation start newest published posting first.
- [ ] A run waiting in the queue is never treated as stuck, however long it waits: today one queued for over an hour is, which a First Run would exceed. A run whose worker died is still recovered.
- [ ] The posting closing before its automatic run starts skips the run without a failure.

Blocked by: nothing.

### A7. Automatic work waits when a Provider account refuses calls

See *Usage, costs and limits* → When a limit is reached, and story 62. Today an empty Anthropic balance (HTTP 400) fails every queued run for good.

- [ ] An answer meaning no credit, a spending limit, or a bad key, from each Provider, is told apart from an invalid request, and a 429 that outlasts its retries counts as one too.
- [ ] The run goes back to waiting instead of failing, and no other automatic work calls that Provider. Work on other Providers goes on.
- [ ] One call is tried every 15 minutes, and at once when a key is saved or the user presses `Try again`; when it works, all waiting work resumes in order.
- [ ] User-started work is still tried, and fails with the Provider's reason.
- [ ] A banner names the Provider, the reason and how many postings wait.
- [ ] The waiting can take other reasons (a Monthly Cap, the First Run Budget), used by later tickets.

Blocked by: A6.

## Stage 2: more ATSs

#139 (Ashby) and #140 (Lever), unchanged.

## Stage 3: Discovery controls

### B1. Search frequency per Target Title, ATS and Search Provider

See *Discovery and Search providers* → Frequencies, What is due, Default frequencies.

- [ ] Settings has a frequency (off, weekly, every 3 days, daily) per ATS and per Search Provider; Screening Rules has one per Target Title, replacing the "search for this" switch (off stays off, on becomes daily).
- [ ] Endpoint 4 returns the due Search Runs: the least frequent of the three wins and off always wins. The ETL runs them, reports each, and asks again until none is due.
- [ ] A combination that never ran is due. A failed one is not handed out again the same UTC day.
- [ ] Unsupported ATSs can be turned on, and their finds become Leads. Greenhouse's two hosts share one setting.
- [ ] Changing a frequency does not create a new Screening Rules version or re-screen anything.
- [ ] The five rows of the spec's example table are tests.

Blocked by: A4.

### B2. Fresh Runs, Full Sweeps and pages per Search Provider

See *Discovery and Search providers* → Fresh Runs and Full Sweeps, Pages.

- [ ] A combination's first run is a Full Sweep; on Serper later ones are Fresh Runs, plus Full Sweeps at their own frequency (every 1, 2, 4 or 8 weeks, or off). When both are due, only the Full Sweep runs.
- [ ] Settings holds the freshness filter (past day, week, month or none), the Full Sweep frequency, and pages per Search Provider. A filter shorter than a frequency in use is refused with the reason, from either side.
- [ ] Brave runs without a filter, 2 pages by default.
- [ ] Each Search Run is recorded with its kind and filter.

Blocked by: B1.

### B3. Monthly request caps, usage and estimate for Search Providers

See *Discovery and Search providers* → Monthly Cap per Search Provider, Estimate.

- [ ] Settings holds a cap per Search Provider (Serper 2,000, Brave 900; can be off) and shows this month's requests.
- [ ] Endpoint 4 never hands out Search Runs whose maximum pages exceed what is left. When the cap stops a Search Provider, the Searches screen and Settings say so and when it resumes; the other one goes on.
- [ ] The estimate for a full month updates as frequencies, pages, filters and Full Sweeps change, before saving.

Blocked by: B2.

### B4. Remove the limit on companies added

- [ ] `limit_companies_per_run`, its table column, API and form are removed, and every company found is added at once. First Run attribution no longer refers to it. README updated.

Blocked by: B3.

## Stage 4: costs

### C1. Model prices and the cost of each call

See *Usage, costs and limits* → Cost.

- [ ] A dated price table ships for the current models of the three Providers and the screening model, checked against each Provider's price page. Settings shows it and lets the user override or add a price.
- [ ] Each call's cost is saved with it. Calls recorded earlier get theirs once. Changing a price leaves saved costs alone.
- [ ] A model with no price cannot be the default of a step that runs automatically, and Settings says why. One already chosen makes its automatic work wait until a price is entered.

Blocked by: A5, A7, #130.

### C2. Costs page

See *Usage, costs and limits* → Costs page.

- [ ] A Costs page shows this month's cost per LLM Provider, daily Evaluation cost, First Run cost per ATS, and each step split into automatic and user-started, with a choice of past months.
- [ ] It shows requests per Search Provider, against their caps when set.

Blocked by: C1, #131.

### C3. What Discovery finds for its requests

See story 66.

- [ ] The Costs page shows, for the last 30 days and all time: requests, companies added, and companies with at least one screened-in posting, per ATS, per Search Provider, and for Fresh Runs against Full Sweeps.
- [ ] Companies rejected by Discovery do not count. The first Search Run to find a company gets the credit.

Blocked by: C2, B2, #134.

### C4. Monthly dollar cap per LLM Provider

See *Usage, costs and limits* → Monthly Cap per LLM Provider, When a limit is reached.

- [ ] Settings holds a cap per LLM Provider (25 by default; can be off). First Run calls do not count.
- [ ] At the cap, automatic work on that Provider waits as in A7, and resumes on the 1st (UTC) or when the cap is raised. User-started work runs and counts.
- [ ] Each waiting posting offers `Evaluate now`.

Blocked by: C2.

### C5. First Run Budget

See *Usage, costs and limits* → First Run Budget.

- [ ] Settings holds one amount for all First Runs (75 by default; can be off). First Run work draws on it, not on the Monthly Caps, and waits when it is spent until it is raised.
- [ ] The Costs page shows what is spent of it.

Blocked by: C4.

### C6. Confirm "Re-run all" with its cost

- [ ] `Re-run all I have not acted on` shows the number of postings and the estimated cost on the chosen model before it starts, and says so when there is no past Evaluation to estimate from.

Blocked by: C1.

## Later

### D1. Update model prices automatically (`needs-triage`, very low priority)

Explore how to keep the price table current for all models that are not hidden. Providers' model listings do not include prices, so it needs a source to be found. After everything else in phase 2.

## Changes to existing tickets

- **#130 Screening**: its Decisions calls are recorded (A5), run as automatic work (A6), and wait when Google's account refuses them (A7). Add A5 and A7 as blockers.
- **#131 Extraction and Evaluation**: automatic runs follow A6's order and A7's waiting. Blocked through #130.
- **#133 Evaluate anyway**: counts as user-started.
- **#134 Rejection gate**: its Decisions call is recorded, and when it cannot run the company waits for its next pull with nothing of its board stored.
- **#123 Leads screen**: while no unsupported ATS is searched, the screen says so.
