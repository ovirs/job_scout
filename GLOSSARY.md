# Job Scout

Job Scout surfaces the Job Postings that match the user's Career Profile, evaluates them against Deal Breakers, and helps the user apply, including custom cover letters and tracking each Application.

## Language

**Job Posting**:
The actual job description and details available on the market, whether scraped via ATS or entered manually.
_Avoid_: Job, Listing, Opportunity

**Envelope**:
The part of a Job Posting that every origin provides the same way: its source, company, title, location, workplace type, description (filled in a second pass after title screening for thin-list Pipelines), link, and when it was first seen, last seen and closed (and, for Pipeline postings, when the ATS published it). The rest is what the LLM reads out of the description.
_Avoid_: Header, Metadata, Core fields

**Manual Entry**:
A Job Posting the user added by hand, from a Clipping, rather than one a Pipeline pulled.
_Avoid_: Manual posting, Custom posting

**Clipping**:
The text the user pasted from a page showing a Job Posting, kept whole while the app reads it, until the user confirms it as a Manual Entry or abandons it. A Clipping is not a Job Posting.
_Avoid_: Paste, Entry draft, Import, Pending entry

**Triage**:
The user's own sorting of a Job Posting into Interested, Maybe or Ignored. It overrides the Evaluation's recommendation. A Job Posting the user has not sorted is untriaged.
_Avoid_: Mark, Decision, Rating, Screening (which is done by Screening Rules)

**Application**:
The user's tracked progress in applying for a specific Job Posting, from preparing it through to its outcome (e.g., applied, interview loop, rejected). It exists only once the user starts applying; Triage comes before it.
_Avoid_: Job

**Acted on**:
A Job Posting is acted on once it has a Triage or a live (not deleted) Application, and unacted while it has neither.
_Avoid_: Handled, Processed, Decided, Reviewed

**Note**:
A free-text, dated remark the user writes on a Job Posting or on an Application, such as an interview round, a contact or an impression. A Job Posting's Notes stay on the posting and are shown alongside its Application.
_Avoid_: Comment, Annotation, Document (which is a User Input)

**Cover Letter**:
The letter the user sends with one Application, written from the Career Profile and the Job Posting and finished by the user. An Application has at most one, and its successive texts are drafts of that one letter.
_Avoid_: Motivation letter, Letter (alone), Draft (which is one text of a Cover Letter)

**Writing Guide**:
The user's own description of how their Cover Letters should read: tone, length, structure, phrases to avoid, and sample letters they are happy with.
_Avoid_: Style guide, Template, Writing sample

**Career Profile**:
A living, comprehensive document encompassing all of the user's professional experience, projects, and skills. It evolves with each application and serves as the master knowledge base for the LLM, bypassing the constraints of a traditional 2-page resume.
_Avoid_: Resume, CV, Experience

**Deal Breaker**:
A line the user will not cross, written in their own words. A Job Posting whose text shows it crosses the line is disqualified; one that is silent on it is not.
_Avoid_: Requirement, Preferences (which never disqualify)

**Preferences**:
The user's own description of what they are looking for and how to weigh it: target roles, level, what appeals and what they would rather avoid. Preferences shape an Evaluation but never disqualify a Job Posting on their own.
_Avoid_: Deal Breaker (which disqualifies), Search criteria, Screening Rule

**User Input**:
What the user writes and maintains for the LLM to work from: the Career Profile, Preferences, Writing Guide, Deal Breakers and Screening Rules. Every saved change creates a new version, so each Evaluation, Cover Letter draft and Screening Score records exactly which versions produced it.
_Avoid_: Settings, Config, Profile data

**Settings**:
How the user has set up the app to run, rather than what the LLM reads: which Providers and Search Providers they use, the default model for each LLM step, the threshold each Screening Score must reach, how often Discovery searches, the Monthly Caps, the First Run Budget, whether the Google key is on Google's paid tier, and whether each of Screening, extraction and Evaluation is on or **switched off**. Settings are not versioned; each Evaluation and Cover Letter draft records the model that produced it instead.
_Avoid_: User Input (which the LLM reads, and is versioned), Preferences (which is a User Input), Config

**Provider**:
A company whose models the app can call, such as Anthropic, OpenAI or Google. The user sets up at least one; the models offered are those their Providers make available.
_Avoid_: Vendor, Backend, Platform, Search Provider (which runs Searches, not models)

**Search Provider**:
A company whose web search Discovery runs Searches on, such as Serper or Brave.
_Avoid_: Provider (alone), Search engine, Search API

**Automatic work**:
Work the app starts by itself, such as Discovery, Screening, and the Evaluation of a posting that screened in. Everything else is user-started: the direct result of something the user asked for, such as a Manual Entry, a Cover Letter, or evaluating a screened-out posting anyway. User-started work goes first, and neither a cap nor a stage switched off ever blocks it. Screening, extraction and Evaluation can each be switched off in Settings, which pauses that stage's automatic work: it is held, not skipped or lost, until the stage is switched on again. What depends on it waits too: Evaluation while extraction is off, and either for a text that has not screened in while Screening is off.
_Avoid_: Background work (user-started work runs there too), System work

**Monthly Cap**:
The most the user lets one Provider (in dollars) or one Search Provider (in requests) use in a calendar month. All work counts toward it except a First Run's use of a Provider, but reaching it stops only automatic work, which waits for the next month or a higher cap.
_Avoid_: Budget (alone), Quota, Limit

**First Run Budget**:
A one-off amount in dollars for what First Runs spend on Providers, separate from the Monthly Caps. No new month renews it: once it is spent, First Runs' work waits until the user raises it.
_Avoid_: Initial cap, Setup cost

**Document**:
A User Input written as one piece of free text: the Career Profile, Preferences or Writing Guide. Deal Breakers are not a Document, since they are a list of separate one-sentence items.
_Avoid_: File, Note (which the user writes on a Job Posting or an Application)

**Evaluation**:
A judgement of one Job Posting against the Career Profile, Deal Breakers and Preferences, made to help the user decide whether applying is worth it. It holds a verdict per Deal Breaker, red and green flags, a score used only for ordering, and a recommendation.
_Avoid_: Match, Matching, Assessment

**Posting Text**:
The part of a Job Posting the LLM reads: its title, company, location and description, as published. It never includes the facts the LLM read out of the description, and every passage the LLM quotes must come from it.
_Avoid_: Posting body, Prompt text, Envelope (which also holds the source, link and dates)

**Evidence Match**:
Where a passage the LLM quotes as evidence occurs in the Posting Text, ignoring differences of spacing, case, quote marks and bullets. A quote with no Evidence Match is treated as invented, and the answer quoting it is rejected.
_Avoid_: Highlight, Citation, Quote location

**Screening Rule**:
A cheap user-defined criterion that decides whether a Job Posting is worth evaluating at all: a Target Title with its Focuses, or an Acceptable Location. A posting screens in when its title matches a Target Title (and its description fits one of that title's Focuses, if it has any) and its location is an Acceptable Location. Discovery searches from the same Screening Rules, so the user states what they want once. A screened-out Job Posting is kept, not discarded, and the user can send it on to Evaluation anyway.
_Avoid_: Filter, Pre-filter, Deal Breaker (which is judged on the full posting)

**Screening Score**:
How likely, from 0 to 1, a Job Posting is to meet one Screening Rule, as judged by a cheap model. A posting meets the rule when its score reaches the threshold the user set for that kind of rule.
_Avoid_: Decision, Match score, Score alone (the Evaluation's score orders the inbox)

**Target Title**:
A job title the user wants, written plainly as boards write it, such as Staff Software Engineer or Data Engineer. Discovery searches for each Target Title unless the user turns that off for it.
_Avoid_: Role, Target role, Keyword

**Focus**:
What the work behind a Target Title must centre on for the user to want it, and usually what it must not be, in the user's own words and judged on the posting's description: for example, backend work on APIs and data services, rather than a specialized subfield such as infrastructure or machine learning. A bare category such as data-heavy does not work as a Focus, since nearly every posting for a broad title fits it. A Target Title may have several; a posting fits if it fits any of them. A Target Title with no Focus is judged on its title alone.
_Avoid_: Specialisation, Area, Deal Breaker (which disqualifies, in an Evaluation)

**Acceptable Location**:
A place and way of working the user would take, stated together, such as remote within the US or remote, hybrid or on-site in New York City. Each carries a few plain search words that discovery uses for it.
_Avoid_: Location filter, Region

**Search**:
One Target Title paired with one Acceptable Location's search word, which discovery runs on each ATS the user has it search. The app makes Searches from the Screening Rules; the user never writes or edits one. A Watchlist entry that discovery added records the Search that found it.
_Avoid_: Query, Saved search, Search criteria

**Pipeline**:
An automated ingestion mechanism to pull Job Postings from specific ATS platforms (like Greenhouse).

**Watchlist**:
The set of companies whose Job Postings the Pipelines pull, added by the user or found by discovery. Only a company on a supported ATS can be on it. A company not on the Watchlist is only reachable through manual entry.
_Avoid_: Company list, Sources, Subscriptions

**Discovery**:
The app finding companies and jobs it does not yet watch, by running Searches on the web. It adds companies on a supported ATS to the Watchlist, unless they are Aggregators or IT Services Firms, and turns its other finds into Leads.
_Avoid_: Sourcing, Crawling, Scraping

**Search Run**:
One Search run on one ATS site through one Search Provider, at one time. It is a Fresh Run or a Full Sweep.
_Avoid_: Query, Execution, Sweep (alone)

**Fresh Run**:
A Search Run that asks only for recently published pages, such as those of the past week. It finds companies when they publish something new.
_Avoid_: Incremental run, Filtered search

**Full Sweep**:
A Search Run with no limit on how old a page may be. It also finds companies whose matching jobs were published long ago. The first run of any Search on an ATS site is a Full Sweep.
_Avoid_: Full run, Backfill, Initial search

**First Run**:
Everything that follows from the first time Discovery searches an ATS: the companies it finds there, the first pull of their boards, and the Screening, extraction and Evaluation of the Job Postings on them. Each ATS has one First Run, which may take several days to finish. All other work is ongoing, including what a Target Title or location added later brings in.
_Avoid_: Initial phase, Backfill, Day one

**Aggregator**:
A company whose board carries jobs that are not its own: a job aggregator reposting other employers' jobs, or a staffing or recruiting agency placing candidates with its clients. A contractor hiring its own staff to work at client sites is not an Aggregator (it may be an IT Services Firm). Discovery keeps Aggregators off the Watchlist.
_Avoid_: Job board, Reposter, Staffing firm (alone)

**IT Services Firm**:
A company that sells engineering or IT work to clients: an IT consultancy, a software outsourcing or nearshore shop, a staff augmentation firm or an IT integrator. Its jobs are its own, so it is not an Aggregator, but the user does not want to work there, so discovery keeps IT Services Firms off the Watchlist as it does Aggregators. A marketing or digital agency is not an IT Services Firm, and neither is a product company that also builds for clients.
_Avoid_: Consultancy (alone), Agency, Body shop

**Lead**:
A job the app found on an unsupported ATS that it cannot pull itself: its company, link and, when available, title. The user can open it to add it as a Manual Entry, or dismiss it (or its company), and it expires if left unacted; a Lead is not a Job Posting.
_Avoid_: Suggestion, Hint, Prospect
