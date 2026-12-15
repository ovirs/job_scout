# Screening threshold check: findings

PROTOTYPE record for [Screening threshold check: how does gemini-decision-1 score real titles and locations?](https://github.com/ovirs/job_scout/issues/98) on the [Phase 2: automated discovery](https://github.com/ovirs/job_scout/issues/87) map. Script: [`screening_threshold_check.py`](screening_threshold_check.py). Run 2026-12-14 and 2026-12-15 on `gemini-decision-1` through the Decisions API, on the paid tier.

## Set-up

- **Screening Rules under test** (the user's): Target Titles *Staff Software Engineer*, *Senior Software Engineer* and *Data Engineer*; Acceptable Locations *New York City* (on-site or hybrid) and *remote within the US*; Focuses on the two Software Engineer titles.
- **Title and location set:** 142 real postings. 15 are the user's own phase 1 postings. The other 127 come from the employer boards the [Aggregator check](https://github.com/ovirs/job_scout/issues/102) cached, sampled by title stratum (clear matches, near misses such as Sales Engineer, Forward Deployed Engineer, SRE, Data Entry, Analytics Engineer, and levels such as Senior Staff, Principal, Lead and Member of Technical Staff) and by location stratum (NYC spellings, US remote, non-US remote, multi-city strings, bare "Remote", "United States" and "Hybrid").
- **Labels:** I pre-filled title and location labels and the user corrected them with the posting open (13 changes). Result: titles 46 yes and 96 no; locations 77 yes, 64 no and 1 unsure.
- **Focus set:** 43 Senior and Staff Software Engineer postings with full descriptions: the user's 15, plus 28 from boards, half with data or backend keywords in the title. The user labelled each *interesting* or *not* blind, judging only the work: 20 interesting, 20 not, 3 unsure.
- **Small numbers:** about 20 positives in the Focus set give roughly ±15 points on any miss rate, so nothing below is a statistical claim. Every threshold is fitted to the labels it is judged on, so treat each one as a starting value.

## Answers

### Title question: the wording decides; level is the hard part

One `noul` question, "Is the job title in `title` the same role as one of these target titles: …?", with criteria. Input `{title, location}`, in the same request as the location question.

| Wording | AUC | At 0.3: yes passed of 46 | no passed of 96 |
|---|---|---|---|
| v1: "same kind of work at the same level" | 0.968 | 43 | 15 |
| v2: names the levels that fail (Senior Staff, Principal, Lead, unlevelled) and the neighbouring kinds of work | **0.994** | 44 | **0** |
| v2 with the title alone as input | 0.992 | 43 | 1 |
| v3: general rules only ("a level named in a target title binds; a target without a level matches any level") | 0.965 | **46** | 25 |
| One `noul` per Target Title, max | 0.958 | 42 | 21 |
| One `choice` over the titles plus `other`, 1 − P(other) | 0.946 | 42 | 26 |

- **v1 failed on unlevelled titles.** It read "Data Engineer" as one particular level, so "Senior Data Engineer" scored 0.16 and "Staff Data Engineer" 0.23 to 0.27. The user means Data Engineer at any level, but Software Engineer only at Senior or Staff.
- **v2 is near perfect but tuned to this user.** It spells out which levels and neighbouring kinds of work fail for these titles. The project is open source, so the wording must work for any Target Titles.
- **v3 is generic and loses no matches, but passes 25 of 96 non-matches at 0.3.** It doesn't apply the level rule from general words: Senior Staff, Lead and unlevelled "Software Engineer, …" titles score 0.4 to 0.7. It also passes specialties the user rejects (Senior Mobile Engineer 0.49, Staff Infrastructure Engineer 0.56).
- **Per-title and `choice` wordings are worse,** and `choice` splits "Staff / Senior Software Engineer" and "Sr./Staff …" toward `other`.
- **Remaining v2 misses** are titles the user hesitated on as well: "Member of Technical Staff (Software Engineer, Backend Platform)" (0.09) and a bare "Staff Engineer" (0.18).

### Location question: the location string alone, threshold 0.4

One `noul` question listing the Acceptable Locations, with "if several places are listed, answer yes when any one is acceptable". AUC **0.985**.

- **At 0.4, all 77 acceptable locations pass and 4 of 64 others do.** Three of the four are remote jobs limited to certain US states ("District of Columbia, USA, Remote; Georgia, USA, Remote; …", "Northeast - United States; Southeast - United States"), which the string can't settle. The fourth is a "Brooklyn" posting the user marked no: by New York they mean Manhattan, where nearly all software jobs advertised as "New York" are, and a Brooklyn job slipping through is acceptable.
- **Bare "United States" scores 0.48 to 0.62.** Several such postings are really remote: the user found "remote" on the ATS page or on LinkedIn. They pass at 0.4, but only just.
- **Bare "Remote" scores 0.78 to 0.83;** NYC spellings, "US, Remote" variants and multi-city strings that include NYC score 0.93 to 0.99. Non-US places score 0.01 to 0.09.
- **Adding the ATS workplace fields hurts (AUC 0.968).** Greenhouse `offices` lists the company's offices, not the job's. "New York City, NY" plus "offices: London" fell from 0.98 to 0.06. Ashby's and Lever's `workplaceType: remote, hybrid` pulled San Francisco and Chicago jobs up to 0.35. Don't send them.
- **The user's meaning of remote** is remote and open to someone living in New York; a remote job limited to other states is a no. Their "New York City" means Manhattan in practice; the question doesn't need to say so.

### Focuses: work only in the user's own words, with what they exclude

Each Focus is a `noul` question, "Does the job in `description` fit this focus: <the user's words>?", on the full description (input `{title, description}`).

| Scorer | AUC | Threshold | Interesting passed of 20 | Not interesting passed of 20 |
|---|---|---|---|---|
| Focuses "data-heavy", "backend-heavy" (max) | 0.535 | 0.5 | 20 | 18 |
| The same, expanded into a sentence each | 0.500 | 0.5 | 20 | 18 |
| "backend work on APIs and data services" | 0.745 | 0.5 | 20 | 13 |
| "backend work on APIs and data services, rather than a specialized subfield such as infrastructure, storage, replication, observability or machine learning" | **0.892** | 0.1 | 19 | 7 |
| the same | | 0.3 | 18 | 5 |
| Deal-breakers on gemini-decision-1 (pass if none fires) | 0.573 | 0.5 | 19 | 16 |
| Focus above and no Deal-breaker | 0.887 | 0.3 | 18 | 4 |
| Quick match: Career Profile and Preferences against the posting | 0.850 | 0.6 | 20 | 13 |
| the same | | 0.9 | 16 | 3 |

- **Category words don't work.** Almost every Senior or Staff SWE description is "backend-heavy" (about 0.95), including 18 of the 20 the user didn't want. The not-interesting postings really were data- and backend-heavy: ingestion, big data storage, replication, observability, data platforms.
- **What the user actually screens on** has two parts:
  1. **Stack:** Kafka, Flink, Spark and Databricks. The user's Deal-breakers already cover these in Evaluation.
  2. **Specialized subfields:** infrastructure, storage, replication, observability and ML, as against API and data-service backend work.

  Written as a Focus with the exclusion clause, the second part separates well.
- **The exclusion clause does most of the work:** 0.745 without it, 0.892 with it. Google advises positive phrasing, but here naming what falls outside the Focus helps.
- **Misses at 0.1:** one interesting "Staff Software Engineer, Data Platform" posting scores 0.03. At 0.3, "Staff Data Architect" (0.11) misses too.
- **Deal-breakers add nothing at screening.** Alone they barely separate (0.573), because most not-interesting postings break no Deal-breaker. Combined with the Focus they block one more posting. They also fire on that same interesting Data Platform posting (0.81). They stay in Evaluation.
- **The quick match is dropped.** It's behind the user-worded Focus (0.850 against 0.892) and costs about 6.5 times as much per posting. It also sends private documents, so it would need the paid tier. Under the rule set on [How does the user describe what to search for, and how do Searches relate to Screening Rules?](https://github.com/ovirs/job_scout/issues/91), it goes no further.
- **The pass rate on real traffic is unknown.** This set was enriched to about half interesting. At 0.1 the Focus passed 26 of 40 here; on a board pull, where most Senior or Staff SWE postings aren't what the user wants, the share should be lower.

## Cost (input tokens per request, $0.10 per million)

| Request | Median tokens | Per request |
|---|---|---|
| Title and location, one request (v1 wording) | 397 | $0.00004 |
| Focus, full description, 2 to 4 questions | 1,610 to 1,786 | $0.00017 |
| Quick match (Career Profile about 11,000 tokens) | 11,691 | $0.0012 |
| `choice` title question alone | 178 | $0.00002 |

The v2 criteria are longer than v1's, so add some tens of tokens a request. At the first-run estimate of about 43,500 postings screened and 2,500 reaching the Focus check, screening costs about $1.75 plus $0.45.

## Bearing on the spec

For [How are Screening Rules worded and tuned on gemini-decision-1?](https://github.com/ovirs/job_scout/issues/95):

- **Starting thresholds:** title 0.3, location 0.4, Focus 0.1 (recall first: whatever passes still meets Evaluation). Store every score so a threshold change needs no new calls.
- **One request per posting for title and location,** with the location string only, no ATS workplace fields.
- **Title criteria must carry each user's level and neighbour rules.** A general rule loses nothing but passes about a quarter of the near misses. Spelled-out levels and neighbouring kinds of work (v2) separate almost perfectly, but are specific to the Target Titles. One way to keep this generic: an LLM writes the criteria from the Target Titles when they are saved, as it writes Acceptable Locations' search words, and shows them for the user to edit. Not tested here.
- **A Focus is the user's own sentence, including what it excludes.** The UI should prompt for both ("what kind of work, and what doesn't count"). Short category labels like "data-heavy" fail.
- **Quick match: dropped.**
- **Deal-breakers stay in Evaluation;** screening them on gemini-decision-1 doesn't pay.
- **The location ambiguities left over are state-limited remote and bare "United States",** where only the description or the posting page says more.
