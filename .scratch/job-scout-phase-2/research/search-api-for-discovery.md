# Which search API can run ATS-narrowed role searches?

Research for [Which search API can run ATS-narrowed role searches, at what cost, limits and freshness?](https://github.com/ovirs/job_scout/issues/88), part of [Phase 2: automated discovery](https://github.com/ovirs/job_scout/issues/87). Researched 2026-12-10.

Each claim is tagged with where it comes from:

- **[docs]**: the provider's own documentation, pricing page, terms or blog (see Sources).
- **[press]**: a secondary report, used only where no primary source was found.
- **[inference]**: my own reading of the evidence, not stated by the provider.

Nothing here was tested live: every option needs an account and an API key. Measuring which provider actually finds ATS postings belongs to [Role-search yield check](https://github.com/ovirs/job_scout/issues/90).

## The query shape

A typical query is `"data engineer" site:jobs.ashbyhq.com OR site:boards.greenhouse.io OR site:jobs.lever.co`, plus runs over unsupported hosts (`apply.workable.com`, `jobs.smartrecruiters.com`, `*.recruitee.com`, `*.myworkdayjobs.com`). Volume is tens of queries a day: about 1,000 requests a month at one page each, about 3,000 if each query reads three pages. [inference]

Two kinds of API can do this:

1. **Keyword engines with operators** (Google via Custom Search or a SERP API, and Brave). `site:` and `OR` go in the query string.
2. **AI search APIs** (Exa, Tavily). They take no operators, but they take a list of domains as a parameter, which does the same job more cleanly.

## Summary

| | Available to a new customer | `site:` + `OR` over several hosts | Results per request / max depth | Recency filter | Price at ~1k–3k requests/month | Rate limit | Storing results | Official Python client |
|---|---|---|---|---|---|---|---|---|
| **Google Custom Search JSON API** | **No**: closed to new customers; shuts down 2027-01-01 | Yes (Google syntax), plus `siteSearch`/`orTerms` params | 10 / 100 total | `dateRestrict` (`d7`, `w1`, …) | Moot | Moot | Moot | `google-api-python-client` (moot) |
| **Google Agent Search (ex Vertex AI Search), basic website search** | Yes (Google Cloud project, billing) | Site list in the data store (Google suggests it for up to 50 domains); `siteSearch` filter; `AND`/`OR` documented for other data types | 10 default, 25 max per page | **None** for basic website search | Enterprise edition $4 / 1k; 10,000 free trial queries a month | Not checked | Not checked | `google-cloud-discoveryengine` [inference] |
| **Brave Search API** | Yes (card required) | **Yes, documented**: `site:` and uppercase `OR`, with an example of two `site:` joined by `OR`; operators "experimental" | 20 / 200 (`offset` max 9) | `freshness`: `pd`, `pw`, `pm`, `py` or a date range | $5 / 1k with $5 free credit a month: **about $0 to $10 a month** | 50 queries/s | **Only transient storage**; storing needs a custom plan | None (plain HTTP) |
| **SerpApi (Google engine)** | Yes | Yes (Google syntax; `site:` listed) | Google now returns about 10 per page; `start` to page | `tbs` (Google's `qdr:` values) | Free 250/month; Starter $25 for 1k; Developer $75 for 5k | Free 50/h; Starter 200/h | No storage ban found in terms | `serpapi` (official) |
| **Serper.dev (Google)** | Yes, 2,500 free queries, no card | Yes (Google syntax) [inference] | About 10 per page [inference] | Google `tbs` [inference, not documented] | $50 for 50k ($1 / 1k), credits last 6 months | 50 queries/s | No storage clause; B2B-only service | None |
| **Exa** | Yes, $10 free credit a month | No operators; `includeDomains` (up to 1,200, path prefixes and `*.` subdomains) | Up to 100 per search | `startPublishedDate` / `endPublishedDate` | $7 / 1k (auto, ≤10 results); free credit covers ~1,400 a month | Not stated below Growth (50 QPS) | Not checked | `exa-py` (official) |
| **Tavily** | Yes, 1,000 free credits a month | No operators; `include_domains` (up to 300) | Up to 20 | `time_range` (day/week/month/year), `start_date`/`end_date` | 1 credit per basic search; free tier covers ~1,000 a month; $0.008/credit after | Not stated (429 with Retry-After) | Not checked | `tavily-python` (`from tavily import TavilyClient`) |
| **Bing Web Search API** | **No**: retired 2025-08-11 | n/a | n/a | n/a | n/a | n/a | n/a | n/a |

## Google Programmable Search Engine / Custom Search JSON API

- **Closed to new customers.** "The Custom Search JSON API is closed to new customers." [docs: Custom Search JSON API overview]
- **Shutdown.** "Existing Custom Search JSON API customers have until January 1, 2027 to transition to an alternative solution." [docs: overview] The January 20, 2026 blog post says the same, and adds that since that day "all new engines must be configured to use the 'Sites to search' feature" (at most 50 domains); "Search the entire web" survives only on existing engines until 2027-01-01. For Custom Search JSON API users, "Vertex AI Search is a favorable alternative for up to 50 domains", and full web search is a "contact us" product. [docs: PSE blog, 2026-01-20]
- Parameters for reference: `num` 1–10, at most 100 results in total (`start + num` > 100 is an error), `dateRestrict` `d[n]`/`w[n]`/`m[n]`/`y[n]`, `siteSearch`, `orTerms`. $5 per 1,000 after 100 free a day, up to 10k a day. [docs: cse.list reference, overview]
- **Verdict: not usable.** A new customer cannot get a key, and the API ends three weeks from today.

## Google Agent Search (formerly Vertex AI Search), basic website search

This is Google's named successor for site-restricted search. The pricing page is now titled "Agent Search pricing". [docs: pricing]

- **Sites you do not own are allowed** in basic website search. Google recommends turning advanced indexing off if "you don't own the domains that you specify", and the `searchLite` method (API key) "can only be used to search public websites". [docs: migrate from CSE; get search results] Domain verification is needed only for advanced indexing. [docs: advanced features]
- **Results:** page size default 10, max 25 for basic indexing. No total cap is documented. [docs: get search results]
- **Recency: none.** Basic website search filters are `cr`, `highRange`, `lowRange`, `fileType`, `lr`, `rights`, `siteSearch`. Date filters (for example `dateModified`) need advanced indexing, which needs domain verification, so they are out of reach for ATS hosts. [docs: filter website search; inference]
- **Price:** website search needs the Enterprise edition, $4.00 per 1,000 queries; "10,000 queries per account, per month at no cost" as a free trial. [docs: pricing] The page does not say whether that trial allowance lasts indefinitely. [inference]
- **Setup cost:** a Google Cloud project, a data store with the ATS hosts as URL patterns, an app, billing. "For basic website search, you can connect only one data store to an app." [docs: website search checklist]
- **Verdict:** possible, but no recency filter, Google Cloud setup, and Google has renamed and reshaped this product twice in a year. Not recommended as the primary choice. [inference]

## Brave Search API

- **Available:** self-serve, prepaid credits. The page asks for a credit card "to deter abuse". [docs: brave.com/search/api]
- **Operators:** `site:` "Returns web pages from only a specific website or domain"; `OR` "Returns web pages meeting any of the conditions"; operators "must be written in uppercase". The docs' own example joins two hosts: `electric vehicles site:reuters.com OR site:bloomberg.com 2025`. Caveat: "Search operators are experimental and in the early stages of development. Not all queries may return results when operators are used, especially with very restrictive combinations." Parentheses are not documented. [docs: search operators]
- **Results:** `count` max 20 (may return fewer); `offset` is a zero-based **page** index, max 9, so at most 200 results per query. [docs: web search query parameters]
- **Recency:** `freshness` = `pd` (24 h), `pw` (7 days), `pm` (31 days), `py` (year), or `YYYY-MM-DDtoYYYY-MM-DD`. [docs: query parameters]
- **Price:** Search plan $5 per 1,000 requests, "$5 in free credits every month", no subscription. The headline "Up to $20 in free calls every month" is not explained on the page; the per-plan figure is $5. [docs: pricing] At 1,000 requests a month the cost is about $0; at 3,000 about $10. [inference]
- **Rate limit:** 50 queries per second on the Search plan. [docs: pricing]
- **Terms (last updated 1 Sep 2026):** the customer may not "store, cache, or create a database of Search Results, in whole or in part, other than transient storage required for operation of Customer Applications"; may not use results to "train, … or otherwise improve artificial intelligence models"; may not "circumvent or bypass rate limits … including by creating multiple accounts". Attribution ("POWERED BY BRAVE") is optional ("may provide"). Storage rights are sold only on a custom plan. [docs: terms of service; pricing FAQ]
- **Python client:** none official; the docs use `requests`. [docs: pricing page examples]
- **Index:** Brave runs its own independent index, so coverage of ATS job pages may differ from Google's. Nothing published says how fully it covers `jobs.ashbyhq.com` and similar hosts. [inference]

## SerpApi (Google engine)

- **Available:** yes. Free plan 250 searches/month at 50/hour; Starter $25 for 1,000 (200/hour); Developer $75 for 5,000 (1,000/hour). Only successful searches count; "Cached searches are free"; the cache lasts 1 hour (`no_cache` bypasses it). [docs: pricing; Google Search API]
- **Operators:** `q` accepts "anything that you would use in a regular Google search", with `site:` named. [docs: Google Search API] `OR` is Google syntax. [inference]
- **Results per request:** Google stopped honouring `num=100` in September 2025; SerpApi says "more often than not, you'll get 10 organic_results despite attempting to get 100". Deeper results need more pages, and each page is a billed search. [docs: SerpApi blog, 2025-09-16]
- **Recency:** `tbs` carries Google's advanced parameters, including date ranges. [docs: Google Search API]
- **Terms:** search data is kept 31 days (or none with ZeroTrace on higher plans); no clause found that limits what the customer stores. "U.S. Legal Shield" only from Production ($150) up. [docs: legal; pricing]
- **Legal risk:** Google sued SerpApi in December 2025 for circumventing SearchGuard. [docs: Google blog] Reports say the main DMCA claims were dismissed in July 2026 with leave to amend, and the case is still going. [press]
- **Python client:** `serpapi` (`pip install serpapi`), "maintained by SerpApi". [docs: GitHub serpapi-python]
- **Verdict:** easy and Google-quality, but at three pages per query the free tier runs out within days and the cost is $25–75 a month. [inference]

## Serper.dev (Google)

- **Available:** "2,500 free queries", "No credit card required". Paid: Starter $50 for 50k credits ($1.00 / 1k), 50 queries/s; credits valid 6 months. [docs: serper.dev]
- **Operators, results, recency:** Serper returns Google results, so `site:`/`OR` and Google's `tbs=qdr:` should work, and pages should hold about 10 results since September 2025. Serper has no public parameter reference to confirm this. [inference]
- **Terms (2024-05-29):** "a business-to-business service"; no clause on storing results; one account per person; no circumventing key limits. [docs: terms]
- **Python client:** none official. [inference]
- **Verdict:** the cheapest Google results by far (the free 2,500 cover 1–2 months at this volume, then $50 lasts about 6 months). It has the same Google-scraping legal exposure as SerpApi, less documentation, and no legal shield. [inference]

## Exa

- **Available:** Starter gives "$10 in credits" on signup, reset to $10 on the first of each month, no card needed. [docs: pricing]
- **Domain narrowing:** no operators. Exa recommends `includeDomains` "instead of adding a `site:` operator". It takes up to 1,200 entries: hostnames, hostname plus path prefix, or `*.example.com`. That covers `*.recruitee.com` and `*.myworkdayjobs.com` cleanly. [docs: search reference]
- **Results:** `numResults` default 10, public max 100. [docs: search reference]
- **Recency:** `startPublishedDate`/`endPublishedDate` (publish date); crawl-date filters are deprecated and ignored. [docs: search reference]
- **Price:** `auto`/`fast` $7 per 1k requests up to 10 results, +$1 per 1k results above 10; `lite` $4 per 1k. [docs: pricing] At about 1,000 requests a month with 10 results each the free credit nearly covers it. [inference]
- **Python client:** `exa-py`. [docs]
- **Caveat:** semantic search, not keyword search. Whether it finds exact role titles as reliably as a keyword engine is unknown until it is tested. [inference]

## Tavily

- 1 credit per basic search, 2 per advanced; 1,000 free credits a month; $0.008 per credit after that, or $30/month for 4,000. [docs: API credits]
- `max_results` 0–20; `include_domains` up to 300; `time_range` day/week/month/year; `start_date`/`end_date`. Operators and rate limits are not documented (a 429 can carry `Retry-After`). [docs: search endpoint]
- Python: `from tavily import TavilyClient` (`tavily-python`). [docs]
- **Verdict:** built to feed LLM agents; a workable fallback, but 20 results max and no documented operators. [inference]

## Bing

Retired on 2025-08-11; Microsoft points to "Grounding with Bing Search" inside Azure AI Agents, which does not return raw results to the developer. Not an option. [docs: Microsoft lifecycle notice; press]

## Recommendation

**Use the Brave Search API, behind a small search-provider interface, and have the yield check also run the same queries through Serper (Google) to compare coverage.**

Reasons:

1. **It is official and documents exactly our query shape.** `site:` with `OR` across hosts is in Brave's own docs, with an example of two `site:` joined by `OR`. Google's own API is closed and shuts down on 2027-01-01. Its successor has no recency filter for sites you don't own.
2. **Recency filter.** `freshness=pw` or `pm` fits a daily or weekly discovery run.
3. **Depth and cost.** 20 results a page, 200 per query; at about 1,000–3,000 requests a month it costs $0–10, with no subscription.
4. **No scraping risk.** Brave serves its own index under its own terms. SerpApi and Serper resell scraped Google results, and Google is suing SerpApi.

Risks and how to handle them:

- **Coverage is unknown.** Brave's index may hold fewer ATS postings than Google's. The yield check should run identical queries on Brave and Serper (2,500 free queries, no card), and Exa if convenient (its `includeDomains` with `*.` patterns is the cleanest fit for Workday and Recruitee). If Google finds many more live postings, switch the default to Serper: about $50 every six months.
- **Operators are "experimental".** Long `OR` chains may return nothing. Run one query per ATS host group (supported hosts; unsupported hosts) rather than one giant query, and test this in the yield check.
- **Terms ban storing Search Results beyond transient use.** Discovery should keep only what it derives: the company's board token, which Search found it, and the posting URL that is then fetched from the ATS itself. It should not keep Brave's titles and snippets as a database. This bears on how Leads are stored (see Implications).

## Implications for other tickets

- **[Role-search yield check](https://github.com/ovirs/job_scout/issues/90):** it needs a Brave key (card required, $5 free a month) and a Serper key (free, no card) and should compare them. It should also test whether long `site: … OR site: …` chains work on Brave, and whether `freshness` hides live postings that were first indexed long ago.
- **[How are Leads shown and handled?](https://github.com/ovirs/job_scout/issues/94):** Brave's terms forbid keeping search titles and snippets as a database. A Lead should store the posting URL and what the app itself reads from that page or derives (company, ATS host), not the search snippet. Serper has no such clause.
- **[Where does discovery run, and how does it add companies to the Watchlist?](https://github.com/ovirs/job_scout/issues/92):** a search API key becomes a new secret in the ETL's configuration. Hide the provider behind one interface so it can be switched to Serper or Exa without touching discovery.

## Open / not established

- How well each index covers ATS hosts: unmeasured (yield check).
- Serper's parameters (`num`, `page`, `tbs`): no public reference; inferred from it returning Google results.
- Whether Agent Search's 10,000 free queries a month are a lasting allowance or a time-limited trial.
- Exa's and Tavily's terms on storing results: not read.
- The current state of Google's lawsuit against SerpApi after November 2026.

## Sources

- Google Custom Search JSON API overview: https://developers.google.com/custom-search/v1/overview
- Google Custom Search `cse.list` reference: https://developers.google.com/custom-search/v1/reference/rest/v1/cse/list
- Programmable Search Engine blog, "Updates to our Web Search Products & Programmable Search Engine Capabilities" (2026-01-20): https://programmablesearchengine.googleblog.com/2026/01/updates-to-our-web-search-products.html
- Google Agent Search pricing: https://cloud.google.com/generative-ai-app-builder/pricing
- Agent Search, advanced website indexing: https://docs.cloud.google.com/generative-ai-app-builder/docs/about-advanced-features
- Agent Search, migrate from Custom Search: https://docs.cloud.google.com/generative-ai-app-builder/docs/migrate-from-cse
- Agent Search, get search results (page size, `searchLite`): https://docs.cloud.google.com/generative-ai-app-builder/docs/preview-search-results
- Agent Search, filter website search: https://docs.cloud.google.com/generative-ai-app-builder/docs/filter-website-search
- Agent Search, website search checklist: https://docs.cloud.google.com/generative-ai-app-builder/docs/website-search-checklist
- Brave Search API pricing and FAQ: https://brave.com/search/api/
- Brave web search query parameters: https://api-dashboard.search.brave.com/app/documentation/web-search/query
- Brave search operators: https://api-dashboard.search.brave.com/documentation/resources/search-operators
- Brave Search API terms of service (1 Sep 2026): https://api-dashboard.search.brave.com/terms-of-service
- SerpApi pricing: https://serpapi.com/pricing
- SerpApi Google Search API: https://serpapi.com/search-api
- SerpApi blog, "Google experiments with restricting results per page" (2025-09-16): https://serpapi.com/blog/google-experiments-with-restricting-results-per-page/
- SerpApi legal (terms, privacy; 2026-08-27): https://serpapi.com/legal
- SerpApi Python library: https://github.com/serpapi/serpapi-python
- Google, "Why we're taking legal action against SerpApi's unlawful scraping": https://blog.google/technology/safety-security/serpapi-lawsuit/
- Search Engine Land, "Google loses key DMCA claims against SerpApi" [press]: https://searchengineland.com/google-loses-key-dmca-claims-against-serpapi-in-scraping-lawsuit-483185
- Serper.dev home and pricing: https://serper.dev/
- Serper.dev terms: https://serper.dev/terms
- Exa pricing: https://exa.ai/pricing
- Exa search reference: https://docs.exa.ai/reference/search
- Tavily API credits: https://docs.tavily.com/documentation/api-credits
- Tavily search endpoint: https://docs.tavily.com/documentation/api-reference/endpoint/search
- Microsoft, Bing Search API retirement: https://learn.microsoft.com/en-us/lifecycle/announcements/bing-search-api-retirement
