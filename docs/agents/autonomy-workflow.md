# Autonomy Workflow

Contract for autonomous Phase 2 ticket execution in this repository. Reusable orchestration skills (`/dispatch-ready`, `/drive-ticket`, `/full-send`, `/full-stop`) read this file for repo-specific settings, safety gates, and review rules.

## Execution Model & Concurrency

- **Per-Ticket Driver Thread:** One top-level T3 Code worktree thread per ticket (`issue-<n>-<short-slug>` branched from `origin/main`). The driver implements, tests, opens the PR, delegates cross-provider reviews, watches CI, and executes the terminal action.
- **Parallelism:** `max_parallel: 1` (single active ticket at a time; no parallel ticket launches).
- **Chaining:** `auto_chain: false` (stop once the ticket reaches a terminal state; do not auto-dispatch newly unblocked tickets).

## Default Models

| Role | Provider (`providerInstanceId` / `instanceId`) | Model | Options |
| --- | --- | --- | --- |
| Driver / Implementer | `claudeAgent` | `claude-opus-5-5` | `{"effort": "high"}` |
| Reviewer | `antigravity` | `gemini-4-neon` | `{"thought_level": "high"}` |

Overrides are allowed only when explicitly requested by the user for a run. Never silently switch providers or models if the configured target is unavailable—stop and report instead.

## Autonomy Modes

Mode labels are persistent and human-set (see `docs/agents/triage-labels.md`). Agents never add or remove mode labels.

| Mode | Trigger | Terminal action (after review approval + green CI) |
| --- | --- | --- |
| `full-send` | Issue carries `full-send` (or explicit `/full-send`) | Rebase onto `origin/main` if needed, verify green CI on the reviewed SHA, squash-merge, delete branch, remove `agent-working` |
| `full-stop` | Issue carries `full-stop`, or carries **neither** mode label (fail-safe default), or explicit `/full-stop` | Mark PR ready for review, swap `agent-working` → `ready-to-merge`, post generic handoff summary (plus optional post-hook), unwatch PR, and stop before merge |

## Cross-Provider Review Protocol

- **Fresh reviewer per round:** Every review or re-check is a brand-new `delegate_task` (`role: "review"`) to the configured reviewer model. Never reuse an earlier reviewer thread (`t3_thread_send`).
- **Max rounds:** `5`.
- **Deadlock early exit:** If the exact same `Blocker` remains unresolved across two consecutive rounds (e.g., driver pushes back in round `k` and reviewer still insists on the same Blocker in round `k+1`), stop immediately—do not burn remaining rounds—and escalate to `needs-human`.
- **Three review axes** (extending `/code-review`, keeping axes separate so one cannot mask another):
  1. **Spec:** Missing/partial requirements, wrong behavior vs issue/spec, or unrequested scope creep. Quote the spec line for each finding.
  2. **Standards:** Violations of repo docs, `GLOSSARY.md`, `docs/adr/`, or the Fowler smell baseline (repo standards always override baseline smells; skip anything ruff/mypy/tsc already enforces).
  3. **Correctness & Safety:** Bugs, edge cases, missing tests for acceptance criteria, security issues, migration safety, or broken ETL/Airflow DAG contracts.
- **Severity tiers:**
  - `Blocker`: Must be fixed—or resolved via evidence-backed technical pushback—before approval.
  - `Nit`: Optional improvement or style preference. Never blocks approval. **No new Nits may be introduced after Round 1** unless caused directly by new code in a fix commit.
- **Structured PR comment format:** Because all local agents share one GitHub account (GitHub rejects self-approval reviews), every review round MUST be posted as a PR comment containing this machine-readable header on line 1:

```markdown
<!-- review-round: <N> | model: <model-id> | head: <full-or-short-sha> | verdict: APPROVE|REQUEST_CHANGES | blockers: <count> -->

### Cross-Provider Review — Round <N> (`<model-id>`)

## Spec
...

## Standards
...

## Correctness & Safety
...

## Findings
- **[Blocker #1]** (`path:line`): ...
- **[Nit #1]** (`path:line`): ...

## Verdict
`APPROVE` or `REQUEST_CHANGES` — one-sentence rationale.
```

## Hard Merge Gate (`full-send`)

Because the driver thread implements the PR and also holds merge capability, it is **strictly forbidden** from calling `pull_request_merge` unless **all** of the following hold:

1. Effective mode is `full-send` and **no** one-way-door tripwire fired.
2. The latest reviewer delegate output **and** its posted PR comment for the current `headSha` explicitly contain `verdict: APPROVE` and `blockers: 0`.
3. `pull_request_read` confirms all CI checks are passing on that exact `headSha` and the PR is mergeable/conflict-free against `main`.
4. `pull_request_merge` is called with `method: "squash"` and `expectedHeadSha` set to that verified SHA.

If CI fixes or rebase conflict resolutions move `headSha` after approval, run **one fresh reviewer sanity check** on the new delta before merging (counts toward the 5-round cap).

## One-Way Door Safety Tripwires

Even on a `full-send` ticket, **automatically downgrade to `needs-human`** (do not merge) if the diff includes any of the following unless the issue body explicitly pre-approves that exact change:

- Destructive database migrations (`DROP TABLE`, `DROP COLUMN`, irreversible data rewrites)
- Edits to `.github/workflows/` or CI check definitions
- Edits to `AGENTS.md`, `CLAUDE.md`, `docs/agents/`, or agent skills
- Changes to secrets handling, credentials, or authentication/authorization boundaries
- Contradictions of an existing ADR in `docs/adr/`

## Escalation (`needs-human`)

Escalate immediately and stop when any of these occur:

- Review hits Round 5 without `APPROVE`
- Review deadlock (same `Blocker` disputed 2 consecutive rounds)
- Ambiguous or contradictory ticket specification (use `needs-info` if before implementation, `needs-human` if a PR already exists)
- CI still fails after 2 fix attempts
- Non-trivial rebase conflict against `origin/main`
- Any one-way-door tripwire fires on a `full-send` PR

**Escalation procedure:**
1. Swap `agent-working` → `needs-human` on the issue (never touch mode labels).
2. Post a concise PR comment summarizing: why it escalated, both models' positions (if a review deadlock), and the exact decision needed from the human.
3. Call `unwatch_pull_request` (if watching) and stop.

## Optional Post-Handoff Hook

`/drive-ticket` and `full-stop` stay completely generic. To run a topic-specific walkthrough or check at the end of a `full-stop` handoff (for example, `/learn-airflow`), either:

- Pass `--post-hook <skill-name>` when invoking `/dispatch-ready`, `/drive-ticket`, or `/full-stop`, **or**
- Ask for it in the prompt, **or**
- Invoke `/<skill-name>` manually inside the stopped ticket's thread afterward.
