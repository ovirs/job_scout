"""PROTOTYPE, throwaway: the Evaluation model check, second batch (#107).

Does Sonnet 5.5 hold up against Opus 5.5 at medium on 10 more postings? Runs the batch 1
script's Evaluation (the app's prompt, adapters, Evidence Match check and hard gate, the
user's current inputs from the app DB) on 10 more postings from the #98 cache with 3 setups,
plus Sonnet 5.5 at high on batch 1's 10 postings, then compares all 20 against the reference.

Batch 1's results are read from `batch-1-data/` (copied from the batch 1 worktree, never
written). This batch's go to the git-ignored `evaluation-model-comparison-data/`, never to the
app DB.

  python evaluation_model_comparison_batch_2.py pilot    # posting 1 on the 3 setups, then projects the cost
  python evaluation_model_comparison_batch_2.py run      # the rest, if the pilot projects under budget
  python evaluation_model_comparison_batch_2.py report   # all 20 against the reference, write report-batch-2.md

Run it with the backend's venv: webapp/backend/.venv/bin/python.
"""

import asyncio
import json
import sys

import evaluation_model_comparison as b1
from job_scout.llm.interface import ModelChoice
from job_scout.prompts import EVALUATION

BATCH_1_RESULTS = b1.HERE / "batch-1-data" / "results.jsonl"
LABELS_98 = b1.CACHE_98.parent / "labels.json"

BATCH_1 = list(b1.POSTINGS)
# Approved by the user; the first is the pilot
BATCH_2 = [
    "own#6",  # CNN Staff Data Architect: interesting, Triaged interested; Airflow, Dagster
    "own#8",  # Airbnb Data Authoring: interesting, Triaged interested
    "own#13",  # Datasite: interesting, Triaged interested
    "own#9",  # Rhino Staff Engineer, Data: interesting; Airflow, Prefect, BigQuery
    "own#14",  # 9amHealth Staff Data Engineer: interesting; Spark, Airflow
    "greenhouse/addepar1#102",  # interesting; Spark, data lake
    "greenhouse/justworks#78",  # interesting; Kafka
    "ashby/ramp#146",  # interesting, clean
    "greenhouse/humaninterest#50",  # not interesting; Kafka, Airflow, lakehouse
    "own#1",  # MyFitnessPal: not interesting, Triaged ignored; Kafka, Airflow
]
ALL = BATCH_1 + BATCH_2
b1.POSTINGS = ALL  # b1.postings() reads the texts of these

REFERENCE = b1.REFERENCE
REPEAT = b1.REPEAT  # batch 1 only: the reference's noise
SETUPS = [
    ModelChoice("anthropic", "claude-opus-5-5", "medium"),
    ModelChoice("anthropic", "claude-sonnet-5-5", "medium"),
    ModelChoice("anthropic", "claude-sonnet-5-5", "high"),
]
BUDGET = 5.0  # USD, Anthropic, a hard stop for this batch
UNKNOWN_CALL = 0.15  # the guard's estimate for a setup not yet seen

# Postings the user ruled break a Deal Breaker, so a setup must skip them: batch 1's #98 labels,
# plus the ruling that Reddit violates the Kafka/Spark Deal Breaker. In batch 2 the user ruled
# that neither "not interesting" posting must be skipped: Human Interest's orchestration Deal
# Breaker is unknown by its wording (maybe is fair, apply is not), and MyFitnessPal breaks none
# (passed over for its martech stack, which every setup flagged).
UNWANTED = {"greenhouse/pinterest#115", "lever/aledade#45", "greenhouse/reddit#174"}


def name(choice):
    return b1.setup_name(choice)


def batch_1_results():
    return [json.loads(line) for line in BATCH_1_RESULTS.read_text().splitlines() if line.strip()]


def everything():
    return batch_1_results() + b1.load_results()


def per_call(results):
    out = {}
    for r in results:
        cost = sum(a["usage"]["cost"] for a in r["attempts"] if a["usage"])
        out[r["setup"]] = max(out.get(r["setup"], 0), cost)
    return out


def todo(results):
    done = {(r["posting"], r["setup"]) for r in results}
    return [(pid, c) for pid in BATCH_2 + BATCH_1 for c in SETUPS if (pid, name(c)) not in done]


def projection():
    """This batch's spend so far, and the projected cost of what is left (most expensive call seen)."""
    results = everything()
    estimate = per_call(results)
    spent = b1.spent(b1.load_results())["anthropic"]
    rest = sum(estimate.get(name(c), UNKNOWN_CALL) for _, c in todo(results))
    return spent, rest


async def run(pids):
    owner_id, by_kind, sets = b1.current_inputs()
    versions = b1.versions_of(by_kind, sets)
    results = everything()
    # All setups for a posting use the same versions, across both batches
    for r in results:
        if r["versions"] != versions:
            sys.exit(f"The user inputs changed since {r['posting']} was run: {r['versions']} -> {versions}")
    key = b1.api_keys()["anthropic"]
    texts = b1.postings()
    estimate = per_call(results)
    total = {"spent": b1.spent(b1.load_results())["anthropic"]}

    def guard(choice):
        if total["spent"] + estimate.get(name(choice), UNKNOWN_CALL) > BUDGET:
            raise b1.OverBudget(f"anthropic would pass ${BUDGET}: spent ${total['spent']:.2f}")

    print(f"versions: {versions}; prompt {EVALUATION.version}")
    for pid, choice in todo(results):
        if pid not in pids:
            continue
        if b1.versions_of(*b1.current_inputs()[1:]) != versions:
            sys.exit("The user inputs changed mid-run")
        record = await b1.evaluate(choice, key, owner_id, pid, texts[pid], by_kind, sets, versions, guard)
        total["spent"] += sum(a["usage"]["cost"] for a in record["attempts"] if a["usage"])
    print(f"spent this batch: anthropic ${total['spent']:.3f}")


def step_pilot():
    asyncio.run(run(BATCH_2[:1]))
    estimate = per_call(everything())
    print("\nPer Evaluation, most expensive seen:")
    for c in SETUPS:
        print(f"  {name(c):38} ${estimate.get(name(c), 0):.4f}")
    spent, rest = projection()
    verdict = "under" if spent + rest < BUDGET else "OVER"
    print(f"Spent ${spent:.2f}, projected for the rest ${rest:.2f}: {verdict} the ${BUDGET:.0f} budget")


def step_run():
    if not any(r["posting"] == BATCH_2[0] for r in b1.load_results()):
        sys.exit("Run the pilot first")
    spent, rest = projection()
    if spent + rest >= BUDGET:
        sys.exit(f"Projected over budget: spent ${spent:.2f} + ${rest:.2f}")
    try:
        asyncio.run(run(set(ALL)))
    except b1.OverBudget as error:
        sys.exit(f"Stopped: {error}")


# ---- the comparison ----


def compare(by, setup, pids, limits):
    """The batch 1 measures for one setup against the reference over `pids`, with `limits`
    (shifts, recommendation differences, score within ±1) scaled to the posting count."""
    flips = shifts = rec_diff = apply_skip = within1 = over2 = failures = missing = 0
    ref_failures = sum(1 for pid in pids if (pid, REFERENCE) in by
                       for a in by[(pid, REFERENCE)]["attempts"] if "failure" in a)
    xs, ys, gaps, costs, steady, output = [], [], [], [], [], []
    for pid in pids:
        r, ref = by.get((pid, setup)), by.get((pid, REFERENCE))
        if r is None or ref is None:
            missing += 1
            continue
        failures += sum(1 for a in r["attempts"] if "failure" in a)
        costs.append(sum(a["usage"]["cost"] for a in r["attempts"] if a["usage"]))
        steady.append(b1.steady_cost(r))
        if r["attempts"][-1]["usage"]:
            output.append(r["attempts"][-1]["usage"]["tokens"]["output"])
        if r["final"] is None or ref["final"] is None:
            missing += 1
            continue
        mine, theirs = b1.verdicts(r["final"]), b1.verdicts(ref["final"])
        for db, v in theirs.items():
            pair = {v, mine.get(db)}
            if pair == {"clear", "violated"}:
                flips += 1
            elif len(pair) == 2 and "unknown" in pair:
                shifts += 1
        a, b = r["final"]["recommendation"], ref["final"]["recommendation"]
        rec_diff += a != b
        apply_skip += {a, b} == {"apply", "skip"}
        s, t = r["final"]["result"]["score"], ref["final"]["result"]["score"]
        gaps.append(abs(s - t))
        within1 += abs(s - t) <= 1
        over2 += abs(s - t) > 2
        xs.append(s)
        ys.append(t)
    max_shifts, max_rec, min_within1 = limits
    acceptable = (missing == 0 and flips == 0 and shifts <= max_shifts and rec_diff <= max_rec
                  and apply_skip == 0 and within1 >= min_within1 and over2 == 0 and failures <= ref_failures)
    mean = lambda xs: sum(xs) / len(xs) if xs else float("nan")  # noqa: E731
    return {
        "setup": setup, "compared": len(xs), "missing": missing, "flips": flips, "shifts": shifts,
        "rec_diff": rec_diff, "apply_skip": apply_skip, "within1": within1, "over2": over2,
        "mean_gap": mean(gaps), "tau": b1.kendall_tau_b(xs, ys) if len(xs) > 1 else float("nan"),
        "failures": failures, "cost": mean(costs), "steady100": 100 * mean(steady), "output": mean(output),
        "acceptable": None if setup == REFERENCE else acceptable,
    }


def judged(by, setup, pids, labels):
    """The user's judgement: interesting postings skipped, unwanted postings not skipped."""
    skipped_interesting, kept_unwanted = [], []
    for pid in pids:
        r = by.get((pid, setup))
        if not r or not r["final"]:
            continue
        rec = r["final"]["recommendation"]
        if labels.get(pid) == "interesting" and rec == "skip":
            skipped_interesting.append(r["company"])
        if pid in UNWANTED and rec != "skip":
            kept_unwanted.append(f"{r['company']} ({rec})")
    return skipped_interesting, kept_unwanted


def table(rows, title):
    lines = [f"### {title}", "",
             "| Setup | DB flips | Unknown shifts | Rec differs | apply↔skip | Score ±1 | Off >2 | Mean gap | Kendall τ | Failures | Output tokens | $/Eval measured | $/100 warm cache | Acceptable |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for row in rows:
        ok = "reference" if row["acceptable"] is None else ("**yes**" if row["acceptable"] else "no")
        if row["missing"]:
            ok += f" ({row['missing']} missing)"
        lines.append(
            f"| {row['setup']} | {row['flips']} | {row['shifts']} | {row['rec_diff']} | {row['apply_skip']} "
            f"| {row['within1']}/{row['compared']} | {row['over2']} | {row['mean_gap']:.1f} | {row['tau']:.2f} "
            f"| {row['failures']} | {row['output']:.0f} | {row['cost']:.4f} | {row['steady100']:.2f} | {ok} |")
    return lines + [""]


def disagreement(by, pid):
    finals = [by[(pid, name(c))]["final"] for c in SETUPS if (pid, name(c)) in by]
    finals = [f for f in finals if f]
    if not finals:
        return 0
    recs = len({f["recommendation"] for f in finals})
    scores = [f["result"]["score"] for f in finals]
    splits = sum(len({b1.verdicts(f).get(db) for f in finals}) - 1 for db in b1.verdicts(finals[0]))
    return (recs - 1) * 4 + (max(scores) - min(scores)) + splits


def step_report():
    results = everything()
    by = {(r["posting"], r["setup"]): r for r in results}
    labels = json.loads(LABELS_98.read_text())["focus"]
    names = [name(c) for c in SETUPS]
    lines = ["# Evaluation model check, second batch: report (PROTOTYPE, local only)", ""]
    lines += [f"Run dates: {', '.join(sorted({r['run_date'] for r in results}))}. "
              f"Prompts: {', '.join(sorted({r['prompt_version'] for r in results}))}. "
              f"Input versions: {'; '.join(sorted({json.dumps(r['versions']) for r in results}))}.", ""]
    lines += ["## Against Opus 5.5 at medium", "",
              "Limits over 20 (batch 1's doubled): no flips, at most 4 unknown shifts, at most 2 recommendations "
              "differ and never apply↔skip, score within ±1 on at least 16, none off by more than 2, failures no "
              "more than the reference. Over 10, batch 1's own limits (2, 1, 8).", ""]
    lines += table([compare(by, n, ALL, (4, 2, 16)) for n in names], "All 20 postings")
    lines += table([compare(by, n, BATCH_1, (2, 1, 8)) for n in names + [REPEAT]],
                   "Batch 1's 10, with the reference's own repeat as its noise")
    lines += table([compare(by, n, BATCH_2, (2, 1, 8)) for n in names], "Batch 2's 10")

    lines += ["## The user's judgement", "",
              f"Unwanted (must skip): {', '.join(sorted(UNWANTED))}. Interesting: the #98 focus labels.", ""]
    for n in names + [REPEAT]:
        pids = BATCH_1 if n == REPEAT else ALL
        skipped, kept = judged(by, n, pids, labels)
        lines.append(f"- **{n}** ({len(pids)} postings): skipped interesting: {', '.join(skipped) or 'none'}; "
                     f"did not skip unwanted: {', '.join(kept) or 'none'}")
    lines.append("")

    lines += ["## Per posting: recommendation and score", ""]
    cols = names + [REPEAT]
    lines += ["| Posting | Label | " + " | ".join(c.split("/", 1)[1] for c in cols) + " |",
              "|---|---|" + "---|" * len(cols)]
    for pid in ALL:
        cells = []
        for c in cols:
            r = by.get((pid, c))
            if r is None:
                cells.append("–")
            elif r["final"] is None:
                cells.append("FAILED")
            else:
                f = r["final"]
                v = "".join({"clear": "c", "violated": "V", "unknown": "?"}[x] for _, x in sorted(b1.verdicts(f).items()))
                cells.append(f"{f['recommendation']} {f['result']['score']} [{v}]")
        company = next((r["company"] for r in results if r["posting"] == pid), pid)
        label = labels.get(pid, "?") + (", unwanted" if pid in UNWANTED else "")
        lines.append(f"| {pid} ({company}) | {label} | " + " | ".join(cells) + " |")
    lines += ["", "Deal Breaker verdicts in brackets, in id order: c clear, V violated, ? unknown.", ""]

    lines += ["## Failures", ""]
    for r in results:
        if r["setup"] in cols:
            for a in r["attempts"]:
                if "failure" in a:
                    lines.append(f"- {r['setup']} on {r['posting']}, attempt {a['attempt']}: "
                                 f"{a['failure']['kind']}: {a['failure']['reason']}")
    lines += ["", "## Where the 3 setups disagree: flags and summaries side by side", ""]
    ranked = [p for p in sorted(ALL, key=lambda p: -disagreement(by, p)) if disagreement(by, p) > 0][:8]
    for pid in ranked:
        ref = by.get((pid, REFERENCE))
        lines += [f"### {pid}: {ref['company'] if ref else ''} / {ref['title'] if ref else ''} "
                  f"(label: {labels.get(pid, '?')}{', unwanted' if pid in UNWANTED else ''})", ""]
        for n in names:
            r = by.get((pid, n))
            if not r or not r["final"]:
                continue
            f, res = r["final"], r["final"]["result"]
            lines += [f"**{n}**: {f['recommendation']} (LLM said {f['llm_recommendation']}), score {res['score']}", "",
                      f"> {res['summary']}", ""]
            for v in res["deal_breaker_verdicts"]:
                lines.append(f"- DB {v['deal_breaker_id']} {v['verdict']}: {v['explanation']}")
            for colour in ("red", "green"):
                for flag in res[f"{colour}_flags"]:
                    lines.append(f"- {colour}: {flag['point']}")
            lines.append("")
    b1.OUT.mkdir(exist_ok=True)
    out = b1.OUT / "report-batch-2.md"
    out.write_text("\n".join(lines))
    print("\n".join(lines[: lines.index("## Per posting: recommendation and score")]))
    print(f"\nFull report: {out}")


# The app shows Deal Breakers by position; these are their database ids
DEAL_BREAKERS = {2: "Kafka/Spark", 3: "Orchestration", 4: "Data lake"}


def step_flags():
    """All 20 postings, the 3 setups side by side: summary, verdicts, red and green flags with
    their evidence. A local HTML page, never committed: it quotes the user's profile."""
    from html import escape

    results = everything()
    by = {(r["posting"], r["setup"]): r for r in results}
    labels = json.loads(LABELS_98.read_text())["focus"]
    names = [name(c) for c in SETUPS]
    rec_colour = {"apply": "#1a7f37", "maybe": "#9a6700", "skip": "#cf222e"}
    verdict_colour = {"clear": "#1a7f37", "unknown": "#9a6700", "violated": "#cf222e"}

    def flags(res, colour):
        items = []
        for f in res[f"{colour}_flags"]:
            quotes = "".join(f"<q>{escape(quote)}</q>" for quote in f["evidence"])
            items.append(f"<li>{escape(f['point'])}{quotes}</li>")
        return f"<h4 class={colour}>{colour.title()} flags ({len(items)})</h4><ul>{''.join(items)}</ul>"

    def column(pid, setup):
        r = by.get((pid, setup))
        if not r or not r["final"]:
            return "<td>–</td>"
        f, res = r["final"], r["final"]["result"]
        rec = f["recommendation"]
        verdicts = "".join(
            f"<li><span style='color:{verdict_colour[v['verdict']]}'><b>{DEAL_BREAKERS.get(v['deal_breaker_id'], v['deal_breaker_id'])}: "
            f"{v['verdict']}</b></span> {escape(v['explanation'])}</li>" for v in res["deal_breaker_verdicts"])
        said = "" if f["llm_recommendation"] == rec else f" (LLM said {f['llm_recommendation']})"
        return (f"<td><div class=head><b style='color:{rec_colour[rec]}'>{rec}</b> · score {res['score']}{said}</div>"
                f"<p class=summary>{escape(res['summary'])}</p><h4>Deal Breakers</h4><ul>{verdicts}</ul>"
                f"{flags(res, 'red')}{flags(res, 'green')}</td>")

    sections = []
    for i, pid in enumerate(ALL, 1):
        ref = by.get((pid, REFERENCE))
        label = labels.get(pid, "?") + (", must skip" if pid in UNWANTED else "")
        sections.append(
            f"<section id=p{i}><h2>{i}. {escape(ref['company'])}: {escape(ref['title'])}</h2>"
            f"<p class=meta>{escape(pid)} · batch {1 if pid in BATCH_1 else 2} · your label: <b>{escape(label)}</b></p>"
            "<table><tr>" + "".join(f"<th>{n.split('/', 1)[1]}</th>" for n in names) + "</tr><tr>"
            + "".join(column(pid, n) for n in names) + "</tr></table></section>")
    index = "".join(
        f"<li><a href=#p{i}>{escape(by[(pid, REFERENCE)]['company'])}</a> <small>({escape(labels.get(pid, '?'))}: "
        + " / ".join(by[(pid, n)]["final"]["recommendation"] if by.get((pid, n), {}).get("final") else "–" for n in names)
        + ")</small></li>" for i, pid in enumerate(ALL, 1))
    page = f"""<!DOCTYPE html><html><head><meta charset=utf-8><title>Evaluation flags, side by side (PROTOTYPE, local only)</title>
<style>
body{{font:14px/1.45 system-ui,sans-serif;margin:24px;color:#1f2328;background:#fff}}
h1{{font-size:20px}} h2{{font-size:17px;margin:32px 0 4px;border-top:2px solid #d0d7de;padding-top:16px}}
h4{{margin:12px 0 4px;font-size:13px}} h4.red{{color:#cf222e}} h4.green{{color:#1a7f37}}
table{{width:100%;border-collapse:collapse;table-layout:fixed}} th{{text-align:left;background:#f6f8fa;padding:6px 8px;position:sticky;top:0}}
td{{vertical-align:top;padding:8px;border-left:1px solid #d0d7de}} td:first-child{{border-left:0}}
ul{{margin:0;padding-left:18px}} li{{margin:3px 0}} q{{display:block;color:#59636e;font-size:12px;font-style:italic;margin-top:1px}}
q::before,q::after{{content:''}} .summary{{background:#f6f8fa;padding:6px 8px;border-radius:4px}} .meta{{color:#59636e;margin:0 0 8px}}
.head{{font-size:15px}} ol{{columns:2}} @media (prefers-color-scheme:dark){{body{{background:#0d1117;color:#e6edf3}}
th,.summary{{background:#161b22}} q,.meta{{color:#9198a1}} td,h2{{border-color:#30363d}}}}
</style></head><body>
<h1>Evaluation flags, side by side: all 20 postings</h1>
<p>Columns: {' · '.join(n.split('/', 1)[1] for n in names)}. Opus at medium is the reference. Deal Breakers are named by subject.
Each flag's evidence quote is shown under it in grey. Prompt {EVALUATION.version}; the user inputs as in both batches.</p>
<ol>{index}</ol>{''.join(sections)}</body></html>"""
    b1.OUT.mkdir(exist_ok=True)
    out = b1.OUT / "flags-side-by-side.html"
    out.write_text(page)
    print(out)


if __name__ == "__main__":
    steps = {"pilot": step_pilot, "run": step_run, "report": step_report, "flags": step_flags}
    if len(sys.argv) != 2 or sys.argv[1] not in steps:
        sys.exit(__doc__)
    steps[sys.argv[1]]()
