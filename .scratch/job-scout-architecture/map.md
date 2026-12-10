# Job Scout Architecture and Spec

> **Phase 2 continues on GitHub**: [Phase 2: automated discovery](https://github.com/ovirs/job_scout/issues/87) (2026-12-10). It redraws phase 2 around discovery instead of a hand-kept Watchlist. Open tickets 09 to 11 below were moved or superseded there.

## Destination

Job Scout Web Application: System Architecture and Data Model.
This effort will specify how the app ingests Job Postings, evaluates them against the user's Career Profile and Deal Breakers via an LLM, tracks Applications, and generates Cover Letters, along with the core tech stack.

## Notes

- **Domain**: Job search, Applicant Tracking Systems (ATS), LLM Integration.
- **Skills**: domain-modeling, wayfinder
- **Preferences**:
  - Web Application form factor.
  - Mix of automated ATS pipelines and manual entry.
  - LLM-based matching evaluation and cover letter generation.
  - Build order: the webapp with manual entry first, then LLM evaluation, then Application tracking with Cover Letter generation, then the ETL (Watchlist, Pipelines, screening). Everything before the ETL is phase 1: the user cannot apply without a Cover Letter. Decisions phase 1 needs come before decisions only the ETL needs.
- **Glossary**: [GLOSSARY.md](../../GLOSSARY.md)

## Decisions so far

- [What tech stack should we use for the web application?](issues/01-tech-stack.md): FastAPI + React webapp and a separate Airflow ETL, both Python, joined only by the webapp's API; Postgres; all LLM calls in a webapp background worker; local Docker Compose first.
- [How will we architect the ATS ingestion pipelines and manual entry flow?](issues/02-data-ingestion-strategy.md): every posting's envelope is stored via full board snapshots; Screening Rules (title and location, scored by Jev) gate LLM extraction in the webapp; manual entry is paste-only with confirmation; duplicates are detected and confirmed; Greenhouse, Lever and Ashby first.
- [What is the architecture for the LLM Deal Breaker matching?](issues/03-llm-evaluation-architecture.md): an Evaluation is the LLM's holistic judgement (verdict per Deal Breaker, flags, 1 to 10 score for ordering, three-level recommendation) from the Career Profile, Deal Breakers and Preferences; extraction is a separate call; a violated Deal Breaker forces the lowest recommendation; runs once per new or text-changed posting plus manual re-runs; checked against a test set of the user's own Triages; Claude Opus 5.5.
- [How does the user triage Job Postings and track Applications?](issues/06-application-workflow.md): Triage (Interested, Maybe, Ignored) is the user's own call on a posting and is separate from an Application, which starts at Preparing and runs through Applied, Screen call, Interview loop and Offer to four closed states; untriaged postings are routed by the recommendation; only explicit Triages are test labels; any Triage or Application counts as acted on; an Application copies the posting when Applied.
- [How does the app generate a Cover Letter for an Application?](issues/08-cover-letter-generation.md): a Cover Letter is generated on request while Preparing from the posting, the Career Profile, the Evaluation's flags, the Writing Guide and per-letter instructions; it claims only what the Career Profile states and lists unsupported requirements; the user edits, revises in words or regenerates, and every draft is kept; it is locked outside Preparing and leaves as plain text; quality is judged by eye; nothing the user creates is physically deleted.
- [What do the evaluation and extraction prompts say, and when is the test set trusted?](issues/07-evaluation-prompts-and-test-set.md): prompts drafted as a baseline; verdicts are clear, violated or unknown, a Deal Breaker's wording names the signals that count, and a violation always means skip; the score is credibility first, judged as a first-screen recruiter; quoted evidence is checked to be in the posting; figures are indicative from 30 Triages (8 of each) and trusted from 100 (20 of each); phase 1 reads Evaluations one by one and tuning by figures waits for the ETL.
- [Does Jev's actual API, pricing and limits support screening on title and location?](issues/05-jev-for-screening.md): yes, one request per posting with both questions at negligible cost; access, rate limits and short-input calibration unverified until sign-up; retains telemetry from inputs indefinitely, low-risk for public titles and locations. Findings: [research/jev-for-screening.md](research/jev-for-screening.md).
- [What do the Greenhouse, Lever and Ashby job board APIs actually return?](issues/04-ats-board-apis.md): each board comes whole from one public request; descriptions include company boilerplate (separable on Greenhouse and partly Lever, inline on Ashby); no closing dates; workplace type and compensation are patchy; repost behaviour undocumented. Findings: [research/ats-board-apis.md](research/ats-board-apis.md).

## Not yet specified

- How does the system facilitate updating the Career Profile continuously based on user context/feedback from new applications? Cover Letter drafts keep their origin (LLM or hand edit) and each lists the posting requirements the profile did not support; both are raw material for this.
- Restoring deleted records: when the user starts an Application on a posting that has a deleted one, tell them and offer to restore it. Not in phase 1, which has no restore screen.

## Out of scope

- Always-on hosting: done outside this map (home server, reachable only on the home network, no login needed). LinkedIn job-alert emails: moved to the phase 2 map's fog.
