# Aggregator check: findings

Prototype for [Aggregator check: can a block list, board-shape rules and gemini-decision-1 tell Aggregators from employers?](https://github.com/ovirs/job_scout/issues/102), part of [Phase 2: automated discovery](https://github.com/ovirs/job_scout/issues/87). Run 2026-12-11 and 2026-12-12.

- Script: [aggregator_check.py](aggregator_check.py) (throwaway, standard library only).
- Per-board results: [aggregator-check-boards.csv](aggregator-check-boards.csv). It holds every board's posting count, the user's label, both gemini scores, the rules that fired and the recommended verdict.
- Not kept here: the boards and their descriptions, and the search results, because Brave's terms allow only transient storage.

## Answer

**Ship gemini-decision-1 plus one wording rule. Drop the seed block list and the other board-shape rules.**

**Scope change made during the check:** the user decided that **IT Services Firms** stay off the Watchlist too, besides Aggregators. These are IT consultancies, software outsourcing and nearshore shops, staff augmentation firms and IT integrators.

A discovered company is rejected if any of these three hold:

1. gemini-decision-1 answers the **Aggregator** question with p ≥ **0.4**;
2. gemini-decision-1 answers the **IT Services Firm** question with p ≥ **0.7**;
3. at least 15% of the board's descriptions (and at least 3) use **agency wording about one specific client**, for example "Our client is…", "About the client" or "on behalf of a partner company".

Both questions go in one request on the same board summary. They are scored independently, so the rejection reason can name the question that fired.

**Results** on the 732 live, non-empty boards of the yield check's 766 companies, against the user's labels:

| Target | Flagged | Right | Wrong | Unsure | Missed | Precision | Recall |
|---|---|---|---|---|---|---|---|
| Aggregators only (rules 1 and 3) | 23 | 12 | 7 | 4 | 1 | 0.63 | 0.92 |
| Aggregators or IT Services Firms (rules 1 to 3) | 57 | 45 | 6 | 6 | 2 | 0.88 | 0.96 |

- **Right** means labelled Aggregator (or IT Services Firm, in the second row). **Wrong** means labelled employer. Unsure boards count neither way.
- **Precision** = right ÷ (right + wrong): how often a rejection is deserved.
- **Recall** = right ÷ all labelled positives: how many of them the check catches.
- In the first row, the 7 wrong include 3 boards the user later labelled IT Services Firms. Under the final policy those rejections are deserved.

**Cost** is about 850 input tokens a board for each question. One request carries both questions on the same input, which is billed once. Across 732 boards that comes to about $0.06 per question at paid rates, and nothing on the free tier.

## How it was checked

**Companies:** the 766 companies on supported ATS were rebuilt from the [role-search yield check](https://github.com/ovirs/job_scout/blob/prototype/role-search-yield/.scratch/job-scout-phase-2/prototypes/role-search-yield-findings.md)'s cached search results. Every board was read with full descriptions; 732 were live and non-empty.

**Three layers, as charted by [Where does discovery run, and how does it add companies to the Watchlist?](https://github.com/ovirs/job_scout/issues/92):**

- **Seed block list:** about 50 well-known aggregators and staffing firms, matched on the board slug. It was written from general knowledge before any labelling, and it leaves out the three names the yield check had already surfaced.
- **Board-shape rules:**
  - "one job copied per city": at least 20 postings, at least half in title groups copied to 3 or more locations, and a distinct-title ratio of 0.3 or less;
  - "agency wording", as defined above;
  - "a huge board with no departments";
  - "an agency-sounding name plus some agency wording".
- **gemini-decision-1:** one `noul` question on a JSON summary of the board, which held:
  - the name, posting count, distinct-title share and largest copy count;
  - the department count, the top 12 titles with counts and up to 10 locations;
  - the first 400 characters of 5 random descriptions.

  The question asks whether the board is run by an aggregator, reposting site, staffing agency or recruiting agency, rather than by a company hiring its own employees. Its criteria say a consultancy hiring its own staff is a "no".
- **A second gemini question, added after labelling:** is the board run by an IT services, IT consulting, software outsourcing or staff augmentation firm? It used the same input.

**Labelling** was done blind: the sheets hid every layer's verdict.

1. **The flagged sheet:** every board that any layer flagged (the block list, any rule, or gemini p ≥ 0.2), 35 boards in all.
2. **A random sample** of 80 of the 697 unflagged boards, shown as a list where each row defaulted to employer.
3. **The IT top-up:** after the scope change, every unlabelled board scoring ≥ 0.5 on the IT question, 41 boards in all. At the user's request, each row also showed a one-line web-search note on what the company sells, with its source.

Labels: 13 Aggregators, 34 IT Services Firms, 97 employers and 9 unsure, 153 boards in all. The user labelled CGS Federal an Aggregator and Blue Light Consulting an IT Services Firm.

**First version of the wording rule:** it also fired on employer boilerplate. Examples were Anduril's "If contacted by a recruiting agency…", Socure's "your recruiting partner" and Harry's "on behalf of the candidate". It was narrowed, before any labelling, to wording about one specific client.

## Per layer (Aggregators only, first labelling round)

| Layer | Flagged | Right | Wrong | Precision | Recall |
|---|---|---|---|---|---|
| Seed block list | 2 | 1 | 1 | 0.50 | 0.08 |
| Rule: agency wording | 6 | 4 | 1 | 0.80 | 0.31 |
| Rule: one job per city | 5 | 1 | 4 | 0.20 | 0.08 |
| Rules: huge flat board, name plus wording | 0 | 0 | 0 | n/a | 0 |
| gemini ≥ 0.4 | 21 | 11 | 6 | 0.65 | 0.85 |
| gemini ≥ 0.7 | 9 | 7 | 1 | 0.88 | 0.54 |
| gemini ≥ 0.9 | 7 | 7 | 0 | 1.00 | 0.54 |
| gemini ≥ 0.4 or agency wording | 23 | 12 | 7 | 0.63 | 0.92 |

**gemini-decision-1** does most of the work. Its scores separate sharply: 655 of 732 boards score under 0.05. At 0.4 its two misses were:

- Truelogic (0.23), which the wording rule catches;
- CGS Federal (0.22), which only the IT question catches (0.87).

**The agency-wording rule** is cheap and nearly precise. Its one wrong flag was Soum.

**"One job per city" fails.** Its wrong flags were healthcare employers that post one clinician role per state (Alpaca Health, Sailor Health), Upbound, and Blue Light. It caught only CGS Federal.

**The seed block list adds nothing and carries a risk:**
- its one right hit, Jobgether, already scores 0.98 on gemini;
- its other hit, Oscar Health, is a wrong one: the slug collides with the Oscar recruiting firm.

The block-list behaviour that matters, "a company the user removed stays out", is already settled by the removal rule in Where does discovery run. Nothing else needs to ship.

## IT Services Firm question (final labels)

The table shows rules 1 to 3, with only the IT threshold varying.

| IT threshold | Flagged | Right | Wrong | Unsure | Missed | Precision | Recall |
|---|---|---|---|---|---|---|---|
| 0.5 | 67 | 47 | 13 | 7 | 0 | 0.78 | 1.00 |
| 0.6 | 61 | 46 | 8 | 7 | 1 | 0.85 | 0.98 |
| **0.7** | **57** | **45** | **6** | **6** | **2** | **0.88** | **0.96** |
| 0.8 | 51 | 41 | 5 | 5 | 6 | 0.89 | 0.87 |
| 0.9 | 46 | 37 | 4 | 5 | 10 | 0.90 | 0.79 |

**At 0.7:**
- **Missed:** Appnovation (0.59) and Able (0.69).
- **Wrong:** DEPT and UPSTACK, from the IT question; Current Advisors, Prompt, Fictiv and Soum, from the Aggregator layers.
- **What the user counts as an IT Services Firm:** marketing and digital agencies (DEPT, Huge, Unlock Health) are employers. A product company that also builds for clients (Raft, Innodata) is an employer too.

**0.7 rather than 0.6:** the difference is one or two boards, within noise at this sample size. 0.7 keeps the rejected list shorter, and the Aggregator threshold already leans toward recall.

## Limits

**Missed positives among boards nobody labelled:**
- The random sample of 80 unflagged boards held no Aggregators. It held 3 IT Services Firms (Loka, NearForm, TTEC Digital), and all three score above 0.94 on the IT question.
- A sample of 80 can't rule out a small miss rate: at 95% confidence, up to about 4% of the 579 unlabelled boards, roughly 20, could still be positives.
- 7 boards that score 0.3 to 0.5 on the IT question were never labelled.

**Thresholds are fitted to the same labels they are judged on:** 13 Aggregators and 34 IT Services Firms. Treat 0.4 and 0.7 as starting values, and retune them from what lands in the "rejected by discovery" list.

**Labels are one person's calls** on borderline businesses (staff augmentation, government contractors, brokerages). The policy follows those calls.

**One run, one day:** gemini-decision-1 does not report its model version, so a silent model change would not show.

## Other findings for the spec

- **ATS test boards** are neither Aggregators nor employers:
  - Lever's `leverdemo-8` has 430 fake postings marked "these jobs are testing jobs of Lever's testing environment";
  - Greenhouse has `builtinintegrationsandbox`.

  The Aggregator question scored them 0.26 and 0.58, which is not reliable. A deterministic check would catch them:
  - a slug containing `demo`, `sandbox` or `test`;
  - "testing environment" in the descriptions.
- **One company can have several boards.** Artefact's Greenhouse board `artefactlinkedin` is its LinkedIn job-wrapping feed. Discovery may find such a second board for a company already watched or already rejected.
- **The gemini input summary** (above) is enough. The board name, top titles with counts and a few description openings carry the signal, and posting counts or copy ratios alone do not.
