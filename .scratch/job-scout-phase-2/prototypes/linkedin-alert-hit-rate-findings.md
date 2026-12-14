# LinkedIn alert hit-rate check: findings

Prototype for [LinkedIn alert hit-rate check: how many companies in past alert emails are on a supported board, and does role search already find them?](https://github.com/ovirs/job_scout/issues/101), part of [Phase 2: automated discovery](https://github.com/ovirs/job_scout/issues/87). Run on 2026-12-13.

- Script: [linkedin_alert_hit_rate.py](linkedin_alert_hit_rate.py) (throwaway, standard library only).
- Aggregate output: [linkedin-alert-hit-rate-report.md](linkedin-alert-hit-rate-report.md).
- The emails, search results and per-company table stay in the git-ignored `linkedin-alert-data/`.

## What was run

- **Input:** 496 LinkedIn job-alert emails from 2026-09-03 to 2026-12-11, exported by Google Takeout as one mbox. Alert queries: staff software engineer, senior software engineer, data engineer, data architect, senior data architect and lead data architect, all in the NYC metro area.
- **Parse:** the text/plain part of each email, giving title, company and location per job. That produced 1,188 distinct jobs (by LinkedIn job id) at 581 company names. Two pairs of names were the same company spelled two ways.
- **Resolve:** no linkedin.com page was fetched. Each company was resolved in up to three steps:
  1. One Serper search: `"<company>" "<an alert title>" -site:linkedin.com`.
  2. If that found no supported board, probes of the company's name as a slug on the Greenhouse, Ashby and Lever board APIs.
  3. Otherwise, the first other-ATS URL in the search results.
  
  A supported board counts as **confirmed** if one of the company's alert titles is on it, or its Greenhouse board name matches the company. Three false matches were fixed by hand: Hinge (resolved to Hinge Health), LinkedIn (resolved to a Lever board), and "Confidential". About 640 Serper requests in all.
- **Role search:** the 766 supported boards that the [Role-search yield check](https://github.com/ovirs/job_scout/issues/90) found on 2026-12-11.
- **Relevant:** the same title and location rules as the role-search yield check (staff or senior SWE, data engineer; NYC metro or US-remote).

## Answer

**704 of the 1,188 alert jobs are relevant, at 348 companies.** Another 157 jobs at 108 companies are architect titles, which role search never searched.

Of the 348 companies with a relevant alert job:

| Where the company's jobs are | Companies |
|---|---|
| Greenhouse, Ashby or Lever, confirmed | 168 (48%) |
| A board under their name, not confirmed | 21 |
| Another ATS (22 on Workday) | 36 |
| Not found: own careers site, large enterprise, staffing firm, or only on job boards | 123 |

**Role search already finds most of the supported ones.** The 168 confirmed companies have 167 distinct boards:

- 99 (59%) were in the one-day role search.
- 68 were missed. 49 of those hold relevant postings now: 198 postings in total.
- The missed boards are small, with a median of 19 postings. These are the small or unfamiliar companies the user's interviews came from.

**The misses come from how narrow and shallow the search was, not from what Google can see.** For the 58 missed boards (across all alert companies) that hold relevant postings now, a `site:<board> engineer` search found:

- an engineering posting indexed on 55;
- a title in the target roles indexed on 42;
- nothing on 3.

The one-day run used 3 role phrases and 2 location phrases, at up to 60 results per query. More variants and daily runs would reach most of these boards.

**What alerts add that role search cannot** is mostly companies the app cannot pull: the 123 unresolved companies and the 36 on other ATS. At best, they become Leads.

## Not yet weighed: LinkedIn's own pre-screening

This check counts companies and boards. It does not measure how well each source fits the user.

- LinkedIn pre-screens alerts against the user's profile. For example, it rarely sends front-end-heavy Staff Software Engineer roles.
- A board pull brings every posting on a board, and a Focus is meant to close that gap. How well Focus works has not been measured.
- If the board pull's Evaluation volume turns out too expensive (up to about 2,500 postings to evaluate), alerts may come back. They would be a pre-screened source that turns each alert job into a Job Posting or a Lead directly, without adding the company to the Watchlist.

That decision was deferred on the map. It was not settled here.

## Limits

- **Timing:** role search is one day (2026-12-11), while the alerts span three months. Some misses are only timing: a posting closed before the search ran.
- **Relevance** is a regex on titles and locations, not the real Screening.
- **Matching:** "confirmed" leans on title similarity at 0.85 or higher, or a matching Greenhouse board name. Slug-only matches were not counted.
- **Unresolved** mixes truly unreachable companies with ones whose careers site the search did not surface.
- **Recruiter messages and LinkedIn search,** the other routes that led to interviews, are not measured.
