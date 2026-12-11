# Role-search yield check: raw report

Search requests spent this run (0 = all from cache): {'brave': 20, 'serper': 122, 'serper_empty_retry': 3}

## Per search

Postings = distinct posting URLs; live = still on the ATS; role = live and title matches the role; relevant = role and (NYC metro or US-eligible remote; unsupported ATS: location not checked).

| role | loc | hosts | provider | variant | returned | postings | live | role | relevant | companies | liveness unknown |
|---|---|---|---|---|---|---|---|---|---|---|---|
| staff | remote | supported | brave | all | 60 | 38 | 20 | 19 | 19 | 25 | 0 |
| staff | remote | supported | brave | pm | 2 | 1 | 0 | 0 | 0 | 2 | 0 |
| staff | remote | supported | serper | all | 20 | 20 | 19 | 19 | 19 | 17 | 0 |
| staff | remote | unsupported | brave | all | 60 | 20 | 6 | 6 | 6 | 18 | 10 |
| staff | remote | unsupported | serper | all | 20 | 13 | 8 | 8 | 8 | 11 | 5 |
| staff | remote | supported | brave | deep | 120 | 52 | 29 | 28 | 26 | 42 | 0 |
| staff | nyc | supported | brave | all | 60 | 41 | 23 | 23 | 23 | 29 | 0 |
| staff | nyc | supported | brave | pm | 3 | 2 | 1 | 0 | 0 | 3 | 0 |
| staff | nyc | supported | serper | all | 20 | 17 | 16 | 16 | 16 | 17 | 0 |
| staff | nyc | unsupported | brave | all | 60 | 20 | 4 | 3 | 3 | 13 | 11 |
| staff | nyc | unsupported | serper | all | 26 | 15 | 4 | 2 | 2 | 12 | 9 |
| staff | nyc | supported | brave | deep | 120 | 57 | 33 | 33 | 33 | 45 | 0 |
| senior | remote | supported | brave | all | 19 | 18 | 6 | 6 | 6 | 17 | 0 |
| senior | remote | supported | brave | pm | 2 | 0 | 0 | 0 | 0 | 2 | 0 |
| senior | remote | supported | serper | all | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| senior | remote | unsupported | brave | all | 17 | 17 | 5 | 5 | 5 | 12 | 9 |
| senior | remote | unsupported | serper | all | 10 | 10 | 5 | 5 | 5 | 8 | 5 |
| senior | remote | supported | brave | deep | 19 | 18 | 6 | 6 | 6 | 17 | 0 |
| senior | nyc | supported | brave | all | 60 | 37 | 18 | 17 | 17 | 32 | 0 |
| senior | nyc | supported | brave | pm | 3 | 2 | 2 | 1 | 0 | 3 | 0 |
| senior | nyc | supported | serper | all | 50 | 43 | 38 | 37 | 37 | 39 | 0 |
| senior | nyc | unsupported | brave | all | 60 | 19 | 9 | 9 | 9 | 14 | 9 |
| senior | nyc | unsupported | serper | all | 40 | 19 | 11 | 10 | 10 | 16 | 8 |
| senior | nyc | supported | brave | deep | 120 | 52 | 27 | 25 | 24 | 50 | 0 |
| data | remote | supported | brave | all | 60 | 37 | 12 | 12 | 12 | 33 | 0 |
| data | remote | supported | brave | pm | 3 | 1 | 1 | 1 | 0 | 3 | 0 |
| data | remote | supported | serper | all | 50 | 48 | 43 | 42 | 37 | 46 | 0 |
| data | remote | unsupported | brave | all | 17 | 17 | 4 | 4 | 4 | 16 | 10 |
| data | remote | unsupported | serper | all | 50 | 21 | 13 | 13 | 13 | 21 | 6 |
| data | remote | supported | brave | deep | 120 | 49 | 13 | 13 | 12 | 48 | 0 |
| data | nyc | supported | brave | all | 60 | 39 | 10 | 10 | 10 | 33 | 0 |
| data | nyc | supported | brave | pm | 3 | 3 | 3 | 1 | 1 | 3 | 0 |
| data | nyc | supported | serper | all | 60 | 52 | 48 | 45 | 41 | 50 | 0 |
| data | nyc | unsupported | brave | all | 16 | 15 | 5 | 5 | 5 | 11 | 9 |
| data | nyc | unsupported | serper | all | 60 | 27 | 13 | 12 | 12 | 25 | 14 |
| data | nyc | supported | brave | deep | 120 | 48 | 12 | 11 | 10 | 50 | 0 |

## Totals by provider (main runs, no freshness)

| provider | hosts | returned | postings | live | role | relevant | companies |
|---|---|---|---|---|---|---|---|
| brave | supported | 319 | 209 | 88 | 86 | 86 | 146 |
| brave | unsupported | 230 | 106 | 32 | 32 | 32 | 74 |
| serper | supported | 200 | 177 | 161 | 156 | 147 | 151 |
| serper | unsupported | 206 | 105 | 54 | 50 | 50 | 82 |

## Brave vs Serper overlap (live postings / relevant postings / companies)

| hosts | Brave only | both | Serper only |
|---|---|---|---|
| supported | 63 / 61 / 99 | 25 / 25 / 47 | 136 / 122 / 104 |
| unsupported | 25 / 25 / 52 | 7 / 7 / 22 | 47 / 43 / 60 |

## By ATS (all main runs, both providers, deduplicated)

| ATS | results | distinct postings | live | relevant | companies |
|---|---|---|---|---|---|
| greenhouse | 251 | 177 | 93 | 82 | 115 |
| workday | 214 | 118 | 21 | 20 | 82 |
| ashby | 184 | 127 | 109 | 105 | 107 |
| lever | 84 | 54 | 22 | 21 | 28 |
| other host | 70 | 0 | 0 | 0 | 0 |
| icims | 46 | 28 | 21 | 18 | 22 |
| smartrecruiters | 41 | 16 | 15 | 15 | 6 |
| rippling | 37 | 16 | 11 | 11 | 7 |
| workable | 24 | 16 | 10 | 10 | 14 |
| jobvite | 4 | 2 | 0 | 0 | 2 |

## Does the OR chain lose results? (supported hosts, live postings)

Brave chain at full depth (10 pages, up to 200) against four single-host runs (3 pages each, up to 240 together). Serper chain and singles both read up to 6 pages.

| provider | role | loc | chain returned | chain live | singles returned | singles live (union) | only in singles | only in chain |
|---|---|---|---|---|---|---|---|---|
| brave | staff | remote | 120 | 29 | 197 | 28 | 12 | 13 |
| brave | staff | nyc | 120 | 33 | 160 | 35 | 14 | 12 |
| brave | senior | remote | 19 | 6 | 197 | 17 | 11 | 0 |
| brave | senior | nyc | 120 | 27 | 220 | 28 | 13 | 12 |
| brave | data | remote | 120 | 13 | 240 | 19 | 14 | 8 |
| brave | data | nyc | 120 | 12 | 240 | 21 | 14 | 5 |
| serper | staff | remote | 20 | 19 | 167 | 115 | 99 | 3 |
| serper | staff | nyc | 20 | 16 | 148 | 100 | 88 | 4 |
| serper | senior | remote | 0 | 0 | 219 | 165 | 165 | 0 |
| serper | senior | nyc | 50 | 38 | 110 | 79 | 59 | 18 |
| serper | data | remote | 50 | 43 | 149 | 122 | 83 | 4 |
| serper | data | nyc | 60 | 48 | 187 | 98 | 52 | 2 |

brave single-host runs, results returned per host (summed over searches): boards.greenhouse.io: 320, job-boards.greenhouse.io: 274, jobs.lever.co: 300, jobs.ashbyhq.com: 360

serper single-host runs, results returned per host (summed over searches): boards.greenhouse.io: 99, job-boards.greenhouse.io: 287, jobs.lever.co: 277, jobs.ashbyhq.com: 317

## Everything found on supported hosts, any run (live postings / relevant / companies)

- brave: 191 / 172 / 395
- serper: 662 / 518 / 542
- both: 743 / 588 / 761

## Does Brave freshness=pm hide live postings? (supported hosts)

| role | loc | live, no filter | live, pm | hidden by pm | of those hidden, published > 31 days ago | pm only |
|---|---|---|---|---|---|---|
| staff | remote | 20 | 0 | 20 | 12 | 0 |
| staff | nyc | 23 | 1 | 23 | 21 | 1 |
| senior | remote | 6 | 0 | 6 | 4 | 0 |
| senior | nyc | 18 | 2 | 18 | 13 | 2 |
| data | remote | 12 | 1 | 12 | 6 | 1 |
| data | nyc | 10 | 3 | 10 | 8 | 3 |

## Board pull: what the discovered supported companies' whole boards hold

Discovery adds a company to the Watchlist and the Pipeline pulls its whole board, so this is the real yield.

- Companies found on supported ATS: 766 (745 with a live board, 21 gone or unreadable)
- Their boards hold 43532 live postings in total
- staff: 1587 title matches, 819 also NYC or US remote, at 244 companies
- senior: 3345 title matches, 1308 also NYC or US remote, at 408 companies
- data: 533 title matches, 245 also NYC or US remote, at 177 companies
- Any of the three roles, NYC or US remote: 2111 postings at 496 companies
- Location of title-matching postings: {'remote': 1259, 'nyc': 852, None: 2059, 'remote-non-us': 808}

Biggest boards found (live postings, relevant postings):
- lever/jobgether: 4176, 40
- greenhouse/andurilindustries: 2643, 2
- lever/cgsfederal: 1431, 22
- lever/bluelightconsulting: 1054, 113
- ashby/openai: 903, 7
- lever/veeva: 874, 5
- greenhouse/databricks: 809, 8
- greenhouse/anthropic: 710, 77
- greenhouse/accenturefederalservices: 676, 0
- greenhouse/cloudflare: 550, 0
- greenhouse/axon: 465, 3
- greenhouse/mongodb: 447, 14

Per ATS: ashby: 275 boards, 863 relevant, greenhouse: 347 boards, 931 relevant, lever: 123 boards, 317 relevant
