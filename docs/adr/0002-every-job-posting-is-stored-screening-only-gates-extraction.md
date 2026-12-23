# Every Job Posting is stored; screening only gates LLM extraction

The ETL sends every Job Posting on a watched board to the webapp, which stores all of them; Screening Rules run in the webapp afterwards and decide only whether a posting goes on to LLM extraction. We chose this over dropping non-matching postings in the ETL because the Screening Rules will change: with everything stored, a changed rule re-screens existing postings at once, screened-out postings can be reviewed to catch a rule that is too tight, and keyword search covers whole boards. The cost is a database that mostly holds postings the user never wanted, which we accept because the volume is a few thousand rows.

## Consequences

- The ETL holds no user criteria and filters nothing; the Screening Rules are webapp data, like the Watchlist.
- Stored Screening Scores give a free preview of threshold changes. If a posting newly passes title and location and its required Focus check was skipped, ask for confirmation before saving and queue only that missing check. The posting must pass it before automatic extraction and Evaluation.
- Screening Rules are a versioned User Input, and each Screening Score records the version that produced it. Saving a change to the Screening Rules re-screens every open Pipeline posting.
- A screened-out Job Posting is a normal row that never reaches the LLM. Anything that counts or lists Job Postings has to decide whether it means all of them or only the screened-in ones.
- Manual entries skip screening and always go to extraction.
- On thin-list ATSs (such as Workday), every posting's list row is still stored on Pass 1, and Screening on list fields also gates fetching the full description (Pass 2) before Focus screening and extraction; loosening Screening Rules or clicking Evaluate anyway queues missing descriptions automatically.
