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

| Label | Meaning |
| --- | --- |
| `full-send` | Implement, run cross-provider review loop, verify green CI, rebase & squash-merge |
| `full-stop` | Implement, run cross-provider review loop, verify green CI, then stop before merge |

**Fail-safe default:** A `ready-for-agent` issue carrying neither `full-send` nor `full-stop` is treated as `full-stop`. Never auto-merge without explicit `full-send`.

## Workflow lifecycle labels (agent-managed)

At most one lifecycle label should be active on an issue at a time.

| Label | Meaning |
| --- | --- |
| `agent-working` | A driver thread is implementing or reviewing this ticket |
| `ready-to-merge` | `full-stop` PR passed cross-provider review and CI; waiting for human merge |
| `needs-human` | Escalated to human (review deadlock, round cap, ambiguity, CI failure, or safety tripwire) |
| `awaiting-review` | Legacy `/work-ready` state: draft PR waiting for human review |
| `approved` | Legacy `/work-ready` state: human approved merge |
