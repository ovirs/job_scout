# Gemini Decision 1 for Screening: API, pricing, limits, calibration, data terms

Research for the map ticket [What is gemini-decision-1, and how do its API, pricing, batching and score calibration fit title and location screening?](https://github.com/ovirs/job_scout/issues/89). Checked 2026-12-10 against Google's own pages: the AI Studio docs (model page, Decisions API guide, API reference, rate limits, terms, abuse monitoring, release notes, deprecations), the launch post on blog.google, and the `google-genai` wheels on PyPI. I sent no request to the API and did not use the user's key. It answers the same questions as the earlier [Jev research](../../job-scout-architecture/research/jev-for-screening.md), so the two can be compared.

## Summary

The name is right. **Gemini Decision 1** (model ID `gemini-decision-1`) is the only model behind Google's **Gemini Decisions API**. Google released both on 2026-11-11. The endpoint is `POST https://generativelanguage.googleapis.com/v1beta/decisions`.

- **Access:** it runs on the Gemini Developer API and takes an ordinary AI Studio key, so the existing Gemini key reaches it, with no waitlist. Vertex AI and Google Cloud are "coming soon".
- **SDK:** the `google-genai` SDK reaches it from **version 3.2** (`client.decisions.create`, async at `client.aio.decisions.create`). The client must be built with `api_version="v1beta"`. The app's lock file pins `google-genai` **3.0.0**, which has no Decisions API, so the SDK needs a bump.
- **API shape:** almost the same as Jev's. One shared `input` takes any number of named questions (up to 1,000). A yes/no question even keeps Jev's name, `noul`, with optional true and false criteria.
- **Price:** $0.10 per million input tokens, with output free. That is about 2.4 times Jev's $0.042, and still a few US dollars a month at a few thousand postings a day. A free tier covers this volume, but Google may use free-tier data to improve its products.
- **Limits:** rate limits are published. The free tier allows 200 requests a minute, 50,000 tokens a minute and 10,000 requests a day. Tier 1 needs billing plus $5 prepaid, and allows 4,500 requests a minute, 3 million tokens a minute and 150,000 requests a day.
- **Calibration:** Google claims "the lowest calibration error", but the numbers appear only in charts. There is no model card and no guidance for short inputs. Google suggests no starting threshold, only "Set thresholds using labeled examples from your own traffic".

## What is it, and is the name right?

**Confirmed from Google's docs**

- **Names:** the product is the **Gemini Decisions API**, and the model is **Gemini Decision 1**, model code `gemini-decision-1`. The launch post says: "Introducing the Gemini Decisions API, powered by our new Gemini Decision 1 model." The model page lists only one version, `gemini-decision-1`.
- **Release:** the release notes for November 11, 2026 announce "Gemini Decision 1 and the Decisions API". The deprecations page lists `gemini-decision-1` with "No shutdown date announced".
- **What it does:** "Gemini Decision 1 is a specialized multimodal model built for the Decisions API. It evaluates typed questions over text, images, video, audio, and PDFs in a single prefill pass and returns calibrated outcome probabilities with zero output tokens." It generates no text. Google positions it for routing, policy checks, rubric scoring and classification.
- **Release stage:** the ID has no `-preview` suffix. Google's naming rules call such an ID *stable*: "Stable models usually don't change. Most production apps should use a specific stable model." Preview models "will be deprecated with at least 2 weeks notice". The docs never label Decision 1 as stable, preview or GA, so the stable reading comes from the naming pattern only.
- **Model card:** none. The DeepMind model-card index lists none for Decision 1.

## Does the existing Gemini key and the `google-genai` SDK reach it?

**Confirmed from Google's docs and the SDK source**

- **Key:** the REST example authenticates with `x-goog-api-key: $GEMINI_API_KEY`. The SDK examples build `genai.Client(...)` from the same key the app already stores. The guide's limitations say: "Available on the Gemini Developer API (v1beta) with Gemini Decision 1 only." The launch post says support for Gemini in Google Cloud is "coming soon", so Vertex AI keys and projects do not reach it yet. The app's adapter already uses the Developer API with an API key, so **the existing key reaches it**.
- **API version:** "Requires SDK 3.2 or later (`pip install -U google-genai` …)". The client needs `genai.Client(http_options={"api_version": "v1beta"})`. The app's `http_options()` helper in `webapp/backend/src/job_scout/llm/gemini_client.py` sets no API version, so a Decisions client would need one.
- **SDK versions:** I checked the PyPI wheels:
  - `google-genai` 3.0.0 (2026-11-06) has no `decisions` module.
  - 3.2.0 (2026-11-11) adds `google/genai/decisions.py` and `client.decisions`.
  - The latest is 3.9.0 (2026-12-10).
  - The app's `uv.lock` pins 3.0.0 (`pyproject.toml` asks for `>=3.0.0`). **Upgrading to at least 3.2 is a prerequisite.**
- **Async:** `client.aio.decisions` exists (`AsyncGeminiNextGenDecisions` in `client.py`), so it fits the app's async workers.
- **Retries differ from generation.** The Decisions resource is built by a separate generated client (`google/genai/_gaos/`). When `retry_options` is unset, it **retries by default**: 5 attempts including the first, on 408, 409, 429 and 5XX, with 0.5 s to 8 s exponential backoff, for at most 30 s (`_translate_retry_config` in `_gaos/google_genai.py`, `_RETRY_ATTEMPTS = 5`). The app's client module assumes "The SDK never retries: the run's queue does." A Screening worker must either accept the SDK's retries or set `retry_options` attempts to 1.

**Not verified**

- Whether `models.list` returns `gemini-decision-1` for the key, and with which supported actions. The model does not support `generateContent`, so the app's model filter, which keeps only `generateContent` models, would leave it out of the Evaluation model picker either way. Checking needs a call with the key.

## What is the request shape, and can several postings or questions go in one request?

**Confirmed from Google's docs**

- **Request:** `POST /v1beta/decisions` with three fields:
  - `model`: `gemini-decision-1`.
  - `input`: shared context for every question. It can be a string, a content block, or an array of blocks (`text`, `image`, `audio`, `video`, `document`). Adjacent text blocks are joined with no separator. The input can't be empty.
  - `questions`: a map of 1 to 1,000 questions. Keys are your own, up to 64 characters from `[A-Za-z0-9_-]`. "The model never sees question keys, so write the full question in the instructions field."
- **Question types:**
  - `noul` (yes/no): `instructions`, plus optional `criteria: {true_description, false_description}`.
  - `choice`: 2 to 255 options, as a map of option ID to description. Keys are sorted alphabetically before evaluation, so a catch-all should be named `other`, not `none_of_the_above`.
  - `score`: 2 to 255 ordered levels, with 2 to 10 recommended.
  - Instructions are text only.
- **Response:**
  - `answers` keyed like `questions`. A noul answer is `{"type": "noul", "noul": 0.03, "confidence": 0.97}`, and "Yes/no probabilities always fall between 0.01 and 0.99."
  - `usage`, with input tokens by modality and `total_output_tokens: 0`.
  - The SDK type also carries `prompt_feedback`.
  - Neither the reference nor the samples have a field naming the model version that answered (Jev's responses do).
- **Structured data:** "Serialize JSON objects and arrays to a string and pass them as text", and refer to fields by key path in the instructions.
- **Several questions in one request:** yes, and the docs encourage it. "Put independent questions about the same input in one request. Shared input counts once per request regardless of how many questions you ask (each question adds only its own instructions and criteria)". Questions are scored independently and in parallel: "adding or removing one doesn't change the other answers", and latency "stays nearly flat".
- **Several postings in one request:** there is no batch endpoint. "The Decisions API doesn't support context caching, Batch API, or Flex or Priority inference. Repeated input across requests counts in full." A request has one shared input, and a best-practices point says "Send only the fields the questions need. Unrelated content lowers accuracy." Packing many postings into one input, with one question per posting, works mechanically but goes against that advice. As with Jev, the fit is **one request per posting carrying both questions**, run concurrently.
- **Errors:**
  - A request that breaks a limit or fails key validation returns HTTP 400.
  - Input blocked by safety filters returns 400 with `code` set to `safety`, `prohibited_content`, `blocklist`, `image_safety` or `content_blocked`.
  - Neither is worth retrying.
- **Limits:**
  - 262,144 tokens across the input and all questions.
  - JSON nesting up to 100 levels.
  - Inline data up to 100 MB (50 MB for PDFs).

**Sketch for Screening (mine, not Google's)**

```python
client = genai.Client(api_key=key, http_options=types.HttpOptions(api_version="v1beta", ...))
result = await client.aio.decisions.create(
    model="gemini-decision-1",
    input=json.dumps({"title": posting.title, "location": posting.location}),
    questions={
        "title_matches": {
            "type": "noul",
            "instructions": "Is `title` the same role as one of these target titles, at any seniority: ...?",
            "criteria": {"true_description": "...", "false_description": "..."},
        },
        "location_acceptable": {"type": "noul", "instructions": "...", "criteria": {...}},
    },
)
```

A `choice` question over the target titles, with an `other` catch-all, would also report *which* target matched. That could help the user tune titles, at the cost of a few more tokens.

## What are the price and rate limits, at a few thousand postings a day?

**Confirmed from Google's docs**

- **Price** (model page, Standard tab):
  - Free tier: input "Free of charge".
  - Paid tier: input $0.10 per million tokens for every modality.
  - Output is "Not applicable (0 output tokens)", and context caching is "Not available".
  - The launch post says the same: "$0.10 per 1M input tokens; $0 for output tokens", and calls it "nearly 5x cheaper than Gemini 3.5 Flash-Lite" on Google's own benchmark suite.
- **Rate limits** (rate-limits page, "Gemini Decision 1 rate limits"):

  | Tier | Requests per minute | Tokens per minute | Requests per day |
  | :--- | ---: | ---: | ---: |
  | Free | 200 | 50,000 | 10,000 |
  | Tier 1 | 4,500 | 3,000,000 | 150,000 |
  | Tier 2 | 15,000 | 12,000,000 | Unlimited |
  | Tier 3 | 90,000 | 60,000,000 | Unlimited |

- **How the limits apply:**
  - "Rate limits are applied per project, not per API key."
  - Requests-per-day quotas reset at midnight Pacific time.
  - Tier 1 needs billing set up and, on Prepay, at least $5 added.
  - A spend-based limit also applies on paid tiers ($10 per rolling 10 minutes on Tier 1). Exceeding any limit returns `429 RESOURCE_EXHAUSTED`.
- **Latency:** the launch post claims "150–250 ms end-to-end", stated for contexts up to 16K tokens.

**Cost and throughput estimate (my arithmetic, not Google's)**

- **Tokens per request:** the posting's title and location are a few dozen tokens. Each question's instructions and criteria, listing the target titles or acceptable locations, add more, and they are billed again on every request because nothing is cached. Assume 300 to 500 input tokens per posting. The independent test below measured about 339 tokens for one short message and one 12-option question.
- **Cost per posting:** 400 tokens × $0.10/M = $0.00004.
  - 3,000 postings a day is about $0.12 a day, or $3.60 a month.
  - 5,000 a day at 500 tokens is about $0.25 a day, or $7.50 a month.
  - At the same tokens, Jev would cost about 42% of this.
  - Trimming the question text, not the posting, is what lowers the cost.
- **Free tier:** 10,000 requests a day covers a few thousand postings. The binding limit is 50,000 tokens a minute, about 125 postings a minute at 400 tokens each, so a backlog of 5,000 clears in about 40 minutes. That is fine for a background worker that throttles, but a large board pull will hit 429s unless the worker paces itself.
- **Tier 1:** removes the throughput concern altogether.

## How well calibrated are the scores on short inputs, and is there threshold guidance?

**Confirmed from Google's docs (claims, not evidence)**

- **Calibration claim:**
  - The guide says: "Each answer includes calibrated probabilities and a confidence score".
  - The launch post says "Gemini Decision 1 leads across the suite, with the lowest calibration error". The suite covers agent routing, reasoning, ranking and multimodal tasks, and the post shows its results only in charts.
  - Neither page publishes the method, calibration curves or short-input figures, and there is no model card.
- **Confidence:** the "Estimated probability (from 0 to 1) that the top answer is right". For yes/no it equals `max(noul, 1 - noul)`.
- **Thresholds:**
  - "Set thresholds using labeled examples from your own traffic. Weigh the cost of a false positive against a false negative."
  - Probabilities are clamped to 0.01 to 0.99, so "Set thresholds inside that range, since a check above 0.99 never matches."
  - The only number in the guide is an example routing on `confidence >= 0.7`.
  - Unlike Jev, there is no recommended starting pair (Jev suggests 0.7 and 0.3).
- **Wording advice that bears on Screening** (Best practices):
  - Keep each question to a single decision.
  - Write the full question in the instructions.
  - "Prefer positive phrasing … rather than asking negated questions".
  - "Send only the fields the questions need. Unrelated content lowers accuracy."
  - "Compare numbers, dates, and durations in code, then pass the result or a named bucket in the input."
  - "Treat input as untrusted. User-supplied text can argue for its own classification."
- **Versioning:** there is only one ID, and the response does not report a model version. If Google ever replaces the weights behind `gemini-decision-1`, the response will not show it. Under Google's version rules, a stable ID "usually" doesn't change, and a new model would get a new ID.

**Reported only by secondary sources**

- DataCamp reads Google's launch chart as a top-1 ECE of 0.0250 across 7 evaluations, against 0.0494 for Jev 1.14 ([DataCamp blog](https://www.datacamp.com/blog/gemini-decision-1)). These are Google's own figures, not independent.
- One independent test used 180 short Banking77 customer messages over 12 easily confused intents. Decision 1 scored 84.4% accuracy against 83.9% for Gemini 3.5 Flash-Lite, essentially a tie.
  - Its ECE was 0.050, against Flash-Lite's 0.124. Mean confidence was 0.901 on correct answers and 0.686 on wrong ones.
  - Thresholding at 0.90 kept 63% of answers at 95.6% accuracy.
  - The median latency was 325 ms (author's network included).
  - Source: [DataCamp tutorial](https://www.datacamp.com/tutorial/gemini-decisions-api), 2026-11-16.
  - Short messages are closer to job titles than Google's own suite, but this is one dataset and one task.

**Not found**

- Calibration data from Google, in numbers, for any task. Nothing on inputs as short as a job title or a location string.

## What are the data retention terms?

**Confirmed from Google's terms and policies**

- **Free tier (Unpaid Services):** "Google uses the content you submit to the Services and any generated responses to provide, improve, and develop" its products, and "human reviewers may read, annotate, and process your API input and output". The model page's pricing table says "Used to improve our products: Yes" for the free tier.
- **Paid tier:** "Google doesn't use your prompts … or responses to improve our products". "Google logs prompts and responses for a limited period of time, solely for detecting and preventing violations of the Prohibited Use Policy".
- **Retention period:** the abuse-monitoring page says "Google retains the following data for fifty-five (55) days" (prompts, contextual information, output) "for the purposes of detecting and preventing violations of the Prohibited Use Policy". Flagged content may be reviewed by authorized Google employees. Logged data "is not used to train or fine-tune any AI/ML models besides those used specifically for policy enforcement".
- **Region rule:** "You may use only Paid Services when making API Clients available to users in the European Economic Area, Switzerland, or the United Kingdom". For users there, the paid data-use terms "apply to all Services, including Google AI Studio and unpaid quota". The terms also require users to be 18 or older. They are effective 2026-03-23.

**Implication:** Screening sends only public posting titles and locations, plus the user's target titles and acceptable locations inside the questions. Even on the free tier, the exposure is small. On a billed project, inputs are kept 55 days for abuse monitoring and not used for training. That is a clearer term than Jev's "in perpetuity" telemetry clause.

## Comparison with Jev

| | Jev (TypeSafe, checked 2026-10-27) | Gemini Decision 1 (Google, checked 2026-12-10) |
| :--- | :--- | :--- |
| Access | Sign-up, possibly a waitlist; prepaid credits | The existing Gemini API key; free tier or billing |
| Client | `typesafe-sdk` (new dependency) | `google-genai` ≥ 3.2 (already a dependency, needs a bump from 3.0.0) |
| Request | `state` plus named `questions` (`noul`, `choice`, `score`) | `input` plus named `questions` (`noul`, `choice`, `score`), same idea |
| Batching postings | No batch endpoint; one request per posting | No batch endpoint, no caching; one request per posting |
| Context | 64k (262k opt-in) | 262,144 |
| Price per 1M input tokens | $0.042, output free | $0.10, output free; free tier available |
| Rate limits | Console only | Published: 200 / 50k / 10k (free); 4,500 / 3M / 150k (Tier 1) |
| Version in response | Yes (`model`) | No; one ID, `gemini-decision-1` |
| Starting threshold | 0.7 and 0.3 suggested | None; tune on labelled examples |
| Calibration evidence | Claimed, unpublished | Claimed, charts only; one independent short-text test (ECE 0.05) |
| Data use | Not trained on; telemetry "in perpetuity" | Paid: not used, 55-day abuse logs. Free: used to improve, human review |

## Implications for the Screening design

- **The API fits the design:**
  - Make one request per posting, with `input = json.dumps({title, location})`, and add the workplace type only if a question uses it.
  - Ask two `noul` questions, `title_matches` and `location_acceptable`.
  - Store both probabilities, so a threshold change needs no new calls.
  - Keep deterministic cases in code: missing location passes, and remote passes when remote is acceptable. Google's advice to "compare … in code" and "send only the fields the questions need" points the same way.
- **The keyword-rules default is no longer needed for access reasons.** The Jev research recommended keyword rules partly because access was unknown and possibly waitlisted, rate limits were unpublished, and the vendor was weeks old. None of that holds here. The key exists, the limits are published, and the client library is already a dependency. Calibration on short inputs is still unproven, so a small labelled check of real titles and locations is still the way to set thresholds.
- **Pin and record the model:** send `gemini-decision-1` and store it next to each score. The response does not echo a version, so the stored value is the requested ID.
- **Cost is a non-issue, and throughput depends on the tier.** On the free tier, the worker must pace itself to 50,000 tokens a minute and 200 requests a minute. On Tier 1 it need not. The free tier also lets Google use and human-review the inputs, and in the EEA, Switzerland or the UK the paid terms apply anyway. Which tier to run on is a setup choice for the user, not a design blocker.
- **Wording costs money every request.** Question text is re-billed on every posting, so long target-title lists and criteria scale linearly with volume. That is still cents a day, but the wording should stay tight.
- **Implementation notes for the spec:**
  - Bump `google-genai` to ≥ 3.2.
  - Build the Decisions client with `api_version="v1beta"`.
  - Decide on SDK retries: the Decisions resource retries 429 and 5XX up to 5 attempts by default, unlike the app's generation calls.
  - Treat a 400 (limit or safety block) as a permanent failure.
  - Use `client.aio.decisions.create` from async workers.
- **Glossary clash:** GLOSSARY.md lists "Decision" under *Avoid* for Triage. In the app, Google's "Decisions API" answers should be called Screening scores, not decisions.

## Sources

Primary (Google):
- Gemini Decision 1 model page (ID, capabilities, versions, pricing): https://aistudio.google.com/docs/models/gemini-decision-1 (markdown: https://aistudio.google.com/docs/models/gemini-decision-1.md)
- Decisions API guide (request shape, question types, confidence, thresholds, best practices, limits, limitations, SDK 3.2 requirement): https://aistudio.google.com/docs/decisions-api (markdown: https://aistudio.google.com/docs/decisions-api.md)
- API reference, create decision (request and response schema): https://aistudio.google.com/api-reference/decisions/create-decision.md
- Rate limits (Gemini Decision 1 table, per-project rule, tiers, spend limits): https://aistudio.google.com/docs/rate-limits#gemini-decision
- Model version name patterns (stable, preview, latest): https://aistudio.google.com/docs/models#model-versions
- Release notes, November 11, 2026: https://aistudio.google.com/docs/changelog
- Deprecations, Gemini Decision models: https://aistudio.google.com/docs/deprecations
- Gemini API Additional Terms of Service (free versus paid data use, region rule): https://aistudio.google.com/docs/terms
- Abuse monitoring (55-day retention): https://aistudio.google.com/docs/usage-policies
- Docs index: https://aistudio.google.com/llms.txt
- Launch post, "Gemini Decisions API: Fast, calibrated multimodal decisions", 2026-11-11: https://blog.google/innovation-and-ai/technology/developers-tools/gemini-decisions-api/
- DeepMind model cards index (no Decision 1 card): https://deepmind.google/models/model-cards/
- `google-genai` on PyPI (release dates; wheels 3.0.0, 3.2.0, 3.9.0 inspected for `decisions.py`, `client.aio.decisions` and `_gaos/google_genai.py` retry defaults): https://pypi.org/project/google-genai/

Repo:
- `webapp/backend/uv.lock` (`google-genai` 3.0.0), `webapp/backend/src/job_scout/llm/gemini_client.py`, `webapp/backend/src/job_scout/llm/gemini_models.py`
- [ADR 0005](../../../docs/adr/0005-one-adapter-per-llm-provider-on-its-official-sdk.md)

Secondary (used only where marked):
- DataCamp tutorial, independent Banking77 test, 2026-11-16: https://www.datacamp.com/tutorial/gemini-decisions-api
- DataCamp blog, reading of Google's ECE chart: https://www.datacamp.com/blog/gemini-decision-1
