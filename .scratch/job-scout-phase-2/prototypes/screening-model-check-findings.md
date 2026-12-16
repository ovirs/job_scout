# Screening model check: findings

PROTOTYPE record for [Screening model check: does gemini-decision-2 beat gemini-decision-1 on the same labelled sets?](https://github.com/ovirs/job_scout/issues/108) on the [Phase 2: automated discovery](https://github.com/ovirs/job_scout/issues/87) map. Script: [`screening_model_check.py`](screening_model_check.py). Run 2026-12-15, the day gemini-decision-2 was released, on the paid tier.

## Set-up

- **Same checks, only the model changes.** The script imports the questions, inputs and labels from the [Screening threshold check](https://github.com/ovirs/job_scout/issues/98) and the [Aggregator check](https://github.com/ovirs/job_scout/issues/102) scripts and changes only the `model` field. Request shapes are kept too: title v1 and location share one request, and the Aggregator and IT Services Firm questions are asked in separate requests.
- **Both models were asked again today,** interleaved request by request, so latency compares under the same load.
- **gemini-decision-1 is deterministic.** Today's scores match the earlier runs exactly on all 1,500 or so answers (largest change 0.0000). Every difference below comes from the model, not from noise between runs.
- **Small numbers, as before:** about 20 positives in the Focus set and 13 Aggregators give roughly ±15 points on a miss rate. A difference of one or two postings means nothing.
- **Cost of the check:** $0.28 for 3,582 requests.

## Verdict

**The user chose gemini-decision-2** (2026-12-15), with starting thresholds title 0.5 on the general wording, location 0.4, Focus 0.2, Aggregator 0.4 and IT Services Firm 0.7.

## Answer in one table

The "chosen" threshold is the one picked for gemini-decision-1 in the earlier checks. Pass counts read *yes passed / no passed*. For screening, recall comes first: whatever passes still goes to Evaluation.

| Question | AUC d1 → d2 | d1 at the chosen threshold | d2 at the same threshold | d2 at a re-tuned threshold |
|---|---|---|---|---|
| Title v1 ("same kind of work at the same level") | 0.968 → **0.983** | 0.3: 43 / 15 | 43 / 9 | (unchanged) |
| Title v2 (spelled-out levels, tuned to the user) | 0.994 → 0.993 | 0.3: 44 / 0 | 45 / 3 | (unchanged) |
| **Title v3 (general rules)** | 0.965 → **0.993** | 0.3: 46 / **25** | 45 / 9 | **0.5: 45 / 4** |
| Location | 0.985 → 0.989 | 0.4: 77 / 4 | 77 / 4 | (unchanged) |
| Focus, user's words with exclusions | 0.892 → 0.858 | 0.1: 19 / 7 | 18 / 13 | 0.2: 17 / 5 |
| Aggregator ≥ 0.4 + IT ≥ 0.7 + wording rule (precision, recall) | 0.979 → 0.992 (Aggregator); 0.984 → 0.982 (IT) | 0.88, 0.96 | **0.92**, 0.94 | 0.4 / 0.6: 0.90, 0.96 |

## What changes

### Title: the general wording catches up with the tuned one

This is the clearest gain, and it is on the wording the project needs. Because the app is open source, the title question must work for any user's Target Titles. On gemini-decision-1, the general wording (v3) let 25 of 96 near misses through at 0.3, and the [first-run volume measurement](https://github.com/ovirs/job_scout/issues/95) put that at about 450 extra Evaluations. On gemini-decision-2 the same wording gives an AUC of 0.993 (the tuned v2 reached 0.994 on gemini-decision-1). At 0.5 it passes 45 of 46 matches and 4 of 96 near misses.

- **Level rules now hold from general words.** These titles drop from 0.5 to 0.7 to under 0.4:
  - Member of Technical Staff
  - "Software Engineer, …" with no level
  - Senior Staff Engineer
  - "General Submissions"

  Unlevelled targets now match any level: "Senior Data Engineer" goes from 0.41 to 0.98.
- **The 4 near misses still passing at 0.5 are specialties:**
  - Senior Mobile Engineer, 0.94
  - Senior ML Infrastructure Engineer, 0.87
  - Staff Infrastructure Engineer, 0.80
  - Lead Software Engineer, Data Platform, 0.74

  v3's criteria say a specialty does not change the role, so gemini-decision-2 is following the wording. The user rejects these for their kind of work, which is what Focus screens on. Lead is a level miss.
- **The one match missed** is "Member of Technical Staff (Software Engineer, Backend Platform)" at 0.23. The user hesitated on it, and every wording on either model misses it.
- **gemini-decision-2 reads criteria more literally.** On v2 it passes 3 near misses at 0.3, where gemini-decision-1 passed none: Senior Mobile Engineer (0.97), Staff Infrastructure Engineer (0.70) and Staff Data Systems Architect (0.42). v2 also says technology words don't change the role. Wording now matters more than calibration.

### Location: unchanged, more confident

The threshold of 0.4 carries over: all 77 acceptable locations pass, and the same 4 others do:
- Brooklyn;
- two state-limited remote strings;
- a multi-city string that includes "United States, Remote".

Bare "United States" rises from about 0.5 to about 0.8, so it no longer passes only just.

### Focus: slightly worse, within noise

AUC falls from 0.892 to 0.858. At 0.1, gemini-decision-2 lets 13 of 20 not-interesting postings through, against 7. At 0.2 it is back to 17 of 20 interesting and 5 of 20 not, against 18 and 6 for gemini-decision-1 at 0.2.

- **Misses at 0.2:**
  - Staff Data Architect (0.09);
  - Staff Software Engineer, Data Platform (0.04), which gemini-decision-1 also missed;
  - Staff Software Engineer, Analytics Engineering (0.15).
- **The wording without the exclusion clause gets worse** (0.745 to 0.693). The exclusion clause matters even more on gemini-decision-2.

The gap is one or two postings, about the ±15-point caveat. It does not argue either way.

### Aggregator check: fewer wrong rejections at the same thresholds

- **Aggregator question alone** (with the wording rule): precision rises from 0.63 to 0.86 at the same recall (0.92). gemini-decision-2 clears three employers that gemini-decision-1 put at 0.58 to 0.67:
  - Current Advisors
  - Fictiv
  - Prompt
- **Both questions at 0.4 and 0.7:** 4 wrong and 3 missed, against 6 and 2.
  - Now caught: Appnovation, at 0.92 on the IT question.
  - Now missed: Keystone (0.36), CGS Federal (0.54), and Ekimetrics (0.68), which was a hit before.
  - Wrong: still DEPT, plus two new ones. Oddball goes from 0.66 to 0.91 and Huge from 0.69 to 0.83; the user labelled both employers.
- **IT at 0.6** gives precision 0.90 and recall 0.96, against 0.88 and 0.96 on gemini-decision-1. 0.7 stays a fine starting value; the difference is one board.

## Cost, latency, API

| Request | Median input tokens d1 → d2 | Latency median d1 → d2 | p90 d1 → d2 |
|---|---|---|---|
| Title + location (v1) | 397 → 337 | 198 → 140 ms | 239 → 203 ms |
| Title alone (v2 / v3) | 288 / 256 → 250 / 218 | about 205 → 135 ms | about 250 → 205 ms |
| Focus (full description) | 1,481 → 1,455 | 203 → 146 ms | 237 → 203 ms |
| Board summary (Aggregator, IT) | 869 / 842 → 828 / 800 | about 203 → 131 ms | about 245 → 195 ms |

- **Price is the same** ($0.10 per million input tokens, no output charge). gemini-decision-2 counts 5 to 15% fewer tokens for the same input, so each request costs slightly less: about $0.000034 for title and location, $0.00015 for Focus and $0.00008 for a board question.
- **Latency is about a third lower,** measured from a home connection with 4 threads. Google's "120–170 ms" holds here.
- **Request and response shape are unchanged:** the same `v1beta/decisions` endpoint and the same `answers.<q>.{noul, confidence, type}` and `usage` fields.
- **The one API change is the range.** gemini-decision-1's `noul` stays between 0.01 and 0.99. gemini-decision-2 covers the full range: 47% of its answers here fall below 0.01 and 5% above 0.99. The [migration guide](https://aistudio.google.com/docs/decisions-api#calibration-migration) says not to assert the old bounds in parsers and to re-tune thresholds on labelled data; it gives no mapping. No app code calls the Decisions API yet, so nothing needs fixing.
- **SDK:** the guide asks for `google-genai` 3.2 or later for the Decisions API in general, as the [gemini-decision-1 research](https://github.com/ovirs/job_scout/issues/89) already found. `webapp/backend/pyproject.toml` still says `>=3.0.0`. These scripts call the REST endpoint directly.
- **No shutdown date for gemini-decision-1.** Neither the [launch post](https://blog.google/innovation-and-ai/models-and-research/gemini-models/gemini-decision-2/) nor the model, pricing and rate-limit pages give one. The gemini-decision-1 page only points to gemini-decision-2 as "the latest version". Rate limits and the free tier are the same for both. gemini-decision-2 does not support Flex or Priority inference, which screening doesn't use.

## Bearing on the decision

- **For gemini-decision-2:**
  - a clear gain on the general title wording, which is the one the open-source app needs;
  - better Aggregator precision;
  - a third lower latency;
  - slightly fewer tokens at the same price.
- **Against:**
  - the Focus question is a little worse, within noise;
  - gemini-decision-2 follows criteria more literally, so a careless wording passes more;
  - no forced timeline, since gemini-decision-1 has no shutdown date.
- **If the app moves to gemini-decision-2, its starting thresholds are:**
  - title 0.5 with the general wording;
  - location 0.4;
  - Focus 0.2;
  - Aggregator 0.4 and IT Services Firm 0.7, or 0.6.
- **Not measured:** how many Evaluations the general title wording saves on a full board pull with gemini-decision-2. Re-running the 33,424-posting first-run measurement would cost about $1.70.
