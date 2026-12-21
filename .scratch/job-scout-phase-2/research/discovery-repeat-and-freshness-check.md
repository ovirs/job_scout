# Discovery repeat and freshness check: findings

Run on 2026-12-20 for the cost controls planning session. It follows the [role-search yield check](https://github.com/ovirs/job_scout/issues/90) of 2026-12-11. Raw search results are not kept here.

## What was run

- **Boards:** the 766 Greenhouse, Ashby and Lever boards from the yield check, read again through their public APIs (742 answered).
- **Searches:** the yield check's 24 single-host Serper queries (3 titles × 2 location words × 4 hosts), once as before and once with Google's past-week filter (`tbs=qdr:w`). 143 Serper requests in all.
- **Matching** means an open posting that fits the yield check's title and location patterns. This is not the real Screening. 47 boards already labelled as Aggregators, consultancies or similar are left out; companies found for the first time on 20 December were not checked for that.

## Ongoing volume on companies already known

- 1,767 matching postings are open, at 453 companies.
- 316 of them were published in the last 30 days. 94 appeared between 12 and 20 December. Both point to about 350 a month.
- It misses postings that opened and closed in between, and all Workday postings. December may be a slow month.

## What repeating the searches found, 9 days later

| | Requests kept | Matching companies | Matching, on none of the 766 boards | Of those, with a match published in the last 9 days |
|---|---|---|---|---|
| Past-week filter | 53 | 119 | 75 | 44 |
| No filter | 83 | 321 | 57 | 12 |

- The two runs share only 9 of the new companies. Together they found 123, with 343 matching postings.
- **Discovery does not dry up after one full run.** Most of the new companies in the unfiltered run (43 of 57) have only matches older than 9 days, so the first run missed them. Search results change from day to day.
- **The past-week filter works on Serper** and finds about twice as many new companies per request (1.4 against 0.7).
- This is one repeat on one day. How the yield changes over later repeats is not measured.

## Serper changed since 11 December

- **Redirect links.** 751 of the 1,064 results carried a `https://www.google.com/goto?url=…` link instead of the posting's own URL. On 11 December none did. Serper still gives the real URL for the first few results of a page.
  - Each of the 46 redirects followed answered with a 302 to the real URL.
  - For 710 of the 751, the `displayedLink` field shows the company's board name, but not the posting id.
  - Other Serper users report the same since October 2026, and that it has come and gone. They also mention a `/resolve` endpoint, not tested here.
- **Fewer results.** No query returned more than 37 results (4 pages). On 11 December they reached 60 (6 pages).
