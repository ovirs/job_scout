# Triage Labels

The skills speak in terms of five canonical triage roles. This file maps those roles to the actual label strings used in this repo's issue tracker.

| Label in mattpocock/skills | Label in our tracker | Meaning                                  |
| -------------------------- | -------------------- | ---------------------------------------- |
| `needs-triage`             | `needs-triage`       | Maintainer needs to evaluate this issue  |
| `needs-info`               | `needs-info`         | Waiting on reporter for more information |
| `ready-for-agent`          | `ready-for-agent`    | Fully specified, ready for an AFK agent  |
| `ready-for-human`          | `ready-for-human`    | Requires human implementation            |
| `wontfix`                  | `wontfix`            | Will not be actioned                     |

When a skill mentions a role (e.g. "apply the AFK-ready triage label"), use the corresponding label string from this table.

Edit the "Label in our tracker" column to match whatever vocabulary you actually use.

## Autonomy mode labels (persistent, human-set)

Applied alongside `ready-for-agent` to control how far an autonomous driver takes a ticket. Agents never add or remove mode labels.

**One exception, approved by the user:** when `/dependabot-sweep` files an issue for a Dependabot PR whose CI fails because of the bump, and it can name the cause and the fix, it adds `full-send` with `ready-for-agent`. It never adds `full-send` anywhere else, and never removes a mode label.

| Label | Meaning |
| --- | --- |
| `full-send` | Implement, run cross-provider review loop, verify green CI, rebase & squash-merge |
| `full-stop` | Implement, run cross-provider review loop, verify green CI, then stop before merge |

**Fail-safe default:** A `ready-for-agent` issue carrying neither `full-send` nor `full-stop` is treated as `full-stop`. Never auto-merge without explicit `full-send`.

## Ticket-contract labels (set when filing)

These labels say what a ticket **must contain when it is filed**. Any agent filing a ticket reads the definition of each label it applies and writes the required sections into the ticket body. The labels add no working rules of their own: the sections become part of the ticket's spec, and the ticket is worked like any other under `docs/agents/autonomy-workflow.md`. The one exception is the `blocked-upstream` re-check procedure below, which runs only when the user explicitly asks for it.

Contract labels combine freely with each other, with mode labels and with `dependencies`. For example `blocked-upstream` + `security` + `dependencies` + `full-send`.

### `blocked-upstream`

The work is clear, but it cannot start until a third party ships something (a release, a fix, a removed pin). It is a state label: a `blocked-upstream` ticket is never dispatched (see `autonomy-workflow.md`), and it does not carry `ready-for-agent`.

**Filing requirements.** The body must include:

- **Unblocked when:** the exact upstream event that unblocks the work, plus a command anyone can run to check it. For example: "`@hey-api/shared` no longer pins `cross-spawn` to `7.0.6`. Check: `npm view @hey-api/shared@latest dependencies.cross-spawn`."

**Re-check procedure** (only when the user asks for a re-check of `blocked-upstream` tickets):

1. List them with `gh issue list --state open --label blocked-upstream`.
2. For each, run the **Unblocked when** check.
3. If the event has happened, and the ticket also carries `security`, confirm that its **Security floor** would still hold (for example, resolve the lockfile in a scratch checkout and run the floor's verification command). Only then swap `blocked-upstream` → `ready-for-agent` and comment what changed upstream.
4. Otherwise leave the labels alone and comment `Still blocked as of <YYYY-MM-DD>: <what the check showed>`. If the result is ambiguous, add `needs-human` and say what is unclear.

The re-check never implements the ticket and never touches mode labels.

### `security`

The ticket fixes, or must not undo, a known security advisory.

**Filing requirements.** The body must include:

- **Security floor:** written as an acceptance criterion. It lists each advisory (GHSA id, and the Dependabot alert number if there is one) and the versions that must hold after the change: a minimum (`cross-spawn >= 7.1.1`) or, when the fix was a deliberate downgrade, a maximum (`foo < 3.0.0 until <advisory> lists a fixed 3.x`). It also names the verification command and the expected result, for example "`npm ls cross-spawn --all`: every resolved copy is >= 7.1.1, and `npm audit` reports no advisory listed here".

Because the floor is an acceptance criterion, the implementer must show it holding in the PR evidence, and reviewers check it like any other criterion. A change that can only land by breaking the floor is a contradictory spec and escalates under the autonomy workflow's rules.

## Workflow lifecycle labels (agent-managed)

At most one lifecycle label should be active on an issue at a time.

| Label | Meaning |
| --- | --- |
| `agent-working` | A driver thread is implementing or reviewing this ticket |
| `ready-to-merge` | `full-stop` PR passed cross-provider review and CI; waiting for human merge |
| `needs-human` | Escalated to human (review deadlock, round cap, ambiguity, CI failure, or safety tripwire) |
| `awaiting-review` | Legacy `/work-ready` state: draft PR waiting for human review |
| `approved` | Legacy `/work-ready` state: human approved merge |

## Backlog / intake labels

| Label | Meaning |
| --- | --- |
| `idea` | Raw idea or improvement to explore later |

- **Capture:** Apply `--label idea` alone — do not add `needs-triage`, `ready-for-agent`, or autonomy mode labels. A short title and 1–2 sentence body is enough; no acceptance criteria or contract sections are required.
- **Dispatch & triage:** Never dispatched by autonomous workflows and excluded from `/triage`. Browse with `gh issue list --state open --label idea`.
- **Graduation:**
  - **Small idea:** Flesh out acceptance criteria on the same issue, then swap `idea` → `ready-for-agent` (plus a mode label if appropriate).
  - **Larger idea:** Brainstorm and spec (e.g. `/grill-me` → `/to-spec`), link `.scratch/<slug>/spec.md` in the issue body, remove `idea`, and attach implementation tickets as sub-issues (or convert it into a `wayfinder:map`).
