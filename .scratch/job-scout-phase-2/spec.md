# Job Scout phase 2: automated Discovery, ATS Pipelines, Screening, Watchlist, and Leads

Status: ready-for-agent

Tracking parent issue: [#114](https://github.com/ovirs/job_scout/issues/114). Synthesised from the wayfinder map [Phase 2: automated discovery](https://github.com/ovirs/job_scout/issues/87), its 18 resolved tickets ([#88](https://github.com/ovirs/job_scout/issues/88), [#89](https://github.com/ovirs/job_scout/issues/89), [#90](https://github.com/ovirs/job_scout/issues/90), [#91](https://github.com/ovirs/job_scout/issues/91), [#92](https://github.com/ovirs/job_scout/issues/92), [#93](https://github.com/ovirs/job_scout/issues/93), [#94](https://github.com/ovirs/job_scout/issues/94), [#95](https://github.com/ovirs/job_scout/issues/95), [#96](https://github.com/ovirs/job_scout/issues/96), [#98](https://github.com/ovirs/job_scout/issues/98), [#99](https://github.com/ovirs/job_scout/issues/99), [#100](https://github.com/ovirs/job_scout/issues/100), [#101](https://github.com/ovirs/job_scout/issues/101), [#102](https://github.com/ovirs/job_scout/issues/102), [#106](https://github.com/ovirs/job_scout/issues/106), [#107](https://github.com/ovirs/job_scout/issues/107), [#108](https://github.com/ovirs/job_scout/issues/108), [#111](https://github.com/ovirs/job_scout/issues/111)), the cost controls planning session of 2026-12-20 ([findings](research/discovery-repeat-and-freshness-check.md)), the [glossary](../../GLOSSARY.md), and ADRs [0001](../../docs/adr/0001-etl-and-webapp-as-separate-subsystems-joined-by-the-api.md)–[0006](../../docs/adr/0006-provider-keys-are-stored-per-owner-unencrypted.md).

## Problem Statement

After two months of using phase 1, every interview came from small or unfamiliar companies found through active searching—none came from a hand-kept company list. Manual copy-and-paste works once a Job Posting is already in front of the user, but finding relevant postings across hundreds of unfamiliar companies every day is the bottleneck. Watching company boards by hand does not find new companies, and pulling entire boards without cheap pre-filtering floods costly Evaluations with unrelated roles, wrong locations, Aggregators, and IT Services Firms. Meanwhile, relevant postings on unsupported ATS platforms have nowhere to land, so the user has no visibility into which unsupported ATSs matter most or a fast way to bring those finds into their workflow.

## Solution

Phase 2 adds automated Discovery, ATS Pipelines, Screening, a Watchlist, and Leads, built as a separate Python Airflow ETL subsystem joined to the existing webapp exclusively over the webapp's HTTP API (ADR 0001).

The user states what they want once as versioned **Screening Rules**: plain **Target Titles** (each with an optional list of **Focuses** describing what the work centres on and what it is not, plus a toggle for whether Discovery searches for it) and **Acceptable Locations** (each with up to two editable search words written once by an LLM on save). The webapp automatically generates **Searches** from those rules.

Each day, an Airflow DAG reports its active ATS adapters to the webapp, asks it which Search Runs are due, runs them via Serper (default) and Brave (optional second source), and submits the raw result URLs with the requests it used. The user sets how often each Target Title, ATS and Search Provider is searched, and a Monthly Cap for each Search Provider and LLM Provider. The webapp classifies every URL in one place: companies on supported ATSs join the **Watchlist**, and posting URLs on known unsupported ATSs become **Leads** on their own screen, where the user can open them, convert them to Manual Entries via the prefilled Clipping flow, dismiss them, or ignore a company—while seeing which unsupported ATSs have the most distinct companies found.

The same daily DAG then pulls every watched board through two non-blocking adapter waves: **Wave 1** pulls full boards in one request from **Greenhouse**, **Ashby**, and **Lever**; **Wave 2** adds a generic two-pass flow for thin-list ATSs, starting with **Workday** (Pass 1 reads paged job lists; a periodic hourly DAG runs Pass 2 to fetch public job pages' JSON-LD only for postings that pass initial Screening). Newly discovered boards pass an Aggregator, IT Services Firm, and test-board check before any postings enter the database.

The webapp stores every Job Posting from watched boards (ADR 0002), excludes board-wide boilerplate from change hashing with hysteresis while keeping complete descriptions intact, and runs cheap Screening through the Gemini Decisions API (default **gemini-decision-2**) over title, location, matched Target Title, and Focuses. Postings that screen in proceed to LLM extraction and **Evaluation** (defaulting to Claude Sonnet 5.5 at explicit `medium` effort) and land in the phase 1 Triage inbox; postings that screen out stay visible on a near-miss-first **Screened out** list with live threshold tuning in Settings and an **Evaluate anyway** override.

## User Stories

### Screening Rules and generated Searches

1. As the user, I want to define my **Target Titles** as plain job titles (such as `Staff Software Engineer` or `Data Engineer`) in one place, so that both Discovery and Screening use the same criteria without repeating myself.
2. As the user, I want to set how often Discovery searches for each Target Title (off, weekly, every 3 days or daily; daily by default), so that I can spend fewer searches on a title, or none, while still screening for it on watched boards.
3. As the user, I want to add one or more **Focuses** to a broad Target Title, stating both what the work centres on (required) and what it is not (optional, prompted), so that generic titles like Senior or Staff Software Engineer are narrowed by their description before costly Evaluation.
4. As the user, I want a Target Title with no Focuses to screen on title and location alone, and a Target Title with several Focuses to screen in when any Focus fits, so that narrow titles need no extra rules and multi-focus roles stay easy to express.
5. As the user, I want to define my **Acceptable Locations** stating way of working and place together (such as `"remote in US"` or `"remote, hybrid or on-site in New York City"`), so that Screening tells US-eligible remote roles apart from non-US remote roles.
6. As the user, I want an LLM to generate up to two plain search words for each Acceptable Location when I save it, shown next to the location and editable by me, so that Discovery searches cleanly without me crafting query strings by hand.
7. As the user, I want the LLM step that generates location search words to have its own default model choice in Settings, so that I can pick a cheap model for it independently of Evaluation and Cover Letters.
8. As the user, I want Screening Rules versioned as a single **User Input** set, so that every Screening Score records the exact version of rules that produced it.
9. As the user, I want saving a change to Screening Rules to automatically re-screen every open Pipeline Job Posting (never Manual Entries or closed postings), so that tightening or loosening my criteria takes effect across all open boards.
10. As the user, I want **Searches** generated and soft-deleted automatically from my searchable Target Titles and Acceptable Location search words, so that I never maintain a separate search list and Watchlist entries keep pointing at the Search that found them.
11. As the user, I want a **Searches** screen grouped by Target Title showing each Search's last run time and status (OK or failed with error), companies added (total and last 7 days), Leads found, and—from companies that Search added first—postings screened in, triaged Interested, and turned into Applications, so that I can judge which Searches actually produce interviews.

### Discovery and the Watchlist

12. As the user, I want Discovery to run what is due each day in Airflow before the board pulls, so that a company discovered in the morning has its postings pulled, screened, and evaluated the same day.
13. As the user, I want Discovery to run one query per Target Title, search word and host of each ATS I have it search (no `OR` chains), using Serper by default and Brave as an optional second source, with cheap **Fresh Runs** at the frequency I set and an occasional **Full Sweep**, so that coverage is high at a low cost.
14. As the user, I want every company Discovery finds added at once, with spending held by Monthly Caps and the First Run Budget instead of a limit on companies per day, so that no find is dropped only to be paid for again later.
15. As the user, I want newly discovered companies on a supported ATS to be checked for Aggregators, IT Services Firms, and ATS test/sandbox boards after their first pull and before their snapshot is ingested, so that staffing agencies, consultancies, and demo boards never pollute my database or spend Evaluations.
16. As the user, I want companies rejected by Discovery kept in a **Rejected by discovery** list on the Watchlist screen with the reason (rule or score) and an `"Add anyway"` override, so that false positives are transparent and recoverable, and Discovery never wastes work re-checking them.
17. As the user, I want every Watchlist entry to record its origin (added manually by me, or discovered by a named Search on a date) and start unverified until its first successful pull, so that I can see where every watched company came from and whether its board works.
18. As the user, I want to add a company to the Watchlist manually by pasting its board URL (never checked by the Aggregator/IT Services Firm filter), so that I can watch any employer I choose.
19. As the user, I want the URL parser to tell me clearly if Pipelines have not reported their adapters yet, or if I paste an EU Greenhouse (`job-boards.eu.greenhouse.io`) or EU Lever (`jobs.eu.lever.co`) URL that is not supported yet, so that I get an honest explanation instead of a generic error.
20. As the user, I want a Manual Entry whose URL matches a supported ATS not yet on my Watchlist to offer to add that company to the Watchlist, so that one manual find can grow my watched companies.
21. As the user, I want to rename any Watchlist entry and have that name apply to all its Job Postings without later pulls overwriting my rename, so that ugly URL slugs stay clean.
22. As the user, I want removing a Watchlist entry to soft-delete it, keep its already-stored postings, and prevent Discovery from ever re-adding it (while still letting me re-add it by pasting its URL), so that companies I remove stay gone.
23. As the user, I want Watchlist entries never to be retired merely for having no screened-in postings, so that companies hiring in waves remain watched.
24. As the user, I want any Watchlist entry (discovered or pasted) that fails 7 consecutive daily pulls to be marked **broken**, stop being pulled, and close its open postings with that date—while rediscovering or re-pasting it gives it another try—so that dead boards do not fail forever.
25. As the user, I want HTTP 429 rate-limit deferrals on Workday never to count toward the 7-consecutive-failures broken-board rule and never to close postings, so that a Cloudflare cooldown never destroys healthy Watchlist entries.

### ATS Pipelines, Envelope mapping, and lifecycle

26. As the user, I want Wave 1 Pipelines to pull full boards in one request from **Greenhouse** (both US/global hosts and `?for=` embeds), **Ashby**, and **Lever**, so that the dominant employer ATSs work end to end right away without waiting on Workday.
27. As the user, I want Wave 2 to add a **Workday** Pipeline built on a generic two-pass ETL contract (Pass 1 list pulls in the daily DAG, Pass 2 public JSON-LD job-page fetches in an hourly DAG), so that Workday boards work politely without touching Workday's throttled `cxs` description endpoint and future thin-list ATSs can reuse the same contract.
28. As the user, I want all ATS adapters to convert HTML descriptions into clean, complete plain text preserving headings, paragraph breaks, and bullet lists—and append structured Lever, Ashby, and Workday compensation as a short `Compensation` section—so that descriptions read cleanly and salary data is visible to Extraction, Evaluation, Deal Breakers, and Evidence Match.
29. As the user, I want every Pipeline Job Posting to store its optional ATS published date separately from when Job Scout first saw it, and to backfill `workplace_type` from Extraction only when the ATS supplied none, so that ATS facts are never overwritten or conflated with local discovery dates.
30. As the user, I want repeated board-wide boilerplate paragraphs excluded from change hashing (with hysteresis) while kept intact in the stored description, so that a company tweaking its EEO footer or benefits blurb does not trigger spurious re-evaluations across the whole board.
31. As the user, I want a boilerplate-only edit to update the stored description and re-locate Evidence Match highlights in code at zero LLM cost—warning me if a quoted boilerplate passage changed and can no longer be highlighted—so that my view stays fresh without re-running Evaluations.
32. As the user, I want a substantive edit on an unacted Pipeline posting to re-screen and (if screened in) re-extract and re-evaluate it, while an edit on an Acted-on posting keeps its existing Evaluation marked outdated and never moves it out of its list, so that my past Triage and Applications stay anchored to what I judged.
33. As the user, I want a posting absent from a complete board snapshot to close automatically (requiring 2 consecutive empty complete snapshots on boards with 5 or more open postings, and verifying Lever `200 []` sites against HTTP 404), and to reopen cleanly if it reappears, so that transient API glitches never wipe out a board.
34. As the user, I want a new Pipeline posting on the same board with the exact same `content_hash` as an earlier posting to link automatically as a repost (`Repost of …`) without auto-merging, so that reposted roles are obvious without losing history.
35. As the user, I want a Pipeline posting that resembles an existing Manual Entry from the same company to be flagged as a possible duplicate for my confirmation—never merged automatically—with confirmation letting the Pipeline posting take over the Application and Notes, so that manual finds seamlessly graduate to Pipeline tracking when confirmed.
36. As the user, I want Workday boards over 2,000 postings paged by facet without losing postings, and all Workday traffic paced strictly one request at a time with cluster and run circuit breakers on HTTP 429, so that my home IP is never locked out of Workday.
37. As the user, I want pending and failed Pass 2 detail-fetch counts visible in the Watchlist/Settings status area with a manual `"Retry failed fetches"` action, so that failed detail fetches never vanish silently.

### Screening, tuning, and Evaluation

38. As the user, I want every open Pipeline posting screened automatically with the model selected in Settings (default **gemini-decision-2**) for title match, location acceptability, matched Target Title attribution, and (when applicable) Focus fit, so that only relevant postings reach costly Extraction and Evaluation.
39. As the user, I want thin-list Pass 1 postings with a concrete location screened on both title and location before fetching their description, and those with blank or `"N Locations"` screened on title first and on location + Focus after Pass 2 returns the full page, so that Pass 2 fetches only plausible matches.
40. As the user, I want to keep every Screening Score, preview posting threshold changes for free and confirm any missing Focus checks before saving, so that I pay for Evaluation only after a posting passes Screening.
41. As the user, I want switching the shared screening model to reset all five thresholds to its shipped defaults, re-screen open Pipeline postings and use the new model for future Discovery checks, so that earlier board decisions stand and each model uses its own calibration.
42. As the user, I want a **Screened out** list beside the inbox showing open Pipeline postings that failed Screening, filterable by failing question (title, location, or Focus), sorted near-misses-first by distance below threshold, showing each posting's Screening Scores (and `"Description not fetched"` where applicable), so that I can spot and fix overly tight rules or thresholds.
43. As the user, I want an **Evaluate anyway** action on any screened-out posting (persisting across future re-screens, and triggering a Pass 2 fetch first if its description has not been fetched yet), so that I can rescue any borderline posting in one click.
44. As the user, I want a clear banner when no Google Provider key is configured—storing Pipeline postings unscreened without any keyword fallback—and a backlog indicator in Settings while the worker paces itself within the Gemini free tier, so that I always know why postings are waiting.
45. As the user, I want Evaluation to recommend and support **Claude Sonnet 5.5** at explicit `medium` effort as the default choice (saving ~65% over Opus 5.5 at medium without missing Deal Breakers), so that daily discovery runs remain affordable.

### Leads

46. As the user, I want a top-level **Leads** screen under **Scouting** showing postings found on known unsupported ATSs (never mixing them into Job Postings tabs), so that unsupported finds stay cleanly separated from full Job Postings. An unsupported ATS is searched only once I turn it on, so the screen says so while none is.
47. As the user, I want a top summary on the Leads screen listing currently unsupported ATSs ordered by all-time distinct companies found alongside each ATS's current open Leads count—clicking an ATS to filter—so that real data tells me which ATS adapter to build next.
48. As the user, I want Leads deduplicated on parsed `(ats, company, posting_id)` from posting URLs only (dropping bare board root URLs), keeping Serper's result title when available and backfilling it if Serper later finds a Brave-only Lead, without the ETL ever scraping Lead pages.
49. As the user, I want **Open**, **Saved**, **Dismissed**, and **Expired** tabs on the Leads screen with infinite scroll (50 per batch, newest first) and filters for company/title, ATS, and first-seen date range, so that I can scan Leads quickly without pagination clutter.
50. As the user, I want actions on an Open Lead to **Open** it in a new tab, **Add as posting** (opening the Clipping paste overlay prefilled with the Lead's URL and marking the Lead **Saved** linked to the Job Posting only when confirmed), **Dismiss** it (with **Restore** within 14 days), or **Dismiss company** (dismissing all its open Leads, suppressing future Leads from that `(ats, company)`, and excluding it from ATS counts, reversible via an **Ignored companies** list).
51. As the user, I want confirming a Clipping submitted via the global `+ Add posting` button whose URL matches an open Lead's `(ats, company, posting_id)` to automatically mark that Lead **Saved** and link it to the new Manual Entry, so that manual pastes stay in sync with Leads.
52. As the user, I want unacted Open Leads to expire automatically 14 days after `first_seen_at` (staying stored for deduplication and ATS counts, while still allowing Open and Add as posting), so that stale links do not accumulate forever.
53. As the user, I want Open Leads on an ATS to automatically transition to **Superseded** (hidden from the UI, leaving Expired, Dismissed, and Saved Leads untouched) as soon as the ETL reports an adapter for that ATS, so that shipping Wave 2 (Workday) or future adapters cleans up the Leads screen automatically.

### Operating and documentation

54. As a self-hoster or open-source user, I want Docker Compose to start the Airflow ETL alongside the webapp with configuration via environment variables, and the README to document Google AI Studio key setup (including free vs paid tier limits and data-use terms, and what data is sent), the known-ATS registry, and the US/global host limitation, so that anyone can run or extend phase 2 cleanly.

### Search Providers, costs and limits

55. As the user, I want to add, replace and remove my Serper and Brave keys in Settings, as I do for LLM Providers, so that I can set up and change Discovery on my home server without editing files or restarting anything.
56. As the user, I want to set how often each ATS and each Search Provider is searched (off, weekly, every 3 days or daily), with the least frequent of title, ATS and Search Provider winning and "off" always winning, so that I control search cost at each level and can pause Brave without removing its key.
57. As the user, I want a new Target Title or location searched on the next daily run whatever its frequency, so that a change takes effect at once.
58. As the user, I want to set the freshness filter of Fresh Runs, how often Full Sweeps run, and the pages read per Search Provider, so that I can tune cost against coverage without a code change.
59. As the user, I want a Monthly Cap in requests for each Search Provider, and an estimate of what my current settings will use that updates as I change them, so that search never costs more than I decided. When a cap is reached, Discovery on that Search Provider stops until the next month and says so.
60. As the user, I want a Monthly Cap in dollars for each LLM Provider, so that automatic Screening, Extraction and Evaluation cannot run away with my credit.
61. As the user, I want a separate one-off First Run Budget, so that the first flood of postings from an ATS does not use up the Monthly Cap of ongoing work.
62. As the user, I want postings that a cap, the First Run Budget or an empty Provider account holds back to wait, never be dropped or marked failed, with a banner naming the reason, how many wait and when work resumes, so that I always know what is happening and lose nothing.
63. As the user, I want work I start myself to go ahead of automatic work and never be blocked by a cap, so that the app stays responsive during a First Run.
64. As the user, I want waiting postings evaluated newest published first, so that fresh postings are not stuck behind old ones.
65. As the user, I want a **Costs** page showing this month's use against each cap, First Run spending, daily Evaluation cost, and each step's cost split into automatic and user-started work, so that I know what the app costs me and why.
66. As the user, I want to see requests spent, companies added, and companies with at least one screened-in posting per ATS, per Search Provider, and for Fresh Runs against Full Sweeps, so that I can turn off what does not find me anything.
67. As the user, I want a price table shipped with the app that I can edit, and each call's cost kept as it was when the call ran, so that costs stay right when prices or models change.
68. As the user, I want `"Re-run all I have not acted on"` to show how many postings it will run and the estimated cost before it starts, so that one click never costs me a surprise.

## Implementation Decisions

### Subsystem layout, Airflow topology, and service auth

- **Two subsystems joined only by HTTP (ADR 0001)**: phase 2 adds an `etl` Python project (`uv`) running Airflow with its own Postgres metadata database in Docker Compose alongside the webapp. The ETL never connects to the webapp database and owns no application state.
- **Service credential**: all 9 ETL-facing endpoints on the webapp authenticate via a dedicated service credential configured through environment variables shared between the webapp API and Airflow (separate from user login, which remains out of scope).
- **2-DAG Airflow topology**:
  - **DAG 1 (Daily)**: `report_adapters` → `discovery` → parallel per-ATS board-pull tasks (`pull_greenhouse`, `pull_ashby`, `pull_lever` with `includes_descriptions=true`; `pull_workday_p1` with `includes_descriptions=false`, `pool="workday"` of size 1, `retries=0`). Future thin-list ATSs add a parallel branch here.
  - **DAG 2 (Periodic, hourly)**: generic `fetch_missing_details` task (calls Endpoint 8, dispatches to the matching ATS adapter to fetch details, submits via Endpoint 9; instant no-op when empty). Workday detail fetches share `pool="workday"` (size 1) with `pull_workday_p1` so Pass 1 and Pass 2 never hit Workday concurrently.
- **Backend package structure (ADR 0004)**: new domain concepts in the webapp backend follow the one-package-per-domain-concept layout (e.g., `ats_registry` / `watchlist`, `searches` / `discovery`, `leads`, `screening`, `etl_api`), each registered in the downward-only import contract and table registry.

### 9-endpoint ETL-facing HTTP contract

Every endpoint below requires the ETL service credential and is idempotent on retry:

| # | Method & Purpose | Payload / Behaviour |
|---|---|---|
| 1 | `GET` Watchlist | Returns active (non-deleted, non-broken) Watchlist entries (filterable by `ats`): `ats`, `ats_board`, `verified`, `company_name`. |
| 2 | `POST` board snapshot | Accepts gzip-compressed JSON up to 150 MB uncompressed: `{pull_id, ats, ats_board, complete, includes_descriptions, board_name?, postings[]}` where each posting has `ats_posting_id`, `title`, `location_text`, `workplace_type`, `description` (nullable when `includes_descriptions=false`), `url`, `ats_published_at`, `raw_payload`. When `includes_descriptions=false`, never wipes previously fetched descriptions on existing postings. `pull_id` is made by the ETL, one per pull of a board and the same on every retry, so a retry of a pull already recorded changes nothing. |
| 3 | `POST` board pull outcome | Reports a non-snapshot pull outcome: `{pull_id, ats, ats_board, outcome: "failed" \| "rate_limited", error}`. `"failed"` increments the consecutive failure counter toward the 7-day broken-board rule; `"rate_limited"` records status without incrementing failures or closing postings. |
| 4 | `POST` hand out due Search Runs | Asked with `{batch_id}`, made by the ETL once per Discovery run and sent with each of its asks. Returns the Search Providers in use with their keys, and the Search Runs that are due and fit in what is left of their Search Provider's Monthly Cap, in order: `{run_id, search_id, target_title, location_word, host, provider, kind: "fresh" \| "full", freshness, max_pages, max_requests}`. Each run is handed out under a `run_id` the webapp makes, which the ETL reports it under, and holds `max_requests` (its pages) of the cap until a report of that `run_id`; the ETL makes no more requests than that on it, retries included. A combination handed out to another batch and not reported is not handed out again for 6 hours; asked again under the same batch, a run it holds, not reported and still due, is handed out again under the same `run_id`. and one it reported is not handed out to it again, though due again. (Changed from `GET` on 2026-12-23, #191: handing out holds part of the cap.) |
| 5 | `POST` Search results | Submits one Search Run's raw result list: `{run_id, search_id, host, provider, kind, freshness, requests, pages, results: [{url, title?}]}`; `run_id` is the one Endpoint 4 handed the run out under (#191; made by the ETL before), so a retried submission is counted once (`title` populated for Serper, `null` for Brave). Webapp classifies every URL into Watchlist entry, Lead, ignored, or dropped. |
| 6 | `POST` Search failure | Reports a failed Search Run (`{run_id, search_id, host, provider, kind, freshness, requests, pages, error}`), displayed on the Searches screen. |
| 7 | `POST` adapter report | ETL reports its active adapter names (`{adapters: [...]}`) at the start of each run. Replaces the webapp's last-reported supported-ATS set and transitions **Open** Leads on any newly supported ATS to **Superseded**. |
| 8 | `GET` postings needing details | Returns open postings with `detail_fetch_status == "pending"` (filterable by `ats`): `ats`, `ats_board`, `ats_posting_id`, `url`. |
| 9 | `POST` posting details | Accepts a batch of Pass 2 outcomes per posting: either fetched details (`ats`, `ats_board`, `ats_posting_id`, `description`, optional `title`, `location_text`, `workplace_type`, `ats_published_at`, `board_name`, `raw_detail_payload`) or a fetch outcome (`not_found`, `parse_error`, `transient_error`, `rate_limited`, `error`). |

### Known-ATS registry and URL classification

- Single declarative registry in webapp code (no "supported" flag), shipping with **8 ATSs (9 search hosts)**:
  1. **Greenhouse**: `job-boards.greenhouse.io`, `boards.greenhouse.io` (plus `?for=` embed URLs)
  2. **Ashby**: `jobs.ashbyhq.com`
  3. **Lever**: `jobs.lever.co`
  4. **Workday**: `myworkdayjobs.com`
  5. **iCIMS**: `icims.com`
  6. **Workable**: `apply.workable.com`
  7. **Rippling**: `ats.rippling.com`
  8. **SmartRecruiters**: `jobs.smartrecruiters.com`
- **Supported derivation**: an ATS is supported iff its name appeared in the latest Endpoint 7 report. Before the first report, zero ATSs are supported and manual Watchlist paste informs the user that Pipelines have not reported yet.
- **EU host recognition**: `job-boards.eu.greenhouse.io` and `jobs.eu.lever.co` are recognized by the URL parser solely to return a clear *"EU Greenhouse / EU Lever boards are not supported yet"* message on manual paste (and are not searched or pulled in phase 2).
- **URL classification rules**:
  - Supported ATS board or posting URL → extract `(ats, ats_board)` and create an unverified Watchlist entry unless the board is already on the Watchlist, was soft-deleted by the user, or was rejected by Discovery.
  - Known unsupported ATS **posting** URL → extract `(ats, company, posting_id)` and upsert a **Lead** (unless `(ats, company)` is ignored). Bare board root URLs are dropped.
  - Any other URL → dropped.

### Discovery and Search providers

- **Swappable Search Provider interface** in the ETL with two adapters: **Serper** (default) and **Brave** (optional second source).
- **Keys**: entered in Settings, stored per owner like LLM Provider keys and masked in the user-facing API (ADR 0006). Saving a key checks it with one search request, which counts as use; a refused key is not saved. The ETL gets the keys from Endpoint 4 and keeps them in memory only. The frontend's proxy refuses `/api/etl/*`. `SERPER_API_KEY` and `BRAVE_API_KEY` in the environment are no longer read. With no key set, Discovery runs nothing and Settings and the Searches screen say so.
- **Query shape**: one query per Search, host and Search Provider (`"<target_title>" "<location_word>" site:<host>`), no `OR` chains.
- **Real links**: since October 2026, Serper may return a result's link as a Google redirect (`https://www.google.com/goto?url=…`). On 2026-12-20 this was 751 of 1,064 results. The ETL replaces each with the real link before submitting; the webapp never fetches (ADR 0001). Google answers a robot that asks where one leads with a check, so the ETL never asks it (changed 2026-12-25, #254): Serper's `/resolve` endpoint resolves them, at no cost in credits, some at a time. The ETL asks again for the rest, no sooner than Serper's `retryAfter`, for up to 5 minutes a query (`SEARCH_RESOLVE_LIMIT_SECONDS`), while other queries are searched. A link still unresolved is replaced by its board's URL when Serper's `displayedLink` names one on a Greenhouse, Ashby or Lever search host, and is left out otherwise. A query with more than half of its Google links left out fails, and still submits what it found.
- **Which ATSs are searched**: each ATS has a frequency. A supported ATS (one with an adapter) starts on; an unsupported one starts **off**, and the user turns it on when they want its Leads. Greenhouse's two hosts share one setting. Until the frequency settings exist, exactly the supported ATSs are searched.
- **Frequencies** (off, weekly, every 3 days, daily) are set per Target Title, per ATS and per Search Provider. For each combination of title, ATS and Search Provider the **least frequent wins**, and off always wins:

  | Title | ATS | Search Provider | Runs |
  |---|---|---|---|
  | daily | Ashby, daily | Serper, daily | daily |
  | daily | iCIMS, weekly | Serper, daily | weekly |
  | daily | Ashby, daily | Brave, weekly | weekly |
  | weekly | Ashby, daily | Serper, daily | weekly |
  | any | Workable, off | any | never |

- **What is due**: the webapp decides, from the Search Runs it has recorded (ADR 0001). A combination of Search, host and Search Provider is due when its last successful run is at least its frequency old, counted in UTC days, or when it never ran, so a new title or location is searched on the next daily run. A run that failed is not handed out again the same UTC day. The ETL repeats "ask what is due, run it, report" until nothing is due.
- **Fresh Runs and Full Sweeps**: the first run of a combination is a Full Sweep. On Serper, later runs are Fresh Runs with a freshness filter (past day, past week, past month or none; past week by default, sent as `tbs=qdr:…`), plus a Full Sweep every 1, 2, 4 or 8 weeks or never (4 by default). A filter shorter than a frequency in use is refused, since days would be missed. When both are due, only the Full Sweep runs. Brave's filter hides most ATS results (#90), so all its runs are Full Sweeps at its own frequency. Only the past-week filter has been tested.
- **Pages**: at most 6 of 10 results on Serper (it returned 4 at most on 2026-12-20) and 2 of 20 on Brave by default, each a Setting.
- **Default frequencies**: Greenhouse, Ashby, Lever and Workday every 3 days once supported; other ATSs weekly when turned on; Serper daily; Brave weekly; each Target Title daily.
- **Search Runs are recorded** in the webapp: Search, host, Search Provider, kind, filter, when, requests answered, status and error. Each Watchlist entry keeps the Search Run that found it first, next to its Search.
- **Monthly Cap per Search Provider**, in requests: Serper 2,000 and Brave 900 by default, each can be changed or turned off. The webapp hands out only Search Runs whose maximum pages fit in what is left of the month. A First Run's searches count. Every request the Search Provider answered counts, failures and retries included, and key checks, a refused key's too, but not calls to Serper's `/resolve`, which cost no credits and may be made by a run that used up its requests (#254); a run counts once, by the first report of its `run_id`, in the month it was handed out. A run handed out holds its pages until reported under its `run_id`, then counts what it used; one never reported goes on holding them for its month (#191). A cap fewer than a run's pages stops Discovery on it until the cap is raised or turned off, or a run reads fewer pages. Key checks, which the user starts, are never held back by the cap.
- **Estimate**: Settings shows this month's requests so far and a full month's estimate for the settings on screen, before saving. It uses the average pages of past Search Runs for the same host, Search Provider and kind, or the maximum pages where there are none. (As built in #191: 30 days replayed with the rules of Endpoint 4 from each combination's history, each run at a request a page, at the average pages past successful runs read, up to its pages; Discovery's settings in Settings are saved only when the user presses Save.)
- **Terms compliance**: Brave results are submitted as URLs only (`title: null`, no snippets); Serper results include optional `title` for Leads. Neither provider's snippets are stored, and raw search results are transient.
- **No limit on companies added**: `limit_companies_per_run` and its form are removed in delivery stage 3. Until then it stays, as a way to keep the first tests small.

### Usage, costs and limits

- **What is recorded**: every LLM and Decisions call, failed ones and retries included, with its Provider, model, effort, step, tokens (input, cache read, cache write, output, where reported), whether it was automatic or user-started, whether it belongs to a First Run, and its time. Steps are Screening, the Discovery board check, extraction, Evaluation, Cover Letter and location search words.
- **Automatic or user-started**: user-started work is the direct result of a user's action on one item or an explicit re-run: a Manual Entry's extraction and Evaluation, a location's search words, `Evaluate anyway`, `Evaluate now`, any re-run or retry, and Cover Letters. Everything else is automatic, including what follows from saving Screening Rules, a threshold or a screening model.
- **First Run**: an ATS's First Run covers the companies Discovery adds from the first time it searches that ATS, until every active Search has succeeded on each of that ATS's hosts at least once since the First Run began (successes may span UTC days, since Searches run at their own frequencies), on the first UTC day that the company limit, while it exists, left none out. (Changed from a same-day requirement on 2026-12-23, #189.) All automatic work on the postings of those companies' first pull belongs to it, however late it runs.
- **Cost** is saved in dollars with each call. Multiply the token counts for input, cache reads, cache writes and output by their respective prices at call time and sum the results. A dated price table ships in the code. The user can add or override prices in Settings.
  - User-started calls go ahead even when the model has no price. Record their tokens and mark the cost as unknown. An unknown cost is distinct from $0.
  - Use the first shipped price table to calculate costs for earlier calls. If a model is missing from the table, its calls keep an unknown cost. When a price first becomes available for that model, calculate each unknown cost once from the recorded tokens. Later price changes leave saved costs unchanged.
  - Settings prevents choosing an unpriced model as the default for a step that runs automatically and explains why. If the model was already chosen, automatic work on it waits until a price is added, then resumes. Priced models on the same Provider can still run.
- **Monthly Cap per LLM Provider**, in dollars: 25 by default for each, can be changed or turned off. It counts the calendar month in UTC and all of the Provider's calls except a First Run's.
- **First Run Budget**, in dollars: one amount for all First Runs, 75 by default, can be changed or turned off. It counts First Runs' calls to all LLM Providers.
- **When a limit is reached** or a Provider refuses calls because of its account (no credit, a spending limit, a bad key), automatic work on it **waits**:
  - Nothing fails or is dropped: postings stay unscreened, not extracted or not evaluated. User-started work still runs.
  - Calls already under way finish, so spending can pass a cap slightly.
  - A banner names the Provider or budget, the reason, how many postings wait, and what resumes work: the next month, a higher limit, or credit. For an account refusal the app tries one call again every 15 minutes, and at once when the user saves a key or presses `Try again`.
  - Each waiting posting offers `Evaluate now`.
  - A newly discovered company whose board check cannot run waits for its next pull, and nothing of its board is stored.
- **Order**: user-started work goes ahead of all automatic work, and several tasks run at once (`WORKER_CONCURRENCY`, 4 by default). Automatic Extraction and Evaluation take the newest published posting first. A posting that closed while waiting is skipped. Waiting in the queue never counts as a stuck run.
- **Costs page**: this month's use and cap per LLM Provider and Search Provider, First Run spending against its budget, daily Evaluation cost, each step's cost split into automatic and user-started, and Discovery results: requests, companies added, and companies with at least one screened-in posting, per ATS, per Search Provider, and per kind of Search Run. Companies rejected by Discovery do not count, and the Search Run that found a company first gets the credit. Limits, frequencies and prices are edited in Settings.
- **Re-run all**: `"Re-run all I have not acted on"` asks for confirmation, with the number of postings and an estimated cost from the average cost of recent Evaluations on the chosen model.

### Watchlist, Aggregator / IT Services Firm / Test-Board filtering, and broken boards

- **Watchlist entry** stores: `owner_id`, `ats`, `ats_board` (unique per owner), `company_name`, `user_renamed: bool`, `origin` (`manual` | `discovery`), `discovered_by_search_id` (nullable FK to soft-deletable Search), `discovered_at`, `verified: bool`, `status` (`active` | `rejected_by_discovery` | `broken`), `rejection_reason` / scores, `consecutive_failures: int`, `consecutive_empty_snapshots: int`, `last_pull_at`, `last_pull_status`, `last_pull_error`, `boilerplate_paragraphs` (tracked per Watchlist entry for hysteresis), and `deleted_at` (soft delete).
- **Discovery rejection gate (runs on newly discovered entries on first pull, before ingesting the snapshot; skipped for manually pasted entries)**: reject and keep as `rejected_by_discovery` if **any** of the following holds:
  1. **Test/sandbox board check (deterministic)**: `ats_board` slug contains `demo`, `sandbox`, or `test`, or descriptions contain `"testing environment"`.
  2. **Agency-wording rule (boards with descriptions only)**: client-specific agency phrases (validated in prototype `#102`—phrases speaking of one specific client such as `"our client is/has/seeks/needs"`, `"about our/the client"`, `"client of ours"`, `"on behalf of a/an/one of our partner/client/customer"`, `"confidential client"`, `"corp-to-corp"`/`"c2c"`, `"contract-to-hire"`, `"this position/role/job/opening is posted/listed/advertised by/on behalf"`, `"our hiring partner is looking/seeking/hiring"`, `"we are a leading staffing/recruiting agency"`, excluding employer boilerplate like `"if contacted by a recruiting agency"`) appear in **≥ 15%** of descriptions **and** at least **3** postings.
  3. **Gemini Decisions API board check**. Use the shared screening model and both Discovery thresholds from Settings for one request with two `noul` questions over a JSON board summary. Reject if either score reaches its threshold (Aggregator ≥ 0.4 or IT Services Firm ≥ 0.7 by default on `gemini-decision-2`). On thin-list Pass 1 boards (Workday), omit `description_openings` and skip rule 2 (zero extra page fetches).

  Board summary & question wordings (from prototype `#102`):
  ```python
  # JSON input serialized to text:
  {
      "board_name": str,
      "posting_count": int,
      "distinct_title_share": float,
      "most_copied_title_count": int,
      "department_count": int,
      "top_titles": list[str],           # top 12 as "<title> (x<count>)"
      "sample_locations": list[str],     # up to 10 distinct locations
      "description_openings": list[str], # first 400 chars of 5 sampled descriptions (omitted on thin-list Pass 1)
  }

  # Question 1 (noul, gemini-decision-2 default threshold 0.4):
  # instructions: "The input summarizes one careers board read from an applicant tracking system.
  #   Is this board run by an intermediary that lists jobs at other companies, such as a job aggregator,
  #   a job reposting site, a staffing agency or a recruiting agency, rather than by a company hiring
  #   its own employees?"
  # true_description: "The jobs belong to other companies: descriptions speak of a client or of posting
  #   on behalf of another company, the same job is copied across many cities, or titles span unrelated employers."
  # false_description: "The company hires for itself: descriptions describe its own product, team and mission,
  #   even if it is a consultancy or contractor whose employees work on client projects."

  # Question 2 (noul, gemini-decision-2 default threshold 0.7):
  # instructions: "The input summarizes one careers board read from an applicant tracking system.
  #   Is this board run by an IT services, IT consulting, software development outsourcing or staff
  #   augmentation firm, whose employees build software or run technology for client organizations?"
  # true_description: "The firm sells engineering or consulting work: descriptions mention clients, client
  #   projects, engagements, delivery, nearshore or offshore teams, or placing engineers with customers."
  # false_description: "The company builds and sells its own product or runs its own service, and its
  #   engineers work on that product."
  ```
- **One decision per board**. Keep the outcome on the Watchlist entry. For both accepted and rejected boards that reached rule 3, retain the model, both scores and the thresholds used for that decision. For a deterministic rejection, record the rule that fired. A check that could not run remains undecided until a later pull. Changes to Settings or Screening Rules never reopen a completed decision. (As built in #134: the check is an automatic LLM run in the background worker (ADR 0001), and Endpoint 2 waits for it up to two minutes. Its answer says `board`: `ingested`, `rejected` or `undecided`. An undecided entry stays active with `last_pull_status = unchecked` and the reason, also when the board lists no postings, and nothing of it is stored; pasting its URL then watches it with no check.)
- **Manual override**: `"Add anyway"` on a `rejected_by_discovery` entry marks it active (never re-checked by Discovery) so the next pull ingests its board.
- **Broken boards**: 7 consecutive `"failed"` pulls mark any Watchlist entry `broken`, stop polling it, and close all its open postings with that date. Rediscovery or re-pasting resets it to active/unverified for another try. `"rate_limited"` outcomes never increment `consecutive_failures` and never close postings.
- **No seed block list** ships; user-removed entries stay soft-deleted and Discovery never re-adds them.

### ATS adapters (Wave 1 & Wave 2) and Envelope mapping

- **Shared ETL HTML-to-plain-text converter**: unescapes HTML entities and outputs clean plain text preserving headings, `\n\n` paragraph breaks, and `- ` bullet lists. Stored `description` is always complete (never stripped of boilerplate).
- **Structured compensation**: when Lever (`salaryRange` / `salaryDescription`), Ashby (`compensationTierSummary` / `compensationTiers` via `?includeCompensation=true`), or Workday JSON-LD (`baseSalary`) provide structured pay, format a short plain-text `Compensation` section appended to `description`. `extracted_fields.salary_ranges` stays filled uniformly by LLM Extraction (ADR 0003). Greenhouse `pay_input_ranges` is not fetched (pay text is already in `content`).
- **Wave 1 (single-pass, `includes_descriptions=true`)**:
  - **Greenhouse** (`GET https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true`): `ats_posting_id = str(id)` (multiple posts sharing `internal_job_id` remain separate Job Postings; prospect posts with `internal_job_id: null` are still stored), `title = title.strip()`, `location_text = location.name.strip() or None`, `workplace_type = None`, `description` from entity-unescaped `content`, `url = absolute_url`, `ats_published_at = first_published`, `board_name` from `company_name` (calling `GET /v1/boards/{token}` only if empty and unverified).
  - **Ashby** (`GET https://api.ashbyhq.com/posting-api/job-board/{name}?includeCompensation=true`): skip `isListed == false`; `ats_posting_id = id` (fallback last path segment of `jobUrl`), `location_text` = `location` + deduplicated `secondaryLocations[].location` (order preserved) joined with `"; "`, `workplace_type` mapped strictly from `workplaceType` (`OnSite` → `onsite`, `Remote` → `remote`, `Hybrid` → `hybrid`, else `None`; ignore `isRemote`), `description` from `descriptionHtml` + structured compensation, `url = jobUrl`, `ats_published_at = publishedAt`.
  - **Lever** (`GET https://api.lever.co/v0/postings/{site}?mode=json`): `ats_posting_id = id`, `title = text.strip()`, `location_text` = `categories.allLocations` joined with `"; "` when non-empty else `categories.location` else `country`, `workplace_type` mapped strictly from `workplaceType` (`onsite`/`on-site` → `onsite`, `remote` → `remote`, `hybrid` → `hybrid`, `unspecified` → `None`), `description` from `opening` + `descriptionBody` + `lists[]` (`text` heading + `content` items) + `additional` + structured compensation, `url = hostedUrl`, `ats_published_at = createdAt` (epoch ms). **Vanished-site check**: on `200 []`, send `HEAD` (falling back to `GET`) to `https://jobs.lever.co/{site}` — HTTP 404 reports a failed pull (Endpoint 3); HTTP 200 submits the empty complete snapshot.
- **Wave 2 (non-blocking thin-list two-pass — Workday `*.myworkdayjobs.com`)**:
  - **Identity**: `ats_board = "{host}/{site}"` (lowercased `{tenant}.{cluster}.myworkdayjobs.com`, optional locale `/en-US/` stripped, `{site}` case preserved); `ats_posting_id = externalPath`; `url = "https://{host}/en-US/{site}{externalPath}"`.
  - **Pass 1**: paged `POST https://{host}/wday/cxs/{tenant}/{site}/jobs` (20/page), trusting page 1 `total` only, skipping empty rows lacking `title` or `externalPath`, submitting `includes_descriptions=false`, `description=None`, `workplace_type=None`, `ats_published_at=None` (ignoring relative `postedOn`), `raw_ats_payload={"list": <row>, "detail": <existing or null>}`. When page 1 reports `total >= 2000` or paging hits a 2,000-row cap, fall back to **facet-partitioned paging** (preferring `locationCountry` / `locations` / `jobFamilyGroup` / `workerSubType` whose per-value counts are each `< 2000` with fewest values; union + dedup by `externalPath`; mark `complete=true` only if every partition succeeds and no facet value hits 2,000, else `complete=false`).
  - **Pass 2**: fetches public job page (`/en-US/{site}{externalPath}`) and parses schema.org `JobPosting` JSON-LD—never calling Workday's `cxs` description endpoint. Maps `title` (if present), `location_text` from `jobLocation` (single `Place` or list, formatting non-empty `addressLocality`, `addressRegion`, `addressCountry`, deduplicated in order, joined with `"; "`, falling back to Pass 1 concrete `locationsText`), `workplace_type = "remote"` when `jobLocationType == "TELECOMMUTE"` else `None`, `description` via shared HTML-to-plain-text converter + `baseSalary` `Compensation` block, `ats_published_at = datePosted`, `board_name = hiringOrganization.name`, updating `raw_ats_payload["detail"]`.
  - **Pacing & 429 circuit breaker**: global sequential pacing across Pass 1 and Pass 2 (`pool="workday"` size 1), 2–3 s with jitter, honest `User-Agent`, `retries=0` on 429. First HTTP 429 on a cluster (`wdN`) halts all remaining requests to that cluster for the run; 429s on **≥ 2 distinct clusters** halt the entire Workday run. 429s and cluster-skips report as `rate_limited`.

### Job Posting model extensions, boilerplate hashing, and lifecycle

- **Job Posting schema extensions**:
  - `description` and `content_hash` become nullable (for Pass 1 thin-list postings until Pass 2 returns).
  - Add `ats_published_at` (optional timestamp, excluded from `content_hash`), `detail_fetch_status` (`complete` | `not_needed` | `pending` | `failed`), `detail_fetch_attempts`, `detail_fetch_error`, `matched_target_title` (nullable string from `choice`), `evaluate_anyway` (bool, default `false`), and `screening_rules_version_id` (FK to the Screening Rules version that produced `screening_scores`).
  - Manual Entries have `detail_fetch_status = "complete"`, `screened_in = None`, and continue hashing whole `[title, location_text, description]`.
- **Uniform webapp boilerplate exclusion (hash-only)**:
  - Split `description` on `\n\n` and normalize each paragraph (collapse whitespace, lowercase).
  - On boards with **≥ 5 open postings that have a `description`**, track paragraphs of length **≥ 80 chars** per Watchlist entry: a paragraph **enters** the board's boilerplate set at **≥ 50%** prevalence and **leaves** only when prevalence drops below **30%** (hysteresis). Boards with `< 5` described open postings hash the full description.
  - `content_hash` hashes whitespace-normalized `[title, location_text, hashable_description]` (excluding boilerplate paragraphs only from `hashable_description`, never from stored `description`).
- **Update, reopen, empty-snapshot, repost, and duplicate rules**:
  - **Boilerplate-only edit** (`content_hash` unchanged, `description` changed): overwrite `description`, bump `last_seen_at`, refresh `raw_ats_payload`/metadata, and re-run `PostingText.find()` in code (zero LLM calls) on the current Evaluation's verbatim `evidence` quotes to update `(start, end)` offsets. If any quote came from changed boilerplate and can no longer match, keep the Evaluation, omit only that highlight, and flag a UI warning (*"Posting boilerplate changed since this Evaluation; some quoted evidence could not be highlighted"*).
  - **Substantive edit** (`content_hash` changed): overwrite Envelope fields (`workplace_type` updated from ATS value or cleared to `None` so Extraction can backfill) and re-screen. If screened in (or `evaluate_anyway`): **unacted** postings re-run Extraction + Evaluation; **Acted on** postings keep their existing Evaluation (automatically outdated since `evaluation.content_hash != posting.content_hash`) and never leave their list even if re-screening fails.
  - **Thin-list Pass 1 change detection**: compare only stable list fields (`title` and concrete non-`"N Locations"` `locationsText`, ignoring `postedOn`). Unchanged rows only bump `last_seen_at` and never re-fetch; changed rows set `detail_fetch_status = "pending"` while preserving existing `description` and Evaluation until Pass 2 delivers the fresh text.
  - **Pass 2 fetch outcomes**: HTTP 404/410 → set `closed_at = now` and `detail_fetch_status = "not_needed"`; HTTP 429 → keep `pending` without incrementing `detail_fetch_attempts`; transient 5xx/timeout/network → retry up to 3 attempts then mark `failed` with error; missing/unparseable JSON-LD on HTTP 200 → mark `failed` immediately on attempt 1.
  - **Reopened posting**: clear `closed_at`; if `content_hash` changed, run the edit flow; if unchanged, keep Extraction and Evaluation and re-screen only if `screening_rules_version_id` is older than the current Screening Rules version.
  - **Empty-snapshot guard**: boards with **≥ 5 open postings** require **2 consecutive empty complete snapshots** before closing postings; boards with `< 5` close immediately on an empty complete snapshot. Failed or `complete=false` pulls never close postings.
  - **Same-board reposts**: a brand-new Pipeline posting matching an earlier posting's `(ats, ats_board, content_hash)` automatically sets `repost_of_id` to the most recent match (kept as its own posting with a subtle `"Repost of …"` link, never auto-merged).
  - **Manual Entry ↔ Pipeline duplicates**: Pipeline ingestion flags a posting resembling an existing Manual Entry from the same company via `duplicate_of_id` (same company normalized case/whitespace-insensitively and high title similarity); never auto-merged. On user confirmation, the Pipeline posting survives and takes over any live/historical Application and Notes.

### Screening, Screening Rules, and Pipeline Extraction / Evaluation

- **Gemini Decisions API adapter**:
  - Upgrade `google-genai` from `>=3.0.0` to `>=3.2.0`. Calls `POST https://generativelanguage.googleapis.com/v1beta/decisions` (`client.aio.decisions.create` with `api_version="v1beta"`) using the owner's stored Google Provider key behind a thin internal `Decisions` / `Screener` interface (replaced by a fake in tests).
  - **Shared screening model**. Posting Screening and the Discovery board check use the same model from Settings (default `gemini-decision-2`). Switching models resets all five thresholds to the new model's shipped defaults and queues fresh Screening for every open Pipeline posting. Scores and late results from the old model cannot satisfy the new Screening. Discovery uses the new model on future checks only.
  - Stored scores span the full `[0.0, 1.0]` range (parsers must not assume `[0.01, 0.99]`).
  - **Free-tier pacing & missing key**: without a Google Provider key, Pipeline postings are stored unscreened and a UI banner explains Screening needs a Google key (no keyword fallback). The worker paces Decisions calls and backs off on HTTP 429; Settings displays the unscreened backlog (no tier Setting).
- **Fixed Screening question wordings** (owned by the app, validated in prototypes `#98` and `#108`):
  - **Request 1 — Title, Location, and Target Title attribution**: input is serialized JSON `{title, location}` using the ATS `location_text` string alone (never ATS workplace fields).
    - **Title (`noul`, default threshold `0.5`)** — general v3 wording:
      ```text
      instructions: "Is the job title in `title` the same role as one of these target titles: <Target Titles joined by '; '>?"
      true_description: "The job is the same kind of work as one of the target titles. If a target title names a level (such as Junior, Senior, Staff, Principal or Lead), the job must be at that level; if it names no level, any level matches. Words that only add a team, product area, technology or specialty do not change the role."
      false_description: "The job is a different kind of work, even if its title shares words with a target title, or it is at a different level than the target title names."
      ```
    - **Location (`noul`, default threshold `0.4`)** — omitted on thin-list Pass 1 when `location_text` is blank or matches `^\d+\s+Locations?$`, then run after Pass 2:
      ```text
      instructions: "Is the job in `location` somewhere the candidate accepts: <Acceptable Locations joined by '; '>? If several places are listed, answer yes when any one of them is acceptable."
      true_description: "At least one listed place is acceptable to the candidate, or the job is remote and open to the candidate's accepted regions."
      false_description: "Every listed place is outside what the candidate accepts, or the job is remote only outside the candidate's accepted regions."
      ```
    - **Target Title attribution (`choice`, never gates)**: options are each Target Title plus `other` (*"None of the target titles: different work or a different level."*). Stored as `matched_target_title` to select which Focuses apply; if title passes and `choice` returns `other`, the posting screens in with no Focus check (recall first).
  - **Request 2 — Focuses (`noul`, default threshold `0.2`)**: runs only when title and location pass, `description` is present, and `matched_target_title` has one or more Focuses. One request over `description` with one `noul` question per Focus (`"Does the job in `description` fit this focus: <centres_on>, rather than <is_not>?"`, or without the `rather than` clause if `is_not` is blank). Passes when any Focus score ≥ Focus threshold.
- **Pass 1 → Pass 2 screening progression (thin-list ATSs)**:
  - New Pass 1 postings start with `detail_fetch_status = "not_needed"`.
  - If Pass 1 screening passes (title + concrete location, or title-only when location is blank / `"N Locations"`), move to `detail_fetch_status = "pending"` (entering Endpoint 8). Failing leaves `detail_fetch_status = "not_needed"` and `screened_in = False`.
  - When Pass 2 delivers the description, update `location_text`, `description`, `content_hash`:
    - If `evaluate_anyway` is set: enqueue Pipeline Extraction + Evaluation immediately.
    - Otherwise: run Location screening if deferred or changed, then Focus screening if applicable; if screened in, enqueue Pipeline Extraction + Evaluation.
- **Thresholds & live preview**. Settings groups the five global thresholds by what they affect. Defaults below are for `gemini-decision-2`.
  - **Posting Screening** (`title: 0.5`, `location: 0.4`, `focus: 0.2`). Preview changes live from stored scores for open Pipeline postings, with no Decisions calls or queued work. Count postings that would move out, postings that would move in immediately and those that need a new Focus check. Show zero when none would move in immediately. For example, “37 more postings pass title and location. 12 will screen in immediately. 25 need a Focus check.”
  - **Reuse scores**. Apply the proposed thresholds to scores for the current posting, Screening Rules and model. After title and location pass, `other` and Target Titles without Focuses need no further check. When Focuses apply, use the best stored Focus score. If Screening skipped Request 2 because title or location failed, the posting needs that check before it can pass. Store the resulting scores for future changes. Count thin-list postings needing Pass 2 separately and follow the two-pass flow above.
  - **Confirm before saving**. When the change requires new Focus checks, show the preview and ask the user to confirm, e.g. **Save and screen 25 postings** or **Cancel**. Where pricing and usage data support an estimate, show the cost of those Focus checks separately from Evaluation. If the save would add checks beyond those previewed, refresh the preview and ask again. Cancelling leaves Settings, postings and queues unchanged. If the change needs no new checks, save directly.
  - **Apply**. Recompute `screened_in` locally wherever scores suffice. For newly eligible postings missing Focus scores, queue only Request 2 after confirmation. Keep it as automatic work with the usual usage recording, limits and retries. Recheck eligibility before calling and before applying the result so retries and later edits cannot admit a posting on stale scores or duplicate work. Only newly screened-in postings proceed to automatic Pipeline Extraction and Evaluation. A waiting or failed check never counts as a pass. Preserve **Evaluate anyway**.
  - **Discovery filtering** (`aggregator: 0.4`, `it_services: 0.7`). Explain that these thresholds apply only to future board checks. Editing them alone needs no posting preview or confirmation, triggers no API calls and leaves Watchlist entries, previous decisions and postings untouched.
- **Screened out list & `Evaluate anyway`**:
  - New **Screened out** tab/list beside Inbox on Job Postings showing open Pipeline postings with `screened_in == False` (untriaged, excluding `pending`/`failed` Pass 2 postings from the Inbox). Filterable by failing question (`title`, `location`, `focus`), ordered by smallest deficit below threshold first (near misses first), displaying scores and *"Description not fetched"* when `description is None`.
  - **Evaluate anyway** sets `evaluate_anyway = True` (surviving future re-screens), enqueues Pipeline Extraction + Evaluation immediately if `description` is present, or sets `detail_fetch_status = "pending"` if description-less.
- **New LLM steps & Evaluation default**:
  - Add `location_search_words` as a configurable LLM step in Settings (generates at most 2 plain search words per Acceptable Location on save).
  - Add Pipeline extraction (same `ExtractedFields` schema as manual entry without Envelope/line-marker fields, using the existing `extraction` step default; backfills `JobPosting.workplace_type` only when `None`).
  - Recommend and seed **Claude Sonnet 5.5** (`claude-sonnet-5-5`) with explicit `effort = "medium"` as the default Evaluation choice when Anthropic is configured (Settings must store and pass effort explicitly so Anthropic never defaults to `high`).

### Leads data model and UI

- **Lead** stores: `owner_id`, `ats`, `company_slug`, `company_name` (tidied from slug), `posting_id`, `url`, `title` (nullable; backfilled when Serper later finds a Brave-only Lead), `search_id` (first Search that found it), `status` (`open` | `saved` | `dismissed` | `expired` | `superseded`), `job_posting_id` (nullable FK set when `saved`), `first_seen_at`, `status_changed_at`. Unique on `(owner_id, ats, company_slug, posting_id)`.
- **IgnoredLeadCompany** stores `(owner_id, ats, company_slug, company_name, created_at)` (deletable to un-ignore).
- **Leads screen** (top-level under **Scouting** alongside Job Postings and Applications):
  - Top summary: currently unsupported ATSs ordered by all-time distinct companies found (across all Leads for that ATS excluding ignored companies) with current open Leads count; clicking filters the list; newly supported ATSs disappear automatically once Endpoint 7 reports them.
  - Tabs: **Open** (default), **Saved** (links to Job Posting), **Dismissed**, **Expired** (**Superseded** hidden), plus **Ignored companies** management.
  - Infinite scroll (50 per batch, newest first; no page controls or "Load more" button). Filters: text search on company/title, ATS, first-seen date range (from/to).
  - Expiry: unacted Open Leads expire 14 days after `first_seen_at` (evaluated on read/scheduled cleanup; kept for dedup and ATS counts). Expired and Dismissed Leads still allow **Open** and **Add as posting**; Dismissed allows **Restore** if within 14 days of `first_seen_at`.
  - Clipping integration: **Add as posting** opens the existing Clipping overlay prefilled with the Lead's URL and `lead_id`; confirming links and marks the Lead **Saved** (abandoning leaves it **Open**). Confirming a Clipping created from global `+ Add posting` whose URL parses to an open Lead's `(ats, company_slug, posting_id)` also marks that Lead **Saved** and links it.

### Navigation & README updates

- Add **Leads** to **Scouting** (alongside Job Postings and Applications); add **Screening Rules**, **Searches**, and **Watchlist** cleanly into the navigation (e.g., Screening Rules under **About you**, Watchlist and Searches under **Scouting** or a **Discovery** group).
- Update **README**: add a **Screening** section (Google AI Studio key link, free vs paid tier limits and data-use/human-review notice, exact data sent—postings and Screening Rules only, never Career Profile/Preferences/Deal Breakers/Writing Guide), mirrored as a concise note on the Google Provider setup form in Settings; document the known-ATS registry extension guide and the US/global host scope (EU Greenhouse / EU Lever limitation).

## Testing Decisions

- A good test exercises the system through its public boundaries and asserts observable responses and state—never reaching into internal tables, queue internals, or private helpers.
- **Seam 1 — Webapp HTTP API against real Postgres (existing primary seam, extended)**:
  - Uses the existing Postgres container + Procrastinate in-test worker harness with `FakeLlm`, `FakeModelLister`, and a new `FakeDecisions` fake behind the thin Gemini Decisions interface.
  - Covers both the **user-facing HTTP API** and all **9 ETL-facing contract endpoints** (including service-credential auth and gzipped snapshot payloads up to 150 MB):
    - adapter report deriving supported ATSs, "Pipelines have not reported yet" paste error, EU Greenhouse/Lever paste error, and Open → Superseded Lead transitions;
    - Screening Rules CRUD + versioning, LLM search-word generation on location save, automatic Search generation and soft-deletion, and Search yield metrics (first-adding-Search attribution);
    - URL classification (Watchlist vs Lead vs ignored vs dropped), manual Watchlist paste (skipping Aggregator check), soft-delete sticking against rediscovery, and Manual Entry URL offering Watchlist addition;
    - Aggregator / IT Services Firm / agency-wording / test-board rejection gate (Wave 1 full summary and Wave 2 list-only summary), retained decision details for accepted and rejected boards, changed thresholds and model applying only to future checks, `"Add anyway"` override, and 7-day broken-board rule with 429 isolation;
    - Wave 1 boilerplate hysteresis hashing (≥ 5 postings, ≥ 80 chars, 50%-enter / 30%-exit), boilerplate-only description update + Evidence Match offset re-location (and unmatchable-quote warning), substantive edit on unacted vs Acted-on postings, reopen rules, 2-consecutive-empty-snapshots guard, same-board repost auto-linking, and Manual Entry ↔ Pipeline duplicate flagging & confirmation;
    - Wave 2 two-pass lifecycle: Pass 1 `includes_descriptions=false` (never wiping existing descriptions), deferred location screening on blank / `"N Locations"`, Endpoint 8 queue membership, Endpoint 9 detail delivery, 404/410 closing, 429 keeping `pending` without incrementing attempts, 3-retry transient failures, immediate JSON-LD parse failure, Pass 1 stable-field change detection, and manual retry of failed fetches;
    - Screening on `gemini-decision-2`: title v3 + location + `choice` attribution (`other` fallback) + Focuses, full `[0, 1]` scores, free preview counts, cancellation without changes, local saves when scores suffice, confirmed Focus checks without repeating Request 1, passing and failing results, retries and stale results, switching models resetting all five defaults and re-screening open Pipeline postings, Screened out filtering/near-miss sorting, `Evaluate anyway` persistence (including description-less postings), missing Google key banner + unscreened waiting, and explicit effort propagation;
    - Leads: `(ats, company, posting_id)` dedup, dropping bare board URLs, Serper title backfill on Brave-only Leads, infinite-scroll pagination & filters, unsupported-ATS distinct-company summary, Dismiss / Restore / Dismiss company / Ignored companies, 14-day expiry, and Clipping conversion (both from Lead action and global `+ Add posting`).
    - Search Runs: what is due for each mix of frequencies, a new title or location, a failed run, Fresh Run against Full Sweep, freshness validation, Monthly Caps (never handed out past the cap, resumed next month), a retried submission counted once, and the estimate;
    - Usage and limits: calls recorded with their tokens and who started them, failed calls included; First Run attribution; waiting and resuming on a cap, the First Run Budget and an account refusal; user-started work running past a cap and ahead of the queue; newest published first; the Costs page's totals.
    - With two models on one Provider, verify that only automatic work on the unpriced model waits. A user-started call on it records an unknown cost. Adding its first price fills in that cost and resumes waiting work. Editing the price leaves saved costs unchanged.
  - Keeps the existing architecture tests (`lint-imports` downward-only package contract and model table registry verification).
- **Seam 2 — ETL task entrypoints against mocked external HTTP + real in-process webapp API (new seam for `etl`)**:
  - Injects a fake HTTP transport serving canned Serper, Brave, Greenhouse, Ashby, Lever, and Workday (`cxs` + public HTML JSON-LD) responses into the ETL task entrypoints pointed at the real FastAPI app and Postgres.
  - Verifies the full 9-endpoint contract over HTTP, gzip compression, HTML-to-plain-text conversion and structured compensation append, Lever `200 []` vanished-site check (200 vs 404), Workday facet-partitioned paging (`total >= 2000`, `complete=true` vs `false`), Workday 429 per-cluster and ≥ 2-cluster circuit breakers, and the full Pass 1 → Screening → Pass 2 round-trip without live internet or a running Airflow scheduler.
  - Paired with a lightweight **Airflow `DagBag` load check** verifying DAG 1 and DAG 2 import with zero errors and carry the expected dependencies, `pool="workday"`, and `retries=0`.
- **Seam 3 — Browser smoke tests (existing Playwright seam, minimal additions)**:
  - A small set of end-to-end Playwright smoke flows against Vite + FastAPI + Postgres + fake LLM/Decisions: saving Screening Rules and viewing generated Searches, previewing a threshold change and cancelling then confirming missing Focus checks, converting an Open Lead via the prefilled Clipping overlay, and inspecting Screened out + clicking `Evaluate anyway`.
- **Not covered by automated tests**: real Serper/Brave APIs, live ATS endpoints, and live Gemini Decisions API calls (already validated by prototype checks `#90`, `#98`, `#100`, `#102`, `#108`).
- **Prior art**: follows the phase 1 API-plus-fake-LLM pattern and Playwright smoke pattern already established in the webapp backend test suite.

## Out of Scope

- **LinkedIn alerts in the app**: ruled out of phase 2 after [LinkedIn alert hit-rate check](https://github.com/ovirs/job_scout/issues/101) showed alerts add few companies beyond role search; revisit as a separate effort only if production board-pull Evaluation costs prove too high.
- **Login and multi-user hosting**: the server runs on the user's home network behind a local/reverse-proxy boundary (no login, keys remain unencrypted per ADR 0006).
- **Additional ATS adapters beyond Wave 1 & Wave 2**: iCIMS, Workable, Rippling, SmartRecruiters, Jobvite, BambooHR, Recruitee, and long-tail ATSs wait until production Lead counts justify them.
- **EU host variants** for Greenhouse (`job-boards.eu.greenhouse.io`) and Lever (`jobs.eu.lever.co`): recognized only to show a clear not-supported-yet message on manual paste; documented in the README for open-source contributors.
- **Rich HTML or Markdown rendering** of Job Posting descriptions (sanitization and DOM text-node Evidence Match highlighting): phase 2 ships clean plain text while keeping `raw_ats_payload` so rich rendering can be added later.
- **Automated conversion of a Lead into a Job Posting** bypassing the Manual Entry Clipping workflow.
- **Updating model prices automatically**: planned after phase 2 as a low-priority feature; until then the shipped table and the user's edits hold them.
- **Encrypting stored keys**: still deferred (ADR 0006).
- **Tuning UI plotting Screening Scores against Triages**, and the Evaluation agreement report / 30- and 100-Triage test-set runner (still deferred until enough Triages accumulate).
- **Updating the Career Profile from Applications** and **restoring soft-deleted records** (carried over from the phase 1 architecture map).
- **Keyword search over stored postings** and filtering Job Posting lists by extracted fields.

## Further Notes

- **Non-blocking delivery waves**: Wave 1 (Greenhouse, Ashby, Lever + Discovery + Screening + Leads) ships and runs end-to-end independently of Wave 2 (Workday + generic two-pass Endpoints 8–9 + DAG 2). Until Wave 2 lands, Workday is searched only if the user turns it on, and its finds are then Leads; they transition automatically (`Open` → `Superseded`, then Watchlist on the next Discovery run) the moment the ETL reports the `workday` adapter.
- **Delivery stages for costs and limits** (decided 2026-12-21), so that the app can be tested end to end early:
  1. **First test, Greenhouse only**: board ingestion, Screening, Extraction and Evaluation, the rejection gate and the Greenhouse Pipeline, with real links, Search Provider keys in Settings, only supported ATSs searched, usage recorded, user-started work first, and automatic work waiting when an account is out of credit. Usage recording comes first, because past usage cannot be recovered. Until stage 4, spending is limited on the Providers' own sites and by the existing company limit.
  2. **More ATSs**: Ashby and Lever, each searched as soon as its adapter ships.
  3. **Discovery controls**: frequencies, Fresh Runs and Full Sweeps, pages, request caps and the estimate; the company limit goes.
  4. **Costs**: prices, the Costs page, dollar caps, the First Run Budget and the re-run confirmation.
- **Calls made while synthesising this spec** (consistent with prior architecture decisions, worth a quick glance before splitting into tickets):
  - Navigation placement for the new pages: **Leads** under **Scouting** (settled in `#94`); **Watchlist** and **Searches** under **Scouting** (or a **Discovery** group) and **Screening Rules** under **About you**.
  - **Manual Entry ↔ Pipeline duplicate detection** (`duplicate_of_id`) is carried forward from the phase 1 architecture ingestion decision and explicitly preserved alongside same-board `repost_of_id`.
  - **14-day Lead expiry** can be enforced seamlessly on read (filtering/transitioning expired rows) plus a lightweight daily sweep so Leads never appear Open past 14 days even between DAG runs.
- **ADR check**: ADR 0002 now records the exception for confirmed Focus checks when earlier Screening skipped them. ADRs 0001 and 0006 were updated on 2026-12-21 for the schedule and the Search Provider keys. ADRs 0001 and 0002 were already updated during wayfinding to record Discovery in the ETL, the adapter report, Screening Rules versioning/re-screening, and the generic two-pass contract.
