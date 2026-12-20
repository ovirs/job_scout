## Agent skills

### Issue tracker

Tickets are GitHub issues (use `gh`); specs and the finished architecture map stay as markdown under `.scratch/`. See `docs/agents/issue-tracker.md`.

### Triage labels

The five default triage labels, unchanged. See `docs/agents/triage-labels.md`.

When filing a ticket, read the definition of each label you apply in `docs/agents/triage-labels.md` and include the sections it requires.

### Domain docs

Single-context: one `GLOSSARY.md` and `docs/adr/` at the repo root. See `docs/agents/domain.md`.

### Autonomy workflow

Phase 2 ticket automation (`full-send` / `full-stop`, cross-provider review loop, safety tripwires, and model defaults) is defined in `docs/agents/autonomy-workflow.md`.

## Branches

Each ticket is implemented on its own branch, named `issue-<number>-<short-slug>` (for example `issue-1-walking-skeleton`) and created from `main` before any changes. Never commit ticket work to `main`.
