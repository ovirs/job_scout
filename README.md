# Job Scout

Job Scout collects the Job Postings you find, evaluates each against your Career Profile and Deal Breakers, and helps you apply. See [GLOSSARY.md](GLOSSARY.md) for its language and [docs/adr/](docs/adr/) for its decisions.

The webapp lives in [webapp/](webapp/): a FastAPI backend with a Procrastinate background worker in [webapp/backend/](webapp/backend/), and a React single-page app in [webapp/frontend/](webapp/frontend/). The ETL lives in [etl/](etl/): the Airflow DAGs that pull Job Postings and feed them to the webapp through its HTTP API, and nothing else ([ADR-0001](docs/adr/0001-etl-and-webapp-as-separate-subsystems-joined-by-the-api.md)).

## Run the app

You need Docker with Compose.

```sh
docker compose up --build
```

Then open <http://localhost:5173>. Compose starts Postgres, applies the migrations, and runs the API (<http://localhost:8000/docs>), the background worker and the frontend. It also starts the ETL: Airflow, with its own Postgres, on <http://localhost:8080> (see [The ETL](#the-etl)).

Job Scout is a local, single-user app. It has no login, and it stores Provider and Search Provider keys unencrypted, so anyone who can reach it can use them. Compose publishes the API and the frontend on `127.0.0.1` only; do not expose them directly to a network or deploy the app as it is. To reach it from other devices, put it behind a reverse proxy that restricts who can reach it. The frontend container serves a production build of the app and passes `/api` on to the API, so a reverse proxy only needs to point at port 5173. It refuses `/api/etl/*` with a 404, since the [ETL-facing API](#the-etl-facing-api) hands out the Search Providers' keys: point a reverse proxy at the frontend, never at the API.

All configuration comes from environment variables, each with a default in [compose.yaml](compose.yaml): `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, `API_PORT`, `FRONTEND_PORT` and `ETL_SERVICE_TOKEN`, and the ETL's, listed under [The ETL](#the-etl). Set them in your shell or in a `.env` file next to `compose.yaml`. The backend itself reads `DATABASE_URL` and `ETL_SERVICE_TOKEN`.

`APP_COMMIT` is the full hash of the commit the images are built from. The foot of the sidebar shows it, linked to the commit on GitHub, with how long ago the frontend was built, so you can tell whether a merge has reached the server. A narrow screen, which has no sidebar, does not show it. It is read when the images are built, not when they start. The server's deploy script sets it; to set it yourself:

```sh
APP_COMMIT=$(git rev-parse HEAD) docker compose up --build
```

Without it the sidebar shows `dev`, and the time changes only when the frontend itself does, since Docker otherwise reuses the last build.

On first run the app opens on a setup screen: add an API key for a Provider (Anthropic, OpenAI or Google) and the app checks it against the Provider before saving it, then pick the model (and effort, where the model has one) that every LLM step starts with. When the Provider is Anthropic and it offers Claude Sonnet 5.5, evaluating a Job Posting starts at the recommended `claude-sonnet-5-5` with effort `medium`, set explicitly so Anthropic never falls back to its own `high` (about 65% cheaper than Opus 5.5 at medium, without missing Deal Breakers); the model you pick covers the other steps, and Settings marks the recommendation. An Evaluation model you already chose is kept when you add an Anthropic key. Keys live in the app's database, per owner and unencrypted ([ADR-0006](docs/adr/0006-provider-keys-are-stored-per-owner-unencrypted.md)); replace or remove them under Accounts in Settings, without a restart. A key, model or effort left in an old `.env` is ignored.

**Settings** follows a posting through the app: **Discover**, **Screen**, **Read**, **Evaluate** and **Write**, each with the settings of that stage, the model or Search Providers it runs on and what it cost this month. Two sections serve them all: **Accounts** (each company's key, Monthly Cap and use) and **Models and prices**. Each has an address of its own, such as `#/settings/accounts`. A stage is marked when something stops or holds back its work, such as a refused key, a reached Monthly Cap or a model with no price; its section says what is wrong and links to where to fix it.

The background worker makes every LLM call, with the model each run was queued with. A run you start (pasting a Clipping, retrying one, running an Evaluation again, generating or revising a Cover Letter) takes the model and effort picked beside its button, which starts at its step's default from Settings (reading a Clipping, evaluating a Job Posting, writing a Cover Letter, writing a location's search words), or, for a retry, at what the failed run used. A run that starts on its own (the Evaluation queued when you confirm a Clipping or start an Application, or the search words written for an Acceptable Location you save) takes its step's default; if that can no longer be used (its key removed, its model hidden or no longer listed) it fails at once, pointing to Settings, and Settings warns about it. Each Evaluation and Cover Letter draft shows the Provider, model and effort it was made with. Two environment variables set how the worker runs:

- `LLM_RETRY_WAIT_SECONDS`: how long a failed LLM call waits before the queue tries it again (default 30). After three failed attempts the reason is shown and the user retries by hand. An Evaluation whose answer fails a check (a quote not in the posting, a missing verdict, a score out of range, too many flags) counts as failed too. A request the Provider rejects as invalid (an effort the model does not take, an unknown model, a bad key) fails at once, without a retry.
- `WORKER_CONCURRENCY`: how many tasks the worker runs at once (default 4).

Work you start goes ahead of any automatic work waiting in the queue, and automatic work takes the newest published posting first, skipping one that closed while it waited. A run can wait in the queue for as long as it takes. If the worker dies while a run is under way, the run shows as stuck after an hour, and you can start it again.

When a Provider refuses calls because of your account (no credit, a spending limit, a bad key, or a rate limit that outlasts every retry), automatic work on it waits instead of failing, and no other automatic work calls it; work on other Providers goes on. A banner above every page (the Activity page says it in place) names the Provider, its reason and how many postings wait (`GET /api/waits`). The worker tries one waiting call every 15 minutes (it looks for tries due every minute), and at once when you save a key for that Provider or press **Try again** on the banner or the Activity page (`POST /api/waits/{id}/try-again`); as soon as a call goes through, whoever started it, all waiting work resumes, newest published first. Work you start yourself is always tried, and fails with the Provider's reason.

**Monthly Caps on Providers.** Each Provider also has a Monthly Cap in dollars, next to its key under Accounts in Settings: 25 unless you change it, or turn it off (`PUT /api/settings/providers/{provider}/monthly-cap`). What each call cost in the calendar month (UTC) counts toward it, automatic work and work you started alike, but not a First Run's calls, which draw on the First Run Budget instead. Once it is reached, automatic work on that Provider waits in the same way, with a banner saying when it resumes: on the 1st (UTC), or as soon as you raise the cap or turn it off. Calls under way finish, so a month may end slightly past its cap. Work you start yourself always runs, and First Runs go on. A call whose cost is unknown counts once its model has a price. Screening and Discovery's board check both run on Google, so Google's cap holds them too, each for all but First Runs.

**First Run Budget.** What the app spends by itself on the companies and postings of [First Runs](#discovery-results), the first flood that comes with each ATS, draws on one amount in dollars of its own, so that it does not use up the Monthly Caps: 75 for all First Runs together, on every Provider, unless you change it or turn it off, under Discover in Settings (`GET` and `PUT /api/settings/first-run-budget`). It is a one-off amount: no new month renews it, and a later ATS's First Run draws on what is left. Once it is spent, First Runs' work waits in the same way (Screening, reading, evaluating, and Discovery's check of a board, which its next pull tries again), with a banner saying so, until you raise the budget or turn it off, which resumes it at once. Other work goes on, held only by the Monthly Caps. Calls under way finish, so it may end slightly past the budget. Work you start yourself, on a posting a First Run brought in too, always runs, and counts toward the Provider's Monthly Cap, not the budget.

**Evaluate now.** A posting on its way to its Evaluation that waits, whether for its Screening, its extraction or the Evaluation itself, says so in its list and on its page, with **Evaluate now** beside it (`POST /api/job-postings/{id}/evaluate-now`). It extracts and evaluates the posting's current text at once, as work you started. The Screening is still made once work resumes, and moves the posting to Screened out if it fails; unlike **Evaluate anyway**, Evaluate now does not overrule it.

Every LLM call a Provider answers is recorded with the tokens it reports (input, cache read, cache write where the Provider counts them, and output), refused, malformed and retried calls included, and the requests of a Gemini answer continued over several; a call that got no response reports no usage, so it is left out. Each record keeps the Provider, model, effort, step, time, outcome, the Job Posting if any, whether the work was automatic, and whether it belongs to a First Run: automatic work on a posting that the first pull of a company found during its ATS's First Run brought in. The Costs page sums this calendar month's tokens (UTC) and their cost per Provider, model and step, under **Tokens** (`GET /api/settings/llm-usage`).

Each of those calls is also saved with its cost in dollars, at its model's price when it was made, or $0 for a Decisions call on Google's free tier. A price table ships with the app, checked against each Provider's price page on the date Settings shows; under **Models and prices** in Settings you can set your own price for any model listed, and drop it again for the shipped one (`GET /api/settings/model-prices`, `PUT` and `DELETE /api/settings/model-prices/{provider}/{model}`). A dated release, such as `gpt-5.1-2025-11-13`, has its model's price unless it has its own.

- **A model with no price:** a call you start on it goes ahead, and its cost is recorded as unknown, which is not $0. Automatic work on it waits, with a banner naming the model, while other models of the same Provider go on; and Settings refuses it as the default for reading and evaluating postings, which also run automatically. Once you add its price, waiting work resumes and its unknown costs are worked out from their recorded tokens.
- **A saved cost never changes:** a price you edit later counts for later calls only. Calls recorded before the app kept costs are priced from the shipped table within a minute of the worker starting.

**Switching a stage off.** Screening, extraction and Evaluation each have a switch under their stage in Settings (Screen, Read and Evaluate), on unless you turn it off, and it takes effect at once (`GET /api/settings/stage-switches`, `PUT /api/settings/stage-switches/{stage}` with `{"on": false}`). Off pauses the stage's automatic work, a First Run's included, and bypasses nothing: no call is made for it, postings stay due, with Screening off only those already screened in on their current text go on to be read and evaluated, and with extraction off none is evaluated by itself either. Runs under way finish; those still in line end as skipped, and their postings stay due. Once it is on again, everything due is queued at once, newest published first, though runs still in line from before may go ahead of newer postings. Work you start yourself always runs: pasting a Clipping, evaluating a posting, a Cover Letter. **Evaluate anyway** covers the text the posting had then: with Screening off, a later text that has not screened in waits too. Discovery and its board check have no switch.

**Activity**, above Costs, shows what the app does by itself, and refreshes every 10 seconds (`GET /api/activity`):

- whether it works: when the worker was last seen, how many of its slots are busy, and when it last looked for new work, which it does every minute;
- the stages a posting passes through, Discovery to Evaluation, each with what is to do, what holds it (a stage switched off in Settings too, its own or an earlier one), and what was done and failed in the last 24 hours. Pick one to see its work alone. Discovery and the board pulls run in Airflow, so they show what it last reported, and are overdue once it has not checked in for 25 hours;
- what is running and what is next, in the queue's order, with what waits for its next try;
- every run that ended, the last first, with its result or why it failed, how long its last try took and what it cost (`GET /api/activity/ended`), by step, result and who started it.

It changes nothing, except that you can try a Provider that refused your account again from there.

**Costs**, next to Settings, shows what a calendar month (UTC) cost, this one or any since the app was first used (`GET /api/costs?month=2026-12-01`, any day of the month; this month without one):

- the cost per LLM Provider, and in all, with how much of each Provider's counts toward its Monthly Cap, and that cap;
- the cost of each step, automatic work apart from what you started;
- the cost of Evaluations on each day (UTC) there were any;
- the cost of each ATS's First Run, that month and in all, since one may go on over several months, and what First Runs spent in all of the First Run Budget. It is part of the costs above;
- the requests of each Search Provider, as its [Monthly Cap](#searches) counts them, and that cap. The app keeps no past caps, so a past month is shown with the caps, and the First Run Budget, as they are set now.

A cost still unknown is counted apart, never as $0.

Below them, whatever the month, it shows what Discovery found for its requests, in the last 30 days or all time (`GET /api/costs/discovery`), per ATS, per Search Provider, and for Fresh Runs against Full Sweeps: the requests its Search Runs made (failed ones included; key checks belong to no run), the companies they added to the Watchlist, and how many of those have at least one posting that screened in. A company counts once, for the Search Run that found it first. One Discovery's rejection gate rejected does not count, unless you added it anyway. The last 30 days hold the runs made in them and the companies those runs added, whenever their postings screened in. Use it to turn off an ATS, a Search Provider or Full Sweeps that find you nothing.
- **What the shipped prices assume:** each Provider's standard paid rate. If you pay nothing on Google's free tier, set to 0 the prices of the Gemini models you use for the LLM steps. The Decisions models, which Screening and the board checks call, need no such price: on the free tier their calls count as $0 whatever it is (see **Tiers** under [Screening](#screening)). The higher rates some models charge for very long prompts, far longer than the app's, are left out, and so are names that move between models, such as `gemini-flash-latest`. From 12 January 2027 Google charges Gemini 4 models more for writing the cache, but its API does not report those tokens, so they are counted as ordinary input.

Prompts live in `webapp/backend/src/job_scout/prompts/`, one file per step, each starting with a `version:` header that every LLM-produced record stores. Bump the version whenever you change a prompt's text.

## Screening Rules

The Screening Rules page, under **About you**, is where you state once what you want, for Discovery to search for and for Screening to check every pulled Job Posting against:

- **Target Titles**: plain job titles as boards write them, such as `Staff Software Engineer`, each with how often Discovery searches for it (**Search for this**: off, weekly, every 3 days or daily; daily for a new title; off, the title is still screened for but not searched). It is saved as soon as you change it, on its own: it is no new version of the rules, and nothing is screened again. A broad title can have **Focuses**: what the work must centre on and, optionally but worth writing, what it must not be.
- **Acceptable Locations**: the way of working and the place together, such as `remote in US` or `remote, hybrid or on-site in New York City`. When you save a new or reworded location, the worker has an LLM write up to two plain search words for it, with the default model of its own step in Settings; they show next to the location, and you can edit them. If writing them fails, the location says why, and you can try again or type them yourself.

The rules are a User Input, versioned as one set: every save, and every set of search words written, is a new version, so a Screening Score can record the version that produced it.

## Screening

Every open posting pulled from a board is screened against your Screening Rules on Google's Gemini Decisions API, with the model `gemini-decision-2` unless you switch it in Settings, before anything else is done with it. Screening needs a **Google key** under **Accounts** in Settings, whatever Provider your other steps use: get one free at [Google AI Studio](https://aistudio.google.com/apikey). Without one, pulled postings are kept unscreened and a banner says why. No keyword rule stands in. They are screened as soon as you save a key.

A posting is screened in two requests at most:

1. Its title and the board's location string are asked about: whether the title is the same role as one of your Target Titles (a pass at 0.5 or more, unless you change it), whether the location is one you accept (0.4 or more), and which Target Title it matches, if any. The match never screens a posting out.
2. Only when the title and location pass and the matched Target Title has Focuses, its description is asked whether it fits each Focus (0.2 or more). One Focus fitting is enough. With no description to ask about yet, the posting waits, screened out. A title that passes without matching any one Target Title is screened in with no Focus asked.

Every score is stored, from 0 to 1, with whether the posting screened in and the version of the Screening Rules it was screened by. Saving Screening Rules screens every open pulled posting again, unless the save changed nothing Screening reads (only the search words). Until it is, a posting does not go on to its extraction or Evaluation on the strength of the earlier rules, and evaluating every posting again leaves it out. Changing how often a title is searched for is no save of the rules, and screens nothing again. A posting whose text changed is screened again too. Manual Entries and closed postings are never screened. Settings shows how many postings wait to be screened. Each request is recorded with its tokens under **Tokens** on the Costs page, as the step `Screening`. It runs as automatic work, behind anything you start yourself, newest postings first. It waits, as other automatic work does, while Google refuses calls for the account or is at its Monthly Cap, or, for a First Run's postings, once the First Run Budget is spent.

### Thresholds and the screening model

Settings holds one screening model, under Screen, and five thresholds for its scores, under Advanced in the stage that uses them (closed, it says how many differ from the model's defaults):

- **Posting Screening**: title (0.5), location (0.4) and Focus (0.2), the score each must reach. While you edit them, Settings shows what saving would do to your open pulled postings, worked out from the scores they already have: how many more pass title and location, how many screen in at once, how many need a Focus check first, and how many screen out. The preview calls and queues nothing.
- **Discovery filtering**: Aggregator (0.4) and IT Services Firm (0.7), the score at which a board Discovery finds is rejected (see [Discovery's rejection gate](#discoverys-rejection-gate)). They apply only to boards checked from then on. Saving them needs no preview, calls nothing, and leaves the Watchlist, the boards already decided and the postings as they are.

A posting that newly passes title and location may match a Target Title whose Focuses it was never asked about. It cannot screen in before that Focus check, which is a call to Google, paid for on its paid tier, so saving asks you first, with the number of postings and about what the checks cost: **Save and screen 25 postings** or **Cancel**. Only the checks you were shown are ever started. If others would be needed by the time you confirm, nothing is saved and you are asked again. A posting whose Focus check is still to be made, or failed, shows under Screened out as waiting for it. When the stored scores settle everything, saving just applies the thresholds. Postings that newly screen in go on to their extraction and Evaluation, which cost extra.

Each model scores differently, so switching the screening model puts all five thresholds back to that model's defaults and screens every open pulled posting again. No posting is extracted or evaluated on the earlier model's scores. The models offered are those the app has tested thresholds for: `gemini-decision-2` and `gemini-decision-1`.

**What is sent to Google:** each posting's title, location string and description, and your Target Titles, Focuses and Acceptable Locations; and, for each company Discovery finds, a summary of its board (see [Discovery's rejection gate](#discoverys-rejection-gate)). Nothing else. Your Career Profile, Preferences, Deal Breakers and Writing Guide are never sent.

**Tiers.** On the free tier, Google allows 200 requests and 50,000 tokens a minute, and 10,000 requests a day. Google may use what is sent on the free tier to improve its products, and people may review it. A first run of more postings than a day's 10,000 requests finishes on the following days. On the paid tier, what is sent is not used to train Google's models but is logged for 55 days to watch for abuse. Tier 1, which needs billing on the Google Cloud project and $5 of prepaid credit, allows 4,500 requests and 3 million tokens a minute, and 150,000 requests a day. A Decisions request costs $0.10 per million input tokens, and its output is free.

Tell the app which tier your key is on: once a Google key is saved, tick or untick **This key is on Google's paid tier** under **Accounts** in Settings (`PUT /api/settings/providers/google/paid-tier`). Every key starts unticked, on the free tier; replacing the key keeps the choice, and removing it clears it. It changes nothing on Google's side. It applies from the next call, with no restart, to Screening and to Discovery's board checks, which share Google's limits:

| | Free (unticked) | Paid (ticked) |
| --- | --- | --- |
| The most the worker sends in a minute | 180 requests and 45,000 tokens | 4,050 requests and 2.7 million tokens (Tier 1's limits less 10%, for higher tiers too) |
| What a Decisions call is recorded as costing | $0, whatever the model's price, so it adds nothing to Google's Monthly Cap or the First Run Budget | its model's price |

Costs already saved stay as they are, and other Gemini calls are neither paced nor priced by it. On either tier the worker makes no Decisions call for a minute after Google answers 429. Ticked on a free key, Google refuses the calls over its limits, and work is delayed.

**If you were on the paid tier before the app had this setting, tick it after updating.** Until you do, the worker keeps to the free tier's pace, and your Decisions calls count as $0 though Google charges for them.

## Search Providers

Discovery searches the web through the **Search Providers** you give a key for, under **Accounts** in Settings: [Serper](https://serper.dev/), the one to start with, and [Brave](https://brave.com/search/api/), a second source that finds some companies Serper misses. It runs on every one that has a key and is not off, and only those; with no key set, or each one with a key off, it makes no searches, and Settings and the Searches page say so. Each has a frequency, under **Discover** in Settings: Serper is searched through daily and Brave weekly unless you choose otherwise (off, weekly, every 3 days or daily); off pauses one and keeps its key. Next to it are the most pages a run reads and, on Serper, its Fresh Runs' freshness filter and how often it runs a Full Sweep (see [Searches](#searches)).

Saving a key checks it with one search request, which counts as use on your plan. A key the Search Provider refuses is not saved, and Settings shows why; a key saved before stays. A new, replaced or removed key applies from Discovery's next run, with no restart. Keys are stored as the LLM Providers' are, in the app's database, per owner and unencrypted, and shown only masked ([ADR-0006](docs/adr/0006-provider-keys-are-stored-per-owner-unencrypted.md)). `SERPER_API_KEY` and `BRAVE_API_KEY` are no longer read: one left in `.env` is ignored, so enter it once in Settings.

## Searches

The app makes **Searches** from the Screening Rules: one for each Target Title that is not off, paired with each search word of every Acceptable Location (a word two locations share, in any case, makes one Search). You never write or edit a Search: every new version of the rules, saved or holding newly written search words, and every change to how often a title is searched for, adds Searches for new pairings and soft-deletes those it no longer makes, so whatever a Search found keeps pointing at it; a pairing that comes back brings back the same Search.

**How often.** A frequency (off, weekly, every 3 days or daily) is set on each Target Title (in the Screening Rules), each ATS and each Search Provider (both under **Discover** in Settings). Each Search runs on each search host of an ATS through each Search Provider as often as the least frequent of the three, and never when any of them is off:

| Title | ATS | Search Provider | Runs |
|---|---|---|---|
| daily | Ashby, daily | Serper, daily | daily |
| daily | iCIMS, weekly | Serper, daily | weekly |
| daily | Ashby, daily | Brave, weekly | weekly |
| weekly | Ashby, daily | Serper, daily | weekly |
| any | Workable, off | any | never |

A **supported** ATS, one the ETL has an adapter for (see [Watchlist and the known ATSs](#watchlist-and-the-known-atss)), is searched every 3 days unless you choose otherwise, from the run that first reports its adapter. Any other is off until you turn it on, and what Discovery finds there becomes Leads. Greenhouse's two hosts share one setting. With no ATS searched it makes no searches, and no Search is marked failed.

The app decides what is due from the Search Runs it recorded: a Search on a host through a Search Provider is due when its last successful run is at least its frequency old, counted in UTC days, or when it never ran, so a new Target Title or location is searched on the next daily run whatever its frequency. One that failed, of either kind below, is not run again the same UTC day. Changing a frequency applies from the next run.

**Fresh Runs and Full Sweeps.** Each Search's first run on a host through a Search Provider is a **Full Sweep**, which asks for pages however old. On Serper, the later runs are **Fresh Runs**, which ask only for pages published recently (Google's `tbs=qdr:` filter): the past day, week or month, or none for no filter; the past week unless you choose otherwise. A Full Sweep also runs every 1, 2, 4 or 8 weeks, or never again (every 4 weeks unless you choose otherwise), counted from the last Full Sweep that succeeded, so Fresh Runs never put one off; when both are due only the Full Sweep runs, and one that fails is tried again the next day. A Fresh Run whose filter would not reach back to the last success, as after days Discovery did not run, is a Full Sweep instead, unless Full Sweeps are off. On Brave every run is a Full Sweep, since its filter hides most ATS results. Both are set next to Serper's key, with the most pages a run reads on each Search Provider: 6 pages of 10 results on Serper and 2 of 20 on Brave unless you choose otherwise, up to 10. Only the past week's filter has been tried against real searches.

A filter shorter than a frequency in use would miss days, so the app refuses, with the reason, a save that would bring one in, whichever side it changes: Serper's filter, or a Target Title's, an ATS's or Serper's frequency (while Serper is off, its filter misses nothing). A Target Title's frequency counts whether or not a location has given it search words yet. Saves are checked one at a time, so two saves each valid alone cannot together miss days. Turning something off, or searching more often, is never refused. An ATS newly supported starts every 3 days without a save; a Fresh Run that would miss days for it is then a Full Sweep.

**Monthly Caps.** Each Search Provider has a Monthly Cap in requests, next to its key under Accounts in Settings: 2,000 on Serper and 900 on Brave unless you change it, or turn it off. A calendar month (UTC) counts every request a Search Provider answered: each page read, each retry, failed runs, a First Run's searches and key checks, a refused key's too; but not Serper's resolving of Google links, which is free. The webapp hands the ETL only the Search Runs whose pages fit in what is left of the month, each under a run id of its own and holding its pages until a report of that run id, and the ETL never makes more requests on a run than that, retries included: one that would is stopped, and reported failed with what it found. Two Discovery runs at once never share the last of a cap, and a run is charged once, however often its reports are sent. A run reported frees what it did not use at once; one handed out and never reported goes on holding its pages for its month, since they may have been spent, and its Search may be handed out again after 6 hours. When what is left is fewer than a run's pages, Discovery on that Search Provider stops and its Search Runs wait, never dropped: Settings and the Searches page say so, and that it resumes on the first of the next month (or sooner with a higher cap or fewer pages), or, for a cap fewer than a run's pages, that it waits until you raise or turn off the cap or read fewer pages; the other Search Provider goes on. A key's check is never held back by the cap. Settings shows each one's requests this month, and an estimate of a month of searches (30 days, replayed with the rules that say what is due, each run counted at a request a page, at the pages past successful runs on the same host, Search Provider and kind read on average, or its pages before any ran). Changes to how often, how many pages, the filter or Full Sweeps, there or for an ATS, are saved only when you press Save, so the estimate shows first what they would use.

The **Searches** page (under Scouting) shows which ATSs are searched and how often, or that none is, and lists the Searches grouped by Target Title, each with its title's frequency, when it last ran and how that went (never run, OK, or failed with the errors the ETL reported), the companies it added to the Watchlist (in all, and in the last 7 days) and the Leads it found first.

## Discovery results

A **Search Run** is one Search on one search host through one Search Provider. The ETL reports each with an id it makes (so a retried report counts once), the requests the Search Provider answered, retries included, and its raw result URLs or its error, and the app records it with what it came to: the companies added, and those left out by the limit below. One host failing does not stop the Search's other hosts; the Searches page shows a Search as failed while its latest run on any host and Search Provider still in use failed. Runs are kept when their Search is soft-deleted.

The app files every result URL through the known-ATS registry: a board, or a posting on it, on a supported ATS joins the Watchlist unverified, recording the Search and the Search Run that found it, when, and whether that was in its ATS's **First Run**, unless the Watchlist already holds it (watched, removed by you or rejected by Discovery; a broken one gets another try); a posting on a known but unsupported ATS becomes a **Lead**, one per posting, keeping the first Search that found it and Serper's title when there is one (Brave's results are URLs only); anything else, a bare board on an unsupported ATS included, is dropped. The app never fetches a Lead's page. The Setting **Limit companies added per run** (under Discover in Settings; on at 50 by default) caps the companies a day's runs add, in the Search Providers' ranking order, counting the UTC day; boards over it are added by a later day's run. An ATS's First Run covers the companies found from the first time it is searched while supported until the first UTC day by which every active Search has run on each of its hosts without failing at least once while the ATS was supported (on one Search Provider at least, on whatever days, since Searches run on their own schedules; a run while it is not supported finds only Leads, so it does not count) and on which the limit left no company out.

### Discovery's rejection gate

A company Discovery found is checked on its first pull, before anything of its board is stored, so that Aggregators, IT Services Firms and ATS test boards stay off the Watchlist. A company you pasted is never checked. The board is rejected by the first of these it meets:

1. **Test board**: its name contains `demo`, `sandbox` or `test`, or a description mentions a "testing environment".
2. **Agency wording**: at least 15% of its descriptions, and at least 3, speak of one specific client as an agency does ("our client is", "a confidential client", "corp-to-corp").
3. **Scores**: the screening model in Settings scores how likely the board is an Aggregator's and an IT Services Firm's, in one request over a summary of it: its name, how many postings, distinct titles and departments it has, its most common titles, up to 10 locations and the openings of 5 descriptions. It is rejected when either score reaches its Discovery threshold (0.4 and 0.7 unless you change them).

Each board is decided once. The Watchlist entry keeps the decision with what it was made on: the rule, or the model, both scores and both thresholds. Later changes to Settings or the Screening Rules never check it again. A rejected company moves to **Rejected by discovery** on the Watchlist page, with the reason; it is no longer pulled, and Discovery never adds or checks it again. **Add anyway**, or pasting its URL, watches it: its next pull is stored with no check.

A board that cannot be checked yet stays on the Watchlist undecided, with nothing of it stored, and its next pull tries again. The Watchlist page says why: there is no Google key, Google refuses calls for the account, its Monthly Cap is reached (or, in a First Run, the First Run Budget is spent), the model has no price, the check failed or was not answered within two minutes, an earlier pull's check was still under way, or the board lists no postings. An answer that comes later still decides on the board, for its next pull. Pasting its URL meanwhile watches it with no check.

Each check is recorded in what LLM calls used and cost as the step `Board check`, as automatic work, and as part of the ATS's First Run when the company was found in one.

## Watchlist and the known ATSs

The **Watchlist** page (under Scouting) lists the companies whose boards the Pipelines pull, in a table of 25, 50 or 100 to a page, with one company always open beside it. Each row shows how many of the company's postings are active, screened in, and recommended (apply or maybe). Every column sorts, and the most screened in come first. The search finds any part of a company's name or board, across every page, and the counts on the filters follow it. Each company is in one filter besides **All**, the first of these that fits:

- **Rejected by discovery**: see [Discovery's rejection gate](#discoverys-rejection-gate).
- **Needs attention**: broken, or its last pull failed or could not check the board.
- **With matches**: at least one posting screened in.
- **None screened in**: active postings, none of them screened in.
- **Nothing active**: no posting on the board, or not pulled yet.

**+ Watch a company** takes the URL of a company's careers board, or of any of its postings: the app recognises the board, names the company from the board's slug, and marks it unverified until its first successful pull.

The open company stays open while you page, sort, search or filter, as long as it is on the page you get; otherwise the first one there opens. On a phone the list shows alone, a company you pick takes its place, and **All companies** goes back. Of the company it shows:

- **Rename and Remove**: the new name applies to all its Job Postings, and later pulls keep it. Removing a company keeps its stored Job Postings, and pasting its URL again brings it back.
- **Its numbers**, as the steps a posting takes: active, screened in, evaluated, apply or maybe, each with where the others went. Under "What the numbers mean" is what each counts. A posting you triaged or started an Application for before its Evaluation is one "you acted on first": it gets no Evaluation unless you ask for one, so it is not counted as waiting for it.
- **Every posting pulled for it**, each on one tab: **Screened in** (best evaluated first, each saying its recommendation or where its Evaluation stands), **Screened out** (near misses first, with the questions each failed, and **Evaluate anyway**), and, when it has any, **Waiting for Screening** and **Closed**. More load as you scroll. The search covers all of its titles, and each tab says how many match.

The page updates by itself while an Evaluation is queued or running. What it shows is in its address, so going back from a posting returns to the same company, tab, search and place in the list.

It reads `GET /api/watchlist` (a page of companies, with their numbers and the count of each filter), `GET /api/watchlist/{id}` (one of them) and `GET /api/watchlist/{id}/job-postings` (a page of one tab of its postings).

Only a board on a **supported** ATS can be watched. The ETL reports the ATSs it has Pipelines for at the start of every run, and an ATS is supported exactly while the latest report names it. Until the first report none is, and a paste says that the Pipelines have not reported their adapters yet.

### The ETL-facing API

The ETL reaches the webapp only through the endpoints under `/api/etl/` (see <http://localhost:8000/docs>), and each refuses a request without the service credential, sent as `Authorization: Bearer <ETL_SERVICE_TOKEN>`. Set `ETL_SERVICE_TOKEN` to a long random value in `.env`; Compose passes the same value to the API and to Airflow. With no credential configured the API refuses every ETL request. This credential is the ETL's only, separate from any user login. To try the Watchlist with ATSs the ETL has no adapter for yet, report adapters by hand (the ETL's next run replaces that report with its own):

```sh
curl -X POST localhost:8000/api/etl/adapters -H "Authorization: Bearer job-scout-etl-local" \
  -H "Content-Type: application/json" -d '{"adapters": ["greenhouse", "ashby", "lever", "workday"]}'
```

Discovery reads the Search Providers in use, with the key in full, and the Search Runs that are due (each a Search with its Target Title and search word, a search host and a Search Provider, with its kind, `fresh` or `full`, its freshness filter, `none` for a Full Sweep, the most pages to read, the most requests to make, retries included, and the `run_id` to report it under) from `POST /api/etl/searches/due` with `{"batch_id": "..."}`, an id the ETL makes for each Discovery run and sends with each of its asks, so that a run handed out to one is never handed out to another at the same time, and reports each Search Run under its `run_id` with `POST /api/etl/searches/results`, or `POST /api/etl/searches/failures` when it failed, which the Searches page shows: `{"run_id": "...", "search_id": 1, "host": "jobs.lever.co", "provider": "serper", "kind": "fresh", "freshness": "past_week", "requests": 1, "pages": 1, "results": [{"url": "...", "title": "..."}]}`, with `"error": "..."` in place of `results` for a failure. A failed run that had found something reports its failure first, then those results, with the same `run_id`.

Because that answer holds keys, the frontend refuses `/api/etl/*`: only containers on the Compose network, and this machine through the API's own port, can reach it. To check the running app, ask the frontend for it, which answers `404`, and then for a user-facing endpoint, which answers `200`:

```sh
curl -s -o /dev/null -w "%{http_code}\n" localhost:5173/api/etl/searches/due -X POST -H "Authorization: Bearer job-scout-etl-local"
curl -s -o /dev/null -w "%{http_code}\n" localhost:5173/api/settings/search-providers
```

Each pull of a watched board ends in one of two calls, and the Watchlist page shows when the last one was and how it went:

- `POST /api/etl/boards/snapshots`: every posting the pull read, as JSON up to 50 MB, normally gzip-compressed (`Content-Encoding: gzip`). The app stores all of them ([ADR 0002](docs/adr/0002-every-job-posting-is-stored-screening-only-gates-extraction.md)), overwrites those whose title, location or description changed, and reopens closed ones that are back. A `complete` snapshot also closes the open postings it does not contain; when it is empty, a board with 5 or more open postings closes only on the second pull in a row that comes back empty. A successful pull marks the company verified, and the name the board gives (`board_name`) becomes the company's unless you renamed it. The first snapshot of a company Discovery found is answered once its board was checked, which may take up to two minutes, and `board` in the answer says what came of it: `ingested`, `rejected` or `undecided`.
- `POST /api/etl/boards/outcomes`: a pull that produced no snapshot, and why. `failed` seven pulls in a row marks the company **broken**: it is no longer pulled, and its open postings close. Pasting its URL again, or Discovery finding it again, gives it another try. `rate_limited` is only recorded.

Both refuse (409) a board that is not an active Watchlist entry. Each call names its pull by a `pull_id` the ETL makes and repeats on every retry, so a retry changes nothing.

To try it by hand, watch `https://jobs.lever.co/acme`, then:

```sh
echo '{"pull_id": "by-hand-1", "ats": "lever", "ats_board": "acme", "complete": true, "includes_descriptions": true,
  "postings": [{"ats_posting_id": "1", "title": "Data Engineer", "location_text": "New York, NY",
  "workplace_type": "hybrid", "description": "Build pipelines.", "url": "https://example.com/1",
  "ats_published_at": "2026-12-01T09:00:00Z", "raw_payload": {}}]}' | gzip |
  curl -X POST localhost:8000/api/etl/boards/snapshots -H "Authorization: Bearer job-scout-etl-local" \
  -H "Content-Type: application/json" -H "Content-Encoding: gzip" --data-binary @-
```

### The known-ATS registry

Every ATS the app recognises is declared once, in [`ats_registry/registry.py`](webapp/backend/src/job_scout/ats_registry/registry.py), with no "supported" flag. It knows 8 ATSs on 9 search hosts:

| ATS | Search hosts | Board (`ats_board`) |
| --- | --- | --- |
| Greenhouse | `job-boards.greenhouse.io`, `boards.greenhouse.io` (and their `?for=` embed URLs) | the board token, lowercased |
| Ashby | `jobs.ashbyhq.com` | the job board name, decoded and lowercased: `Solo%20Funds` is `solo funds` |
| Lever | `jobs.lever.co` | the site, lowercased |
| Workday | `myworkdayjobs.com` | `{tenant}.{cluster}.myworkdayjobs.com/{site}`, without the locale |
| iCIMS | `icims.com` | the subdomain, lowercased |
| Workable | `apply.workable.com` | the account, lowercased |
| Rippling | `ats.rippling.com` | the board slug |
| SmartRecruiters | `jobs.smartrecruiters.com` | the company identifier |

To add an ATS, append a `KnownAts` to `KNOWN_ATS`: its `name` (the name the ETL's adapter reports), the `label` users read, the `search_hosts` Discovery searches it on once it is supported, and one `BoardUrl` per URL shape that names a board, a regular expression over `host/path?query` whose named groups format the board (and the slug the company name is tidied from). Add a case for each URL shape to `test_every_known_ats_parses_its_board_and_posting_urls` in `webapp/backend/tests/test_watchlist.py`. The ATS becomes supported once an ETL adapter for it reports the same `name`.

**Host scope:** the registry covers the US/global hosts only. EU Greenhouse (`job-boards.eu.greenhouse.io`) and EU Lever (`jobs.eu.lever.co`) boards are recognised only to say that they are not supported yet; they are neither searched nor pulled.

## The ETL

The ETL is a separate Python project in [etl/](etl/) that runs on [Apache Airflow](https://airflow.apache.org/) 3. It reaches the webapp only through the ETL-facing API, presenting the service credential, and never connects to the app's database. It owns no application state: Airflow's own Postgres holds only Airflow's metadata (DAG runs, task states), and anything worth keeping is sent to the webapp.

Compose runs Airflow next to the app, on the `LocalExecutor`: `airflow-db` (Airflow's metadata database), `airflow-init` (migrates it, then exits), `airflow-api-server` (the Airflow UI and API, on <http://localhost:8080>, published on `127.0.0.1` only), `airflow-scheduler` (schedules the DAGs and runs their tasks) and `airflow-dag-processor` (parses the DAG files in `etl/dags/`). Like the app, the Airflow UI has no login: everyone who reaches it is an admin, so never expose it to a network.

Every app, frontend and Airflow container runs as an unprivileged user (UID 10001), not root. Airflow writes its task logs to the `airflow-logs` volume, which takes its owner from the image only when it is first created. A volume made before the containers stopped running as root still belongs to root, and Airflow can no longer write to it, so remove it once: run `docker compose down`, then `docker volume rm job_scout_airflow-logs` (the prefix is the Compose project name, by default the checkout's directory name). It holds only task logs.

**DAG `daily`** runs every day at midnight UTC, and once as soon as Airflow first starts, so a fresh install reports its adapters straight away. It is not paused when created. Its tasks:

1. `report_adapters`: reports the ATSs the ETL has adapters for to the webapp (`POST /api/etl/adapters`), which from then on supports exactly those. The ETL ships the Greenhouse, Ashby and Lever adapters, so Greenhouse, Ashby and Lever boards can be watched and Discovery searches Greenhouse's two hosts, Ashby's one and Lever's one; a pasted URL on any other ATS says it is not supported yet.
2. `discovery`: asks the webapp which Search Runs are due (`POST /api/etl/searches/due`, under an id of its own, with the keys of the [Search Providers](#search-providers) in use; see [Searches](#searches) for how often each runs), runs them one at a time in the order given (by Search, then Search Provider, Serper first, then host), reports each, and asks again until nothing is due; a run it already ran in this task is never run again, so a lost report cannot keep it asking. It keeps the keys in memory only: never in a log, a task's result or an XCom. Each query is `"<Target Title>" "<search word>" site:<host>`, with no `OR` chains, and reads up to the pages the webapp says (6 of 10 results on Serper and 2 of 20 on Brave unless set otherwise; on Brave a short page is the last only if Brave does not say more results follow). A Fresh Run on Serper adds its freshness filter (`tbs=qdr:d`, `qdr:w` or `qdr:m`); a Full Sweep has none. Each Search's run on one provider submits its results, URLs in ranking order, to `POST /api/etl/searches/results` with the provider's name: Serper's with each result's title, Brave's as URLs only (`title: null`), as Brave's terms ask. No snippet is sent, and the ETL keeps nothing it finds. Serper may give a result's link as a Google redirect (`https://www.google.com/goto?url=...`), which the webapp could not file, so the ETL has Serper resolve them (`POST https://google.serper.dev/resolve`) and submits the real links instead; it never asks Google, which answers with a robot check, nor opens the page itself. Resolving costs no credits, so it counts neither in the run's requests nor toward the Monthly Cap (the task's log warns if Serper ever says it took some). It is slow, and may leave some links for later: the ETL asks again for those, no sooner than Serper says, for up to `SEARCH_RESOLVE_LIMIT_SECONDS` a query (300 by default), while it searches the next queries, and reports each run once its links are settled. A call that fails only leaves its links unresolved. A link still unresolved by then is replaced by its board's URL when it is on Greenhouse, Ashby or Lever and Serper shows which board (`https://jobs.lever.co › acme › apply`), and is left out otherwise. A query with more than half of its Google links left out fails, though what it found is still submitted. The task's log counts, for each query, the links resolved, replaced by a board and left out. A character that cannot be stored (half an emoji, or a NUL) is removed from a title, and a result whose link holds one is left out and counted in the log; neither fails the query. A query the provider could not answer (no connection, a timeout, a 429 or a 5xx it may recover from) is retried twice, after `SEARCH_RETRY_WAIT_SECONDS` and then twice that, but a run never makes more requests than the webapp says, its share of the [Monthly Cap](#searches): one that would fails, with what it found. A query that still fails ends that provider's run of the Search, whose results so far are still submitted, and the Search is reported failed (`POST /api/etl/searches/failures`) with the provider's error (with its key left out, should the provider's answer repeat it; an answer of a shape the provider does not document fails the query too), after every provider's results, so the Searches page shows the failure; the other Searches run on. With no Search Provider in use, or nothing due, nothing is searched and no Search is reported failed. A failed Search does not fail the task: only the webapp's not answering does. A run costs about one request per Search, host and page read: for 6 Searches on the 4 hosts of Greenhouse, Ashby and Lever, at most 144 Serper requests and 48 Brave requests on a day all of them are due at the default pages, retries and Serper's second asking for an empty first page included, since a run never makes more requests than its pages; a Fresh Run usually reads fewer pages than a Full Sweep.

3. `pull_greenhouse`, after `discovery`, and side by side with the other ATSs' board pulls as they ship: pulls every watched Greenhouse board, neither removed nor broken (`GET /api/etl/watchlist?ats=greenhouse`), in one request, `GET https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true`, whether the board was found on `job-boards.greenhouse.io`, on `boards.greenhouse.io` or embedded (`?for=`), and submits it as a complete snapshot, gzip-compressed, to `POST /api/etl/boards/snapshots`. Each Greenhouse job is one posting, by its `id`, even when several share an `internal_job_id` or have none (a prospect post): its title, its location's name, its first publication date, its link, and its description as plain text. Greenhouse says nothing of the way of working, so that is left to Extraction. The company is named from the jobs' `company_name`; for a board never pulled yet whose jobs name none, the board itself is asked (`GET /v1/boards/{token}`). A job without a title or without its description is left out, so a stored posting never loses its text; the snapshot is then sent as not complete, and so is one of a board that lists fewer jobs than it counts (`meta.total`), so that no posting closes for it. A board Greenhouse cannot pull (gone, a 404, an answer the ETL cannot read, or no answer after the retries) is reported failed to `POST /api/etl/boards/outcomes`, and one it still answers 429 rate limited; a snapshot the webapp refuses for what it holds (a 409, 413 or 422) is reported failed too, with the webapp's reason, so the Watchlist page shows it. A failed board never stops the others, nor fails the task: only the webapp's not answering, or any other refusal (such as of the credential), does. A request Greenhouse could not answer (no connection, a timeout, or a 429 or 5xx it may recover from) is retried twice, after `BOARD_RETRY_WAIT_SECONDS` and then twice that.

4. `pull_ashby`, after `discovery`, side by side with `pull_greenhouse`: pulls every watched Ashby board the same way (`GET /api/etl/watchlist?ats=ashby`), in one request with the pay included, `GET https://api.ashbyhq.com/posting-api/job-board/{name}?includeCompensation=true`, by the job board name (lowercased) as the board's URL gives it (percent-encoded again, so `solo funds` is asked for as `solo%20funds`), and submits it as a complete snapshot. Each listed job is one posting, by its `id` (or, without one, the last segment of its `jobUrl`): its title, its location followed by each of its `secondaryLocations` not already named, in order, joined with `; `, its way of working from `workplaceType` alone (`OnSite`, `Remote` or `Hybrid`; anything else, and `isRemote`, which is true for hybrid jobs too, is left to Extraction), its `publishedAt`, its `jobUrl`, and its `descriptionHtml` as plain text. When Ashby gives the pay, a `Compensation` section follows the description: Ashby's summary (`compensationTierSummary`), or each pay zone on a line of its own when there are several. A job Ashby marks unlisted (`isListed: false`) is not on the board, so a stored one closes. Ashby does not name the company, so the Watchlist entry keeps its name. A job without a title or without its description is left out, and the snapshot is then sent as not complete; failed, rate-limited and refused pulls, and retries, are handled as for Greenhouse.

5. `pull_lever`, after `discovery`, side by side with `pull_greenhouse` and `pull_ashby`: pulls every watched Lever site the same way (`GET /api/etl/watchlist?ats=lever`), in one request, `GET https://api.lever.co/v0/postings/{site}?mode=json`, by the site (lowercased) as the board's URL gives it, and submits it as a complete snapshot. Each posting is one posting, by its `id`: its title (`text`), its location (every one of `categories.allLocations`, each named once and joined with `; `; without those, `categories.location`; without that, `country`), its way of working from `workplaceType` alone (`onsite` or `on-site`, `remote` or `hybrid`; `unspecified`, and anything else, is left to Extraction), its `createdAt`, its `hostedUrl`, and its description as plain text: its `opening`, its `descriptionBody`, each of its `lists` (the list's heading, then its items) and its `additional`. When Lever gives the pay, a `Compensation` section follows the description: the `salaryRange` (such as `USD 150,000 – 200,000 per year`), then the `salaryDescription`. Lever does not name the company, so the Watchlist entry keeps its name. A posting without a title, or without any of its description, is left out, and the snapshot is then sent as not complete. Lever's API lists no postings (`200 []`) for a site it no longer has, just as for an empty one, so a site that lists none is checked on Lever's job site, `https://jobs.lever.co/{site}`, with a `HEAD`, or a `GET` when the `HEAD` answers neither 200 nor 404: a 404 means the site is gone, and is reported as a failed pull, so its postings stay open and the failures count towards a broken board; a 200 submits the empty snapshot as complete. Any other answer (a redirect, which is not followed, a 429 or a 5xx after the retries) is reported as a failed or rate-limited pull too: the empty snapshot is never sent unless Lever shows the site. Failed, rate-limited and refused pulls, and retries, are otherwise handled as for Greenhouse.

Every adapter turns an ATS's HTML description into plain text the same way (`etl/src/job_scout_etl/plain_text.py`): entities unescaped, each paragraph and heading a block of its own separated by a blank line (`\n\n`), each list item a line of its own after `- ` (or its number), nested items indented, inline markup dropped with its text kept, and what a browser does not show (a document's head, scripts, styles, `<noscript>`, `<template>`) left out. The description is always complete: never shortened, and never stripped of boilerplate. Structured pay an ATS gives is appended the same way too, as a short plain-text `Compensation` section (`etl/src/job_scout_etl/compensation.py`), so Extraction, the Evaluation, Deal Breakers and Evidence Match read it; the salary ranges are still extracted from the text. What every adapter shares about pulling a board (reading the Watchlist, the pull's id, submitting or reporting, and isolating a failed board) is in `etl/src/job_scout_etl/board_pulls.py`.

To run the DAG now, press **Trigger** on its page in the Airflow UI, or run `docker compose exec airflow-scheduler airflow dags trigger daily`. A failed task retries three times, a minute apart, and each call to the webapp is itself retried twice, after `API_RETRY_WAIT_SECONDS` and then twice that, when the webapp could not answer it (no connection, a timeout, or a 429, 500, 502, 503 or 504). Every ETL-facing endpoint is idempotent, so a retried call never applies twice. Any other error answer, such as a refused credential, fails at once.

The ETL's environment variables, each with a default in [compose.yaml](compose.yaml):

- `ETL_SERVICE_TOKEN`: the service credential, the same one the API checks.
- `API_RETRY_WAIT_SECONDS`: how long a failed call to the webapp waits before its first retry (default 2).
- `SEARCH_RETRY_WAIT_SECONDS`: how long a search request the provider could not answer waits before its first retry (default 2).
- `SEARCH_RESOLVE_LIMIT_SECONDS`: how long Serper is given to resolve one query's Google links, waits included, before those left are replaced by their board's URL or left out (default 300).
- `BRAVE_REQUEST_INTERVAL_SECONDS`: how far apart Brave's requests are spaced, to stay under its plan's per-second limit (default 1).
- `BOARD_RETRY_WAIT_SECONDS`: how long a request to an ATS it could not answer waits before its first retry (default 2).
- `AIRFLOW_PORT`: where the Airflow UI is published (default 8080).
- `AIRFLOW_DB_USER`, `AIRFLOW_DB_PASSWORD`, `AIRFLOW_DB_NAME`: Airflow's metadata database.
- `AIRFLOW_SECRET`: signs Airflow's sessions and the tokens its components present to each other. Set it to a long random value in `.env`.

Inside its containers the ETL reads `JOB_SCOUT_API_URL` (where the webapp's API is; Compose sets `http://api:8000`), `ETL_SERVICE_TOKEN`, `API_RETRY_WAIT_SECONDS`, Discovery's three settings above and `BOARD_RETRY_WAIT_SECONDS`; Airflow reads its own `AIRFLOW__*` variables, which `compose.yaml` sets.

Each Airflow task only calls an entrypoint in `etl/src/job_scout_etl/tasks.py`, where the work is; the DAG files in `etl/dags/` say when, in what order and with what retries. The entrypoints hold no Airflow, so the tests run them directly. The adapters the ETL reports are listed in `etl/src/job_scout_etl/adapters.py`; each ATS's adapter is a module of its own, such as `greenhouse.py`, `ashby.py` or `lever.py`.

## Test

The backend tests drive the HTTP API against a real Postgres, which they start in a throwaway container, so Docker must be running. Queued tasks run to completion inside the test. You need [uv](https://docs.astral.sh/uv/).

```sh
cd webapp/backend
uv run pytest          # tests
uv run mypy src tests  # type checks
uv run ruff check .    # lint
uv run lint-imports    # the backend's package order (also run by the tests)
```

The browser tests drive the React app in headless Chromium, against the API and the fake LLM: a smoke test that sets up a Provider and a default model on an empty database, then pastes, confirms and saves a posting, tests of the Settings page and its sections, and tests of the Markdown editor on the Document pages. They need the frontend's packages (`npm ci` in `webapp/frontend`) and Chromium (`uv run playwright install chromium` in `webapp/backend`, once). Leave them out with `uv run pytest -m "not browser"`.

Type-check the frontend with `npm run typecheck` in `webapp/frontend`.

The ETL's tests run its task entrypoints against the real webapp, served in-process on a real Postgres in a throwaway container (so Docker must be running), with every service outside the webapp faked: a request to a host no test serves fails the test, so no test reaches the live internet, and none needs a running Airflow. A further test loads the DAGs into an Airflow `DagBag` and checks they import with no errors and have the expected tasks and dependencies.

```sh
cd etl
uv run pytest          # tests
uv run mypy .          # type checks
uv run ruff check .    # lint
```

The ETL's development environment installs the webapp backend from `webapp/backend` for these tests only; the ETL itself never imports it. After changing the backend's dependencies, run `uv lock` in `etl` too.

## Develop

- **Frontend**: develop the frontend on your machine, with the backend in Compose. Run `docker compose up api worker` (this also starts the database and the migrations, and leaves the frontend container off so port 5173 is free), then `npm ci && npm run dev` in `webapp/frontend`, and open <http://localhost:5173>. The Vite dev server reloads on every change and proxies `/api` to the API on `localhost:8000`.
- **API client**: the frontend's client in `webapp/frontend/src/api` is generated from the backend's OpenAPI schema. After changing the HTTP API, run `npm run generate-api` in `webapp/frontend` (it needs uv) and commit the result.
- **Migrations**: after changing the models, create a migration with `DATABASE_URL=... uv run alembic revision --autogenerate -m "..."` in `webapp/backend` against a migrated database, review it, and apply it with `uv run python -m job_scout.migrations`.

## Backend layout

The backend in `webapp/backend/src/job_scout/` has one package per domain concept ([ADR-0004](docs/adr/0004-backend-code-is-one-package-per-domain-concept.md)). A change to one concept should stay inside its folder. Every package has the same four files, except that a package with no routes of its own (`triage`, `ats_registry`, `searches`, `waits`, `model_prices`, `pipeline_extraction`, `board_checks`) has no `routes.py` and, with nothing to parse or return, `searches`, `waits`, `model_prices`, `pipeline_extraction` and `board_checks` have no `schemas.py`. `llm_runs` serves the waits' routes, since how many postings a wait holds and what trying again queues are its own:

- `routes.py`: the FastAPI routes. They parse the request, call the package and map its errors to HTTP. They hold no rules.
- `schemas.py`: the Pydantic request and response models.
- `models.py`: the package's SQLAlchemy tables.
- `domain.py`: the package's rules and queries.

Some packages have more modules: `shipped.py` (the price table that ships with the app), `prices.py` (the model prices Settings lists, and saving or dropping the owner's), `registry.py` (the declarative list of known ATSs), `pulls.py` (what a board pull does to its Watchlist entry), `gate.py` (what Discovery's rejection gate decided on a Watchlist entry's board, and whether it is still to be checked), `rules.py` (the gate's rules that ask no model), `runs.py` (the record of the Search Runs, how each Search last ran, and when each First Run ends), `due.py` (the Search Runs that are due and of what kind, from the frequencies, the Fresh Run settings and the runs recorded), `caps.py` (what each Search Provider used of its Monthly Cap, and handing out only the runs that fit; in `settings`, each Provider's cap, the First Run Budget, and what counts toward each), `estimate.py` (a month's requests for settings not saved yet), `freshness.py` (the rule that refuses a freshness filter shorter than a frequency in use, and the saves it checks), `options.py` (the pages a run reads on each Search Provider, and Serper's freshness filter and Full Sweep frequency), `request_body.py` (reading a gzip-compressed request), `prompt.py` (building an LLM prompt), `tasks.py` (a background task the worker runs), `key_check.py` (the search request that checks a Search Provider's key), `questions.py` (the fixed questions of Screening, with the scores they give and what the thresholds make of them, and of the board check, with the summary it asks about), `tuning.py` (previewing and saving Screening's thresholds, and switching its model), `screening.py` (the screening model and its thresholds, as Settings holds them), `switches.py` (which stages are switched off, and whether a run may start), `extraction.py` and `search_words.py` (what the LLM returns), `generation.py` (what a Cover Letter generation is written from and how its draft is stored, shared by `domain.py` and `tasks.py`), and in `activity` its own `runs.py` (the LLM runs of every step as rows of one shape), `worker.py` (the worker's heartbeat, its busy slots and when each look last ran), `etl.py` (what the ETL last reported) and `procrastinate_tables.py` (the columns read of Procrastinate's tables).

A package imports only from the packages below it. From the top:

1. `watchlist_view`: what the Watchlist page reads: the companies a page at a time, each with where its postings stand, and one company's postings by tab; `activity`: what the Activity page reads, in one read-only transaction: the runs of every step from their own tables, the queue's order, retry times and heartbeat from Procrastinate's, and what the ETL last reported
2. `posting_view`: how a Job Posting appears in lists and on its page; `etl_api`: the ETL-facing HTTP contract, the service credential it requires, and what a board snapshot does across Discovery's rejection gate, the Watchlist and the Job Postings
3. `notes`, `cover_letters`; `pipeline_extraction`: the automatic work that takes a Pipeline posting that screened in to the Triage inbox, its Pipeline Extraction then its Evaluation, as LLM runs, and what is due it; `costs`: what a month cost, for the Costs page, from the LLM calls recorded and what each Search Provider used, and what Discovery found for its requests
4. `clippings`, `applications`; `screening`: screens every open pulled Job Posting against the Screening Rules on Google's Gemini Decisions API, as LLM runs, what waits to be screened, and what new thresholds or another model change; `discovery`: decides which Search Runs are due and of what kind, records each Search Run and files its results into the Watchlist and Leads under the daily limit on companies added, shows the ATSs searched, how each Search last ran and what it found on the Searches screen, and saves the frequencies and Serper's freshness filter, refusing a filter shorter than a frequency in use (it reads the Target Titles' frequencies, so it sits above `screening_rules`); `board_checks`: Discovery's rejection gate, which checks a found company's board on its first pull, by its rules and then as an LLM run on Google's Gemini Decisions API that the snapshot waits for
5. `triage`, `evaluations`; `screening_rules`: the Target Titles and Acceptable Locations the user wants, versioned as one set, the LLM run that writes each location's search words, how often each Target Title is searched for, and the Searches each version makes
6. `posting_text`: a Job Posting as the LLM reads it, and the check that a quote is in it; `llm_runs`: the lifecycle of every background job that calls the LLM (queueing, order, status, retries, failures, stuck runs, and the runs a wait holds), which each feature plugs into with a job in its `tasks.py`; `watchlist`: the companies the Pipelines pull; `leads`: the postings Discovery found on unsupported ATSs; `search_providers`: the owner's key for each Search Provider, checked before it is saved and handed to the ETL, how often Discovery searches through each, the pages a run reads on each and Serper's freshness filter and Full Sweep frequency, and each one's Monthly Cap
7. `user_inputs`, `job_postings`, `settings`: how the owner has set the app up to run (their Provider keys; the models offered with them: each Provider's listing cached for a day, hidden models and the snapshots switch; each step's default model choice; each Provider's Monthly Cap; the First Run Budget; the screening model with its thresholds; and which stages are switched off), which every LLM run reads; `ats_registry`: the known ATSs, which of them the ETL supports, how often Discovery searches each, and which board a URL names; `searches`: the Searches the Screening Rules make
8. `llm_usage`: every LLM call recorded with its tokens and cost, what a month of them used and cost, and working out the costs left unknown
9. `model_prices`: what each model charges, shipped with the app or set by the owner; `waits`: why automatic work waits (a Provider refusing calls because of the account, a Provider's Monthly Cap, the First Run Budget, or a model with no price), and when the next call is tried

Packages on the same line don't import each other. Above them all is the wiring that starts the app: `app` (the API), `worker`, `runtime`, `tables`, and the LLM adapters and model listings in `llm/` (`llm/providers.py` picks them by Provider; each Provider's filtering rules for its listing are in `llm/<provider>_models.py`; OpenAI's and Gemini's schema dialects are in `llm/openai_schema.py` and `llm/gemini_schema.py`, and what each adapter and listing share about connecting in `llm/openai_client.py` and `llm/gemini_client.py`; Google's Decisions API, which Screening and the board check call, and its pacing are in `llm/gemini_decisions.py`). Below them all is what every package may use: `db`, `config`, `prompts`, `llm.interface`, `llm.decisions` (the questions a Decisions call asks and its answers), the task `queue`, `owners`, `frequencies` (how often Discovery searches, and which of several frequencies wins), `months` (the calendar months in UTC that use, costs and caps are counted by), and what routes share (`routing`, `fields`).

- **Coordinating several concepts:** code that does this goes in the highest package involved. It never goes in a lower package reaching up.
- **Shared code:** goes in a module named for a concept, never `utils` or `common`.
- **Exceptions:** a few are allowed, each listed with its reason in the `[tool.importlinter]` contract in `webapp/backend/pyproject.toml`.
  - Any route may return a Job Posting as `posting_view` shows it.
- **Foreign keys:** they name tables by string, so they need no imports. A `relationship()` to a higher package quotes the class name and imports it only under `TYPE_CHECKING`.

`uv run lint-imports` checks the order, and `tests/test_architecture.py` runs that same check.

- **Adding a package:** give it a line in the contract (the check fails until you do), and add its `models.py` to `job_scout/tables.py`. `tables.py` registers every table for SQLAlchemy and Alembic. A package missing from it is invisible to autogenerated migrations.

## License

[MIT](LICENSE)
