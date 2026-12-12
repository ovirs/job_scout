# Workday board read check: findings

Prototype for [Workday board read check: can a polite script read whole Workday boards, at what request cost, without throttling?](https://github.com/ovirs/job_scout/issues/100), part of [Phase 2: automated discovery](https://github.com/ovirs/job_scout/issues/87). Run on 2026-12-11, from the home network, about four to five hours after the burst in [Role-search yield check](https://github.com/ovirs/job_scout/issues/90).

- Script: [workday_board_read.py](workday_board_read.py) (throwaway, standard library only).
- Boards: the 89 Workday boards that the yield check's searches found. The 64 on the `wd1` and `wd5` clusters could not be read (see below). The 23 boards on other clusters were surveyed, and 5 were read in full.
- Pace: one request at a time, 2 seconds apart, no retries, an honest User-Agent. The first 429 on a cluster stopped every later request to that cluster.
- About 290 requests in all.

## Answer

**A polite script can read whole Workday job lists, but not reliably through Workday's description endpoint, and Cloudflare now sits in front of most of Workday.**

- **Job lists work:**
  - 258 paged list requests, 0.4 s each.
  - 2 got HTTP 429, both on a board's first contact; one cleared a minute later.
  - Whole boards of 39, 130, 451, 2,000 and 2,082 postings read cleanly.
- **The `cxs` description endpoint does not:**
  - On the three clusters behind Cloudflare that were tested, it returned 429 within the first one to five requests, at the same 2 s pace.
  - These 429s came back in about 50 ms and carried no challenge header, so they come from an edge rate limit.
  - On the two clusters without Cloudflare, every description request worked.
- **The public job page is a working description source.**
  - The posting's HTML page (`/en-US/<site>/job/...`) loaded normally on a cluster that had just returned 429 for the `cxs` description.
  - It carries a schema.org `JobPosting` in JSON-LD: title, absolute `datePosted`, `employmentType`, location and the full description. It exists for Google for Jobs, so it is the most stable surface Workday offers.
- **A burst has lasting consequences.** Five hours after the yield check's burst of about 200 description lookups, `wd1` and `wd5` still answer every request from this IP, HTML pages included, with a Cloudflare challenge (`429`, `cf-mitigated: challenge`). Those two clusters hold 64 of the 89 Workday boards found. An adapter bug that bursts could lock the home server out of most of Workday for hours or longer.

Whether the `cxs` description limit is general or a lingering penalty on this IP from the burst cannot be told apart from this network.

## Clusters and Cloudflare

The cluster is the `wdN` part of `<tenant>.wdN.myworkdayjobs.com`. Each cluster was checked with one request to a nonexistent tenant:

| Cluster | Front | This IP |
|---|---|---|
| wd1, wd5 | Cloudflare | Challenged on everything |
| wd3, wd103, wd501, wd503, wd504, wd115 | Cloudflare | Lists pass; `cxs` descriptions get 429 (wd3: one board challenged) |
| wd10, wd12, wd105, wd108 | Workday's own (`server: WebServer`) | Everything passes |

Workday appears to be moving clusters behind Cloudflare. An adapter should assume every cluster will be.

## Request cost

The job list returns at most 20 postings per request. A board read costs `ceil(total / 20)` requests.

| Board | Size | List requests | Time at 2 s pace |
|---|---|---|---|
| Chatham Financial (small) | 39 | 2 | 5 s |
| OPENLANE | 130 | 7 | 15 s |
| Southland Industries (medium) | 451 | 23 | 50 s |
| Tapestry | 2,000 shown, about 2,287 held | 100 | 4 min |
| Capital One (large) | 2,082 | 105 | 4 min |

**Survey of 19 reachable boards with postings:**

- The median board holds 80 postings: 4 list requests.
- Together they hold about 7,250 postings, or 372 list requests.
- The three largest boards (Capital One, Tapestry, Salesforce) take 294 of those requests.
- Scaled to the 82 Workday companies the searches found, a daily read is about 1,600 list requests, roughly an hour if run strictly one at a time at 2 s. Reading different clusters in parallel, or reading large boards less often, would shorten it.

**Descriptions** add one request per posting, so they must be limited to postings that pass title screening (see below). The yield check found about 4% of board postings relevant, so descriptions would add a few requests per board.

## What the job list carries

Each list row has:

- `title`
- `externalPath`: the posting's URL path, which works as its id.
- `locationsText`
- `postedOn`
- `bulletFields`: usually the requisition id.
- On some boards, `timeType`.

| | Capital One | Chatham | OPENLANE | Southland | Tapestry |
|---|---|---|---|---|---|
| `locationsText` is only "N Locations" | 67% | 33% | 31% | 6% | 0% |

- **Title: always present.** Title screening needs nothing more than the list.
- **Location: often missing.**
  - A third of postings on mid-sized boards, and two thirds at Capital One, show only "N Locations".
  - The facets list the board's locations with counts, but facet ids and names differ per board ("USA - Remote", "Remote - NY", "New York City").
- **Workplace type: no field** in the list or in the description call. It shows up only inside location names ("USA - Remote"), and on some boards as a `remoteType` facet (Tapestry: 102 postings).
- **Posted date: relative only.**
  - Values run "Posted Today", "Posted 3 Days Ago", "Posted 30+ Days Ago".
  - The description call and the JSON-LD give an absolute date (`startDate`, `datePosted`).

**The ticket's question is whether the list is enough for Screening, so descriptions are fetched only for screened-in postings.** For titles, yes. For location, no.

### Constraint for a Workday adapter: two passes, with the webapp deciding

Screening runs in the webapp, and the ETL holds no user criteria ([ADR 0002](https://github.com/ovirs/job_scout/blob/main/docs/adr/0002-every-job-posting-is-stored-screening-only-gates-extraction.md)). Only the ETL fetches from outside ([Where does discovery run, and how does it add companies to the Watchlist?](https://github.com/ovirs/job_scout/issues/92)). So the ETL cannot screen titles itself to decide which descriptions to fetch. Chosen by the user on 2026-12-12:

1. The ETL reads the Workday list and sends its rows to the webapp as postings without descriptions: title, plus location where the row has one.
2. The webapp stores them and screens their titles, as for any posting.
3. A later ETL task asks the webapp, through a new contract endpoint, which postings it wants descriptions for. It fetches those job pages (their JSON-LD) and sends the descriptions in.
4. The webapp screens location and sends screened-in postings on to extraction.

**Why:** this keeps the ETL free of criteria and the webapp free of outside fetches. A loosened Screening Rule needs no special handling: newly screened-in postings simply appear in the "wants descriptions" list.

**Cost:** one more contract endpoint, and a "description pending" posting state that only Workday uses, since Greenhouse, Ashby and Lever return descriptions in the list.

**Rejected:**

- The ETL fetching every job page. A first read of 82 companies is about 30,000 pages, around 17 hours at the safe pace, and that much exposure to Cloudflare is exactly what locked this IP out.
- The webapp fetching job pages. Only the ETL fetches from outside.

**Never call** the `cxs` description endpoint, and stop a cluster on its first 429.

## Paging quirks an adapter must handle

- **`total` is only reliable on the first page.** Later pages on some boards report `total: 0`.
- **Some boards cap the list at 2,000.** Tapestry's facet counts add up to about 2,287, but the list stops at 2,000. Capital One returned all 2,082, so the cap varies by board. When `total` is 2,000, page per facet value (country or department) instead.
- **Rows can be empty.** One Capital One row had only `bulletFields`, with no title or path.
- **The sitemap is no shortcut.** `robots.txt` publishes a sitemap per site, but Salesforce's lists only 100 of its 1,463 postings, with no dates.

## Terms of use

- **No Workday terms that cover career-site visitors could be found:**
  - Workday's Website Terms of Use page returns 404.
  - Its legal index redirects in a loop.
  - Its privacy statement covers workday.com, and for an employer's Workday site defers to the employer's contract with Workday.
- **`robots.txt` allows automated reading.** On `myworkdayjobs.com` it allows every career-site path for all user agents and disallows only `/refreshFacet/`; `/wday/cxs/` is not disallowed.
- **The `cxs` endpoints are still undocumented,** an internal API that can change without notice. The JSON-LD on job pages is the documented, search-engine-facing surface.

## Limits of this check

- **One network, and a penalised one.** The `cxs` description limit and the `wd1`/`wd5` challenge may both be the lingering effect of the earlier burst. A rerun from a clean network (a phone hotspot, say) would tell a general limit apart from a penalty.
- **Few boards read in full:** 5, and none on `wd1` or `wd5`, where most Workday companies are.
- **Only one HTML job page was fetched,** so a sustained read of job pages is untested.
