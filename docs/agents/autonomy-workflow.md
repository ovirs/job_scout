# Autonomy Workflow

Contract for autonomous ticket execution in this repository. Reusable orchestration skills (`/dispatch-ready`, `/drive-ticket`, `/full-send`, `/full-stop`) read this file for repo-specific settings, safety gates, and review rules.

## Execution Model & Concurrency

- **Per-Ticket Driver Thread:** One top-level T3 Code worktree thread per ticket (`issue-<n>-<short-slug>` branched from `origin/main`). The driver implements, tests, opens the PR, delegates cross-provider reviews, watches CI, and executes the terminal action.
- **Parallelism:** `max_parallel: 3` (up to 3 active tickets in parallel).
- **Chaining:** `auto_chain: false` (stop once the ticket reaches a terminal state; do not auto-dispatch newly unblocked tickets).
- **Never dispatch `blocked-upstream`:** a ticket labelled `blocked-upstream` is never dispatched or driven, even if it also carries `ready-for-agent`. Only the re-check procedure in `docs/agents/triage-labels.md` moves it on.

## Default Models

| Role | Provider (`providerInstanceId` / `instanceId`) | Model | Options |
| --- | --- | --- | --- |
| Driver / Implementer | `claudeAgent` | `claude-opus-5-6` | `{"effort": "high"}` |
| Reviewer 1 | `antigravity` | `gemini-4-neon` | `{"thought_level": "high"}` |
| Reviewer 2 | `codex` | `gpt-6.3-astra` | `{"reasoningEffort": "high"}` |

Both reviewers form the **review panel** and run together in every review round (see Cross-Provider Review Protocol).

Overrides are allowed only when explicitly requested by the user for a run. Never silently switch providers or models if any configured target is unavailable—stop and report instead.

## Autonomy Modes

Mode labels are persistent and human-set (see `docs/agents/triage-labels.md`). Agents never add or remove mode labels, with one exception: `/dependabot-sweep` adds `full-send` to the issues it files (see **Dependabot PRs**).

| Mode | Trigger | Terminal action (after review approval + green CI) |
| --- | --- | --- |
| `full-send` | Issue carries `full-send` (or explicit `/full-send`) | Rebase onto `origin/main` if needed, verify green CI on the reviewed SHA, squash-merge, delete branch, remove `agent-working` |
| `full-stop` | Issue carries `full-stop`, or carries **neither** mode label (fail-safe default), or explicit `/full-stop` | Mark PR ready for review, swap `agent-working` → `ready-to-merge`, post generic handoff summary (plus optional post-hook), unwatch PR, and stop before merge |

## Before Implementation

Before editing, the driver records a brief design note in the implementation thread. A sentence about the intended behavior and test is enough for routine work. For riskier work, identify the invariants, affected paths and state transitions, the design decision and how tests will exercise likely failures. This adds no approval step.

## Cross-Provider Review Protocol

- **Round = one pass by the whole panel over a single `headSha`.** Every reviewer in the panel (see Default Models) reviews the same `headSha` in parallel, independently, in the same round. The driver waits for **all** panel reviewers to finish before acting, then fixes once. Reviewers never run as separate sequential rounds.
- **Fresh reviewer per round:** Every review or re-check is a brand-new `delegate_task` (`role: "review"`) per panel reviewer. Never reuse an earlier reviewer thread (`t3_thread_send`).
- **Re-review after any fix:** After any commit that moves `headSha`, the next round re-runs **every** panel reviewer. An approval only covers the `headSha` it was posted against.
- **Round approval:** A round approves only if **every** panel reviewer returns `verdict: APPROVE` and `blockers: 0` on that round's `headSha`. Any `REQUEST_CHANGES` means the round did not approve.
- **Max rounds:** `5` (rounds, not reviewer runs: a two-reviewer round counts once).
- **Findings from multiple reviewers:** The driver merges findings across the panel and deduplicates Blockers raised by more than one reviewer. Each reviewer's Blockers stay open until that reviewer approves.
- **Deadlock early exit:** If the exact same `Blocker` from the same reviewer remains unresolved across two consecutive rounds (e.g., driver pushes back in round `k` and that reviewer still insists on the same Blocker in round `k+1`), stop immediately—do not burn remaining rounds—and escalate to `needs-human`.
- **Reviewer conflict:** If two panel reviewers give contradictory Blockers (one requires a change the other objects to), do not pick a winner: escalate to `needs-human` immediately.
- **Design check after blocked rounds 2–4.** After the full panel responds, apply approval and immediate escalation rules first. Before fixing, compare the deduplicated Blockers with previous rounds, fixes and design decisions. Record a brief conclusion in the driver thread. Fix independent defects normally.
- **Reopen the design only when** related defects recur, a fix causes a regression, or new evidence undermines the design. Revisit the underlying rule across affected paths, consider a simpler design and test the class of failures together. Keep the round count. A blocked round 5 goes directly to escalation.
- **Three review axes** (extending `/code-review`, keeping axes separate so one cannot mask another):
  1. **Spec:** Missing/partial requirements, wrong behavior vs issue/spec, or unrequested scope creep. Quote the spec line for each finding.
  2. **Standards:** Violations of repo docs, `GLOSSARY.md`, `docs/adr/`, or the Fowler smell baseline (repo standards always override baseline smells; skip anything ruff/mypy/tsc already enforces).
  3. **Correctness & Safety:** Bugs, edge cases, missing tests for acceptance criteria, security issues, migration safety, or broken ETL/Airflow DAG contracts.
- **Severity tiers:**
  - `Blocker`: Must be fixed—or resolved via evidence-backed technical pushback—before approval.
  - `Nit`: Optional improvement or style preference. Never blocks approval. **No new Nits may be introduced after Round 1** unless caused directly by new code in a fix commit.
- **Structured PR comment format:** Because all local agents share one GitHub account (GitHub rejects self-approval reviews), every review round MUST be posted as a PR comment containing this machine-readable header on line 1. Each panel reviewer posts **exactly one** comment per round (no retries that create duplicates); both comments share the same `<N>` and `head`, and are told apart by `model`:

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
2. For **each** panel reviewer (one per configured model), the latest reviewer delegate output **and** its posted PR comment for the current `headSha` explicitly contain `verdict: APPROVE` and `blockers: 0`. A missing comment, or a comment for an older `headSha`, from any panel reviewer fails the gate.
3. `pull_request_read` confirms all CI checks are passing on that exact `headSha` and the PR is mergeable/conflict-free against `main`.
4. `pull_request_merge` is called with `method: "squash"` and `expectedHeadSha` set to that verified SHA.

If CI fixes or rebase conflict resolutions move `headSha` after approval, run **one fresh panel round** (every panel reviewer) on the new delta before merging (counts as one round toward the 5-round cap).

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
- Reviewer conflict (panel reviewers give contradictory Blockers)
- Ambiguous or contradictory ticket specification (use `needs-info` if before implementation, `needs-human` if a PR already exists)
- CI still fails after 2 fix attempts
- Non-trivial rebase conflict against `origin/main`
- Any one-way-door tripwire fires on a `full-send` PR

**Escalation procedure:**
1. Swap `agent-working` → `needs-human` on the issue (never touch mode labels).
2. Post a concise PR comment summarizing: why it escalated, each model's position (if a review deadlock or reviewer conflict), and the exact decision needed from the human.
3. Call `unwatch_pull_request` (if watching) and stop.

## Dependabot PRs (`/dependabot-sweep`)

Dependabot's weekly version-update PRs are already implemented, so they skip the ticket flow. **The review panel reviews what agents write; CI checks what Dependabot writes.** `/dependabot-sweep` takes each open Dependabot PR to one outcome:

| Outcome | When |
| --- | --- |
| Squash-merge (`expectedHeadSha`) | Guards pass, CI green on that head SHA, and the bump is patch/minor, a tooling or type-only major, or a runtime major whose breaking changes do not touch untested code we use |
| File an issue | CI fails because of the bump. Labels: `dependencies`, the ecosystem label, and `ready-for-agent` + `full-send` when the diagnosis is confident (`needs-triage` only when it is not). The fix is then driven as a normal ticket, with the review panel. |
| Escalate (`needs-human` on the PR) | A guard fails, the PR bumps GitHub Actions (a tripwire), a runtime major touches untested code, or a failure cannot be attributed |

Guards: the PR and every commit come from Dependabot; only `package.json`, `package-lock.json`, `pyproject.toml` and `uv.lock` change; lockfile sources stay on `registry.npmjs.org` and `pypi.org`. The sweep never runs the review panel, never pushes to a Dependabot branch, and processes PRs one at a time. The full procedure is the skill itself.

## Optional Post-Handoff Hook

`/drive-ticket` and `full-stop` stay completely generic. To run a topic-specific walkthrough or check at the end of a `full-stop` handoff (for example, `/learn-airflow`), either:

- Pass `--post-hook <skill-name>` when invoking `/dispatch-ready`, `/drive-ticket`, or `/full-stop`, **or**
- Ask for it in the prompt, **or**
- Invoke `/<skill-name>` manually inside the stopped ticket's thread afterward.
