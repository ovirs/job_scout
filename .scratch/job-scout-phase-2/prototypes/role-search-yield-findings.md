# Role-search yield check: findings

Prototype for [Role-search yield check: how many live, relevant postings do real searches find, and on which ATS?](https://github.com/ovirs/job_scout/issues/90), part of [Phase 2: automated discovery](https://github.com/ovirs/job_scout/issues/87). Run on 2026-12-11.

- Script: [role_search_yield.py](role_search_yield.py) (throwaway, standard library only).
- Full aggregate output: [role-search-yield-report.md](role-search-yield-report.md).
- Raw search results are not kept here, because Brave's terms allow only transient storage.

## What was run

- **Roles:** "staff software engineer", "senior software engineer", "data engineer", each as a quoted phrase.
- **Locations:** `remote` and `"New York"`. The user wants remote roles, or hybrid and on-site roles in the NYC metro area.
- **Supported hosts:** `boards.greenhouse.io`, `job-boards.greenhouse.io`, `jobs.lever.co`, `jobs.ashbyhq.com`.
- **Unsupported hosts:** Workable, SmartRecruiters, Workday, Jobvite, BambooHR, Recruitee, Rippling, iCIMS.
- **Each of the 6 role and location searches was run as:**
  - one `site: … OR site: …` chain over the supported hosts, on Brave and on Serper, plus Brave with `freshness=pm` and Brave at full depth (10 pages);
  - one chain over the unsupported hosts, on Brave and on Serper;
  - one query per supported host, on Brave and on Serper.
- **Depth:**
  - Brave reads 3 pages of 20; its deep run reads 10.
  - Serper reads up to 6 pages of 10.
  - Serper retries an empty first page twice.
- **Requests spent:** about 114 on Brave (about $0.57, inside the $5 monthly credit) and about 160 on Serper (out of 2,500 free).

Every result URL was parsed into an ATS, a company and a posting id. Each check was made this way:

- **Live:**
  - Supported ATS: the posting id is on the company's board, read from the ATS's public board API.
  - SmartRecruiters: its public posting API.
  - Rippling: the posting embedded in the page.
  - Workable, iCIMS, Jobvite: page status and wording.
  - Workday: Workday's internal JSON endpoint for one posting (`/wday/cxs/<tenant>/<site>/job/<path>`), 8 requests at a time. 35 came back live and 2 closed, but most of the roughly 200 lookups got HTTP 429. Afterwards, single slow requests, and one more than an hour later, still got 429. The burst most likely got this IP throttled for a while. That shows Workday throttles bursts of posting lookups. It does not show whether a polite whole-board read works, which is a different load pattern.
- **Role match:** a regex on the title.
  - Staff: "staff" plus a software-type engineer or developer.
  - Senior: "senior" or "sr" plus a software-type engineer or developer.
  - Data: "data engineer", allowing "platform" or "infrastructure" in between.
  - A "Staff Data Engineer" counts for both staff and data.
- **Relevant:** a live posting whose role matches and whose location is in the NYC metro area or is remote without a non-US region. For unsupported ATS the location was not checked.
- **Board pull:** for every supported company found, the whole board was read and its postings counted, because a found company joins the Watchlist and the Pipeline pulls its whole board.

## Answer

**The yield is easily worth building on.** Searches find hundreds of companies, and the board pull multiplies what the searches return directly.

| | Live postings found by search | Relevant | Companies |
|---|---|---|---|
| Serper, all runs, supported hosts | 662 | 518 | 542 |
| Brave, all runs, supported hosts | 191 | 172 | 395 |
| Both | 743 | 588 | 761 |

**Board pull of the 761 companies:**

- 731 boards are live. Together they hold about 43,500 live postings; the median board has 18 and the 90th percentile 112.
- Postings for the three roles in NYC or US-remote:
  - Loose count: 2,111 postings at 496 companies.
  - Conservative count: 1,709 at 457 companies. It drops three aggregator and staffing boards, counts a remote posting only when its location says US or just "Remote", and counts each title once per company.

**Conservative count by role:**

| Role | Postings | Companies |
|---|---|---|
| Staff | 737 | 232 |
| Senior | 1,010 | 372 |
| Data | 193 | 159 |

**New companies:** there is no Watchlist yet, so every company found is new. Even the 176 companies that both providers found would be new.

## Serper (Google) beats Brave

The rule set in [Which search API can run ATS-narrowed role searches, at what cost, limits and freshness?](https://github.com/ovirs/job_scout/issues/88) was to switch the default to Serper if Google finds many more live postings. It does.

**Brave's index is stale.** Share of posting URLs that are still live, by host:

| Host | Brave | Serper |
|---|---|---|
| `boards.greenhouse.io` (legacy host) | 1% (2 of 144) | 77% |
| `job-boards.greenhouse.io` | 29% | 89% |
| `jobs.lever.co` | 29% | 75% |
| `jobs.ashbyhq.com` | 61% | 96% |

**Serper finds 3.5 times as many live postings** on supported hosts: 662 against 191.

**Brave still adds some companies.** The search finds companies, not postings, so a stale Brave result can still lead to a live board:

| Found by | Companies | With relevant postings on their board | Relevant postings |
|---|---|---|---|
| Brave only | 219 | 84 | 262 |
| Serper only | 366 | 249 | 657 |
| Both | 176 | 161 | 1,079 |

Running Brave as a second source would add about a fifth more relevant companies. Whether that is worth a second provider is for [Where does discovery run, and how does it add companies to the Watchlist?](https://github.com/ovirs/job_scout/issues/92).

## The query shape: one query per host, no `OR` chain, no freshness filter

**`OR` chains lose results on Google.** On Serper, the four-host chain returned 0 to 60 results, while the four single-host queries returned 110 to 219 between them. Live postings found:

| Search | Chain | Union of single-host queries |
|---|---|---|
| staff / remote | 19 | 115 |
| staff / NYC | 16 | 100 |
| senior / remote | 0 | 165 |
| senior / NYC | 38 | 79 |
| data / remote | 43 | 122 |
| data / NYC | 48 | 98 |

The "senior / remote" chain returned nothing on every attempt in the second run, although the same query had returned 10 results once when tested on its own. A single chain is therefore not just shallow but unreliable.

**On Brave, a full-depth chain finds about as many live postings as the single-host queries,** but it gives no reason to prefer chains. Across both providers, 70 results came from hosts outside the chain (Indeed, LinkedIn, Glassdoor, Built In NYC and others).

**Brave's `freshness=pm` hides almost everything.** It returned 2 or 3 results per query and hid all 89 live postings that the same queries found without it, 25 of them published within the last 31 days. The filter works on Brave's `page_age`, and 1,290 of 1,803 ATS results had none. Freshness is not needed anyway: a board pull reads every current posting, and a known company is simply already on the Watchlist.

**Production shape:** one query per role, location and supported host, reading up to about 6 pages. At 6 searches × 4 hosts × 6 pages, a sweep is about 144 Serper requests. That is about 4,300 a month if run daily, or about $4 to $5 a month at $1 per 1,000 after the free 2,500. Run weekly, the free credits last about four months.

## Which ATS hosts dominate

Distinct companies in the main runs, both providers, deduplicated:

| ATS | Companies | Live postings found | Note |
|---|---|---|---|
| Greenhouse | 115 | 93 | Supported. Most live postings are on `job-boards.greenhouse.io`; the legacy host still matters on Google (77% live). |
| Ashby | 107 | 109 | Supported. The most live and relevant postings found by search. |
| Lever | 28 | 22 | Supported. A distant third. |
| Workday | 82 | 21 (about 97 unknown) | The largest unsupported ATS. Its liveness could not be measured, because a burst of lookups got throttled (HTTP 429). |
| iCIMS | 22 | 21 | |
| Workable | 14 | 10 | |
| Rippling | 7 | 11 | |
| SmartRecruiters | 6 | 15 | |
| Jobvite | 2 | 0 | |
| BambooHR, Recruitee | 0 | 0 | |

**On board pull, the supported ATS hold:**

| ATS | Boards | Relevant postings (loose count) |
|---|---|---|
| Greenhouse | 347 | 931 |
| Ashby | 275 | 863 |
| Lever | 123 | 317 |

**Supported against unsupported:** Greenhouse and Ashby dominate. About 250 companies were found on supported ATS in the main runs, against about 135 on unsupported ones, which would become Leads. Workday makes up most of the unsupported ones.

## Noise discovery has to handle

- **Aggregators and staffing firms appear as companies:**
  - Jobgether on Lever has 4,176 postings, reposted from other companies.
  - CGS Federal has 1,431.
  - Blue Light Consulting has 1,054, posting one copy of each job per Latin American city, all marked remote.
- **Huge boards bring volume without matches:** Anduril has 2,643 postings with 2 relevant, Accenture Federal Services 676 with 0, Cloudflare 550 with 0.
- **Screening volume:**
  - The first pull of these boards is about 43,500 postings. Screening research assumed "a few thousand postings a day".
  - gemini-decision-1's free tier allows 10,000 requests a day, so the first pull takes 4 to 5 days on the free tier, or one day on Tier 1.
  - The cost stays small: at an assumed 150 tokens a posting, about 6.5 million tokens, roughly $0.65.

## Limits of this check

- **Relevance is a regex on titles and location strings, not the real Screening:**
  - It misses titles like "Staff Site Reliability Engineer".
  - It lets through some odd senior titles, such as "Senior Design Systems Engineer".
  - It over-counts staffing boards; the conservative figures above correct for that.
- **Liveness on Workable, iCIMS and Jobvite comes from page heuristics.** Workday liveness is mostly unknown, because of throttling.
- **One run on one day:** search results change from day to day, and Serper sometimes returns an empty first page.
- **Exa was not tested** (no key).
