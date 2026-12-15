"""PROTOTYPE, throwaway: the Evaluation model check (#106).

Which model and effort produce Evaluations acceptably close to Claude Opus 5.5 at medium?
Runs the app's own Evaluation (prompt, adapters, Evidence Match check, hard gate) on 10
postings from the #98 cache with 8 setups, against the user's current Career Profile,
Preferences and Deal Breakers read from the app DB (`docker compose up -d db`).

Results go to the git-ignored `evaluation-model-comparison-data/` and never to the app DB.

  python evaluation_model_comparison.py pilot    # posting 1 on all 8 setups, then projects the cost
  python evaluation_model_comparison.py run      # the other 9, if the pilot projects under budget
  python evaluation_model_comparison.py report   # compare against the reference, write report.md

Run it with the backend's venv: webapp/backend/.venv/bin/python.
"""

import asyncio
import json
import os
import subprocess
import sys
import time
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
MAIN = next(p for p in (REPO, REPO.parents[2]) if (p / "webapp/backend/.venv").exists())
sys.path.insert(0, str(REPO / "webapp/backend/src"))
os.environ.setdefault("DATABASE_URL", "postgresql://unused@localhost/unused")

import anthropic.resources.messages.messages as anthropic_messages  # noqa: E402
import google.genai.models as genai_models  # noqa: E402

from job_scout.evaluations import domain as evaluations  # noqa: E402
from job_scout.evaluations.models import Evaluation  # noqa: E402
from job_scout.llm import providers  # noqa: E402
from job_scout.llm.interface import Failure, ModelChoice  # noqa: E402
from job_scout.posting_text import PostingText  # noqa: E402
from job_scout.prompts import EVALUATION  # noqa: E402
from job_scout.user_inputs.models import (  # noqa: E402
    DealBreakerSetItem,
    DealBreakerSetVersion,
    DocumentVersion,
)

OUT = HERE / "evaluation-model-comparison-data"
RESULTS = OUT / "results.jsonl"
CACHE_98 = MAIN / (
    ".claude/worktrees/screening-threshold-check/.scratch/job-scout-phase-2/prototypes/"
    "screening-threshold-data/focus.json"
)
DB_CONTAINER = "job_scout-db-1"

# Approved by the user; the first is the pilot
POSTINGS = [
    "own#7",  # Ro, clear match
    "own#15",  # Siro, clear match
    "greenhouse/brex#262",  # clear match
    "own#4",  # Perplexity Backend Platform, borderline
    "greenhouse/coinbase#221",  # borderline
    "greenhouse/sigmacomputing#58",  # borderline
    "own#12",  # Function Health Data Platform, borderline
    "greenhouse/pinterest#115",  # likely Deal Breaker
    "lever/aledade#45",  # likely Deal Breaker
    "greenhouse/reddit#174",  # likely Deal Breaker
]

REFERENCE = "anthropic/claude-opus-5-5/medium"
# A second run of the reference, to see how much it disagrees with itself
REPEAT = "anthropic/claude-opus-5-5/medium (repeat)"
SETUPS = [
    ModelChoice("anthropic", "claude-opus-5-5", "low"),
    ModelChoice("anthropic", "claude-opus-5-5", "medium"),
    ModelChoice("anthropic", "claude-sonnet-5-5", "low"),
    ModelChoice("anthropic", "claude-sonnet-5-5", "medium"),
    ModelChoice("google", "gemini-4-neon", "low"),
    ModelChoice("google", "gemini-4-neon", "medium"),
    ModelChoice("google", "gemini-4-hydrogen", "low"),
    ModelChoice("google", "gemini-4-hydrogen", "medium"),
]

# Published Standard prices, USD per 1M tokens, checked 2026-12-15:
# Anthropic from the Claude API reference; Google from aistudio.google.com/docs/pricing
PRICES = {
    "claude-opus-5-5": {"input": 4.00, "cache_write": 5.00, "cache_read": 0.20, "output": 20.00},
    "claude-sonnet-5-5": {"input": 2.00, "cache_write": 2.50, "cache_read": 0.10, "output": 10.00},
    "gemini-4-neon": {"input": 3.00, "cache_read": 0.15, "output": 15.00},
    "gemini-4-hydrogen": {"input": 1.50, "cache_read": 0.075, "output": 7.50},
}
BUDGET = {"anthropic": 10.0, "google": 10.0}  # USD, hard stops
ATTEMPTS = 3  # as the app's queue: an error or a failed check is retried, a rejection is not
RETRY_WAIT = 30


def setup_name(choice):
    return f"{choice.provider}/{choice.model}/{choice.effort}"


# ---- usage: the adapters drop it, so catch each SDK response on its way back ----

LAST_RESPONSE = {}


def _wrap(cls, name, provider):
    original = getattr(cls, name)

    async def wrapped(self, *args, **kwargs):
        response = await original(self, *args, **kwargs)
        LAST_RESPONSE[provider] = response
        return response

    setattr(cls, name, wrapped)


_wrap(anthropic_messages.AsyncMessages, "create", "anthropic")
_wrap(genai_models.AsyncModels, "generate_content", "google")


def usage_of(provider, model):
    response = LAST_RESPONSE.pop(provider, None)
    if response is None:
        return None
    price = PRICES[model]
    if provider == "anthropic":
        u = response.usage
        usage = {
            "input": u.input_tokens,
            "cache_write": u.cache_creation_input_tokens or 0,
            "cache_read": u.cache_read_input_tokens or 0,
            "output": u.output_tokens,  # thinking included
        }
        cost = sum(usage[k] * price[k] for k in usage) / 1e6
    else:
        u = response.usage_metadata
        cached = u.cached_content_token_count or 0
        usage = {
            "input": (u.prompt_token_count or 0) - cached,
            "cache_read": cached,
            "output": (u.candidates_token_count or 0) + (u.thoughts_token_count or 0),
            "thinking": u.thoughts_token_count or 0,
        }
        cost = (
            usage["input"] * price["input"]
            + usage["cache_read"] * price["cache_read"]
            + usage["output"] * price["output"]
        ) / 1e6
    return {"tokens": usage, "cost": round(cost, 6)}


# ---- the app DB, read only ----


def sql_json(query):
    out = subprocess.run(
        ["docker", "exec", DB_CONTAINER, "psql", "-U", "job_scout", "-d", "job_scout", "-At", "-c", query],
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    return json.loads(out) if out else None


def current_inputs():
    """The owner, and the current versions of the user's inputs, as the app reads them."""
    docs = sql_json("""select json_agg(d) from (select distinct on (kind) id, owner_id, kind, number, text
        from document_versions where kind in ('career-profile', 'preferences') order by kind, number desc) d""")
    by_kind = {d["kind"]: d for d in docs}
    sets = sql_json("""select json_build_object('id', v.id, 'number', v.number, 'owner_id', v.owner_id,
        'items', (select json_agg(json_build_object('deal_breaker_id', i.deal_breaker_id, 'text', i.text)
                  order by i.deal_breaker_id) from deal_breaker_set_items i where i.set_version_id = v.id))
        from deal_breaker_set_versions v order by v.number desc limit 1""")
    owners = {by_kind["career-profile"]["owner_id"]} | {d["owner_id"] for d in docs}
    if sets:
        owners.add(sets["owner_id"])
    assert len(owners) == 1, f"expected one owner, found {owners}"
    return owners.pop(), by_kind, sets


def versions_of(by_kind, sets):
    return {
        "career_profile": [by_kind["career-profile"]["id"], by_kind["career-profile"]["number"]],
        "preferences": [by_kind["preferences"]["id"], by_kind["preferences"]["number"]] if "preferences" in by_kind else None,
        "deal_breakers": [sets["id"], sets["number"]] if sets else None,
    }


def api_keys():
    rows = sql_json("select json_object_agg(provider, api_key) from provider_keys")
    return {p: rows[p] for p in ("anthropic", "google")}


def postings():
    """Each chosen posting's text: own postings from the app DB, the rest from the #98 cache."""
    cache = {j["id"]: j for j in json.loads(CACHE_98.read_text())}
    own_ids = [int(p.split("#")[1]) for p in POSTINGS if p.startswith("own#")]
    rows = sql_json(f"""select json_object_agg('own#' || id, json_build_object('title', title,
        'company', company, 'location_text', location_text, 'description', description))
        from job_postings where id in ({",".join(map(str, own_ids))})""")
    out = {}
    for pid in POSTINGS:
        if pid.startswith("own#"):
            out[pid] = PostingText(**rows[pid])
        else:
            j = cache[pid]
            out[pid] = PostingText(
                title=j["title"], company=j["company"], location_text=j["location"] or None, description=j["text"]
            )
    return out


def inputs_for(posting, by_kind, sets):
    def doc(kind):
        d = by_kind.get(kind)
        return None if d is None else DocumentVersion(id=d["id"], kind=kind, number=d["number"], text=d["text"])

    deal_breakers = None
    if sets:
        deal_breakers = DealBreakerSetVersion(id=sets["id"], number=sets["number"])
        deal_breakers.items = [DealBreakerSetItem(**item) for item in sets["items"]]
    return evaluations.Inputs(
        career_profile=doc("career-profile"),
        preferences=doc("preferences"),
        deal_breakers=deal_breakers,
        posting=posting,
        content_hash="",
    )


# ---- results ----


def load_results():
    if not RESULTS.exists():
        return []
    return [json.loads(line) for line in RESULTS.read_text().splitlines() if line.strip()]


def append(record):
    OUT.mkdir(exist_ok=True)
    with RESULTS.open("a") as f:
        f.write(json.dumps(record) + "\n")


def spent(results):
    total = {"anthropic": 0.0, "google": 0.0}
    for r in results:
        for a in r["attempts"]:
            if a["usage"]:
                total[r["provider"]] += a["usage"]["cost"]
    return total


class OverBudget(Exception):
    pass


async def evaluate(choice, key, owner_id, pid, posting, by_kind, sets, versions, guard, label=None):
    """One Evaluation as the app runs it, with up to `ATTEMPTS` attempts; appended to the results."""
    inputs = inputs_for(posting, by_kind, sets)
    attempts = []
    final = None
    for attempt in range(1, ATTEMPTS + 1):
        guard(choice)
        llm = providers.connect(choice, key, owner_id)
        started = time.monotonic()
        outcome = evaluations.check(await llm.evaluate(inputs.prompt()), inputs)
        seconds = round(time.monotonic() - started, 1)
        usage = usage_of(choice.provider, choice.model)
        result = outcome.result
        entry = {"attempt": attempt, "seconds": seconds, "usage": usage, "reported_model": outcome.model}
        if isinstance(result, Failure):
            entry["failure"] = {"kind": result.kind, "reason": result.reason}
            attempts.append(entry)
            print(f"  {setup_name(choice):38} {pid:30} attempt {attempt} FAILED {result.kind}: {result.reason[:120]}")
            if result.kind in ("error", "malformed") and attempt < ATTEMPTS:
                if result.kind == "error":
                    await asyncio.sleep(RETRY_WAIT)
                continue
            break
        run = Evaluation()
        evaluations.record(run, result)  # the hard gate
        final = {
            "result": run.result,
            "recommendation": run.recommendation,
            "llm_recommendation": run.llm_recommendation,
        }
        attempts.append(entry)
        cost = usage["cost"] if usage else 0
        print(f"  {setup_name(choice):38} {pid:30} {run.recommendation:5} score {result.score:2}  {seconds:5}s  ${cost:.4f}")
        break
    record = {
        "posting": pid,
        "company": posting.company,
        "title": posting.title,
        "setup": label or setup_name(choice),
        "provider": choice.provider,
        "model": choice.model,
        "effort": choice.effort,
        "reported_model": attempts[-1]["reported_model"],
        "run_date": date.today().isoformat(),
        "prompt_version": EVALUATION.version,
        "versions": versions,
        "attempts": attempts,
        "final": final,
    }
    append(record)
    return record


async def run_postings(pids, budget_guard=True):
    owner_id, by_kind, sets = current_inputs()
    versions = versions_of(by_kind, sets)
    keys = api_keys()
    texts = postings()
    results = load_results()
    done = {(r["posting"], r["setup"]) for r in results}
    # All setups for a posting use the same versions: those already run fix them
    for r in results:
        if r["posting"] in pids and r["versions"] != versions:
            sys.exit(f"The user inputs changed since {r['posting']} was run: {r['versions']} -> {versions}")
    totals = spent(results)
    per_call = projection(results)[0] if budget_guard else {}

    def guard(choice):
        estimate = per_call.get(setup_name(choice), 0)
        if totals[choice.provider] + estimate > BUDGET[choice.provider]:
            raise OverBudget(f"{choice.provider} would pass ${BUDGET[choice.provider]}: spent ${totals[choice.provider]:.2f}")

    async def provider_queue(provider, pid):
        for choice in SETUPS:
            if choice.provider != provider or (pid, setup_name(choice)) in done:
                continue
            record = await evaluate(choice, keys[provider], owner_id, pid, texts[pid], by_kind, sets, versions, guard)
            totals[provider] += sum(a["usage"]["cost"] for a in record["attempts"] if a["usage"])

    print(f"versions: {versions}; prompt {EVALUATION.version}")
    for pid in pids:
        now = versions_of(*current_inputs()[1:])
        if now != versions:
            sys.exit(f"The user inputs changed mid-run: {versions} -> {now}")
        print(f"{pid}: {texts[pid].company} / {texts[pid].title}")
        await asyncio.gather(provider_queue("anthropic", pid), provider_queue("google", pid))
    print(f"spent: anthropic ${totals['anthropic']:.3f}, google ${totals['google']:.3f}")


def projection(results):
    """Per setup, the cost of one Evaluation (the most expensive seen, retries included), and per
    Provider the projected cost of all 10 postings."""
    per_call = {}
    for r in results:
        cost = sum(a["usage"]["cost"] for a in r["attempts"] if a["usage"])
        per_call[r["setup"]] = max(per_call.get(r["setup"], 0), cost)
    # The user inputs (about 12K tokens, cached) dominate the input, so a posting's length barely
    # moves the cost: project 10 of the most expensive call seen, which errs high
    scale = len(POSTINGS)
    projected = {"anthropic": 0.0, "google": 0.0}
    for choice in SETUPS:
        projected[choice.provider] += per_call.get(setup_name(choice), 0) * scale
    return per_call, projected


def step_pilot():
    asyncio.run(run_postings(POSTINGS[:1], budget_guard=False))
    per_call, projected = projection(load_results())
    print("\nPer Evaluation (pilot):")
    for name, cost in per_call.items():
        print(f"  {name:38} ${cost:.4f}")
    print("Projected for all 10 postings:")
    for provider, cost in projected.items():
        verdict = "under" if cost < BUDGET[provider] else "OVER"
        print(f"  {provider:10} ${cost:.2f}  {verdict} the ${BUDGET[provider]:.0f} budget")


def step_repeat():
    """The reference again on all 10 postings, recorded as `REPEAT`."""
    choice = ModelChoice("anthropic", "claude-opus-5-5", "medium")
    owner_id, by_kind, sets = current_inputs()
    versions = versions_of(by_kind, sets)
    key = api_keys()["anthropic"]
    texts = postings()
    results = load_results()
    for r in results:
        if r["versions"] != versions:
            sys.exit(f"The user inputs changed since the first run: {r['versions']} -> {versions}")
    done = {r["posting"] for r in results if r["setup"] == REPEAT}
    totals = spent(results)

    def guard(choice):
        if totals["anthropic"] + 0.15 > BUDGET["anthropic"]:
            raise OverBudget(f"anthropic would pass ${BUDGET['anthropic']}: spent ${totals['anthropic']:.2f}")

    async def go():
        for pid in POSTINGS:
            if pid in done:
                continue
            record = await evaluate(choice, key, owner_id, pid, texts[pid], by_kind, sets, versions, guard, label=REPEAT)
            totals["anthropic"] += sum(a["usage"]["cost"] for a in record["attempts"] if a["usage"])

    asyncio.run(go())
    print(f"spent: anthropic ${totals['anthropic']:.3f}")


def step_run():
    results = load_results()
    if not any(r["posting"] == POSTINGS[0] for r in results):
        sys.exit("Run the pilot first")
    _, projected = projection(results)
    over = [p for p, c in projected.items() if c >= BUDGET[p]]
    if over:
        sys.exit(f"The pilot projects over budget for {over}: {projected}")
    try:
        asyncio.run(run_postings(POSTINGS))
    except OverBudget as error:
        sys.exit(f"Stopped: {error}")


# ---- the comparison ----


def kendall_tau_b(xs, ys):
    concordant = discordant = ties_x = ties_y = 0
    for i in range(len(xs)):
        for j in range(i + 1, len(xs)):
            dx, dy = xs[i] - xs[j], ys[i] - ys[j]
            if dx == 0 and dy == 0:
                continue
            if dx == 0:
                ties_x += 1
            elif dy == 0:
                ties_y += 1
            elif dx * dy > 0:
                concordant += 1
            else:
                discordant += 1
    n0 = concordant + discordant
    denom = ((n0 + ties_x) * (n0 + ties_y)) ** 0.5
    return (concordant - discordant) / denom if denom else float("nan")


def steady_cost(record):
    """The Evaluation's cost with the cached user inputs read, not written: a discovery run
    evaluates postings back to back, so the cache stays warm. Gemini as measured."""
    price = PRICES[record["model"]]
    total = 0.0
    for a in record["attempts"]:
        if not a["usage"]:
            continue
        t = a["usage"]["tokens"]
        if record["provider"] == "anthropic":
            total += (t["input"] * price["input"] + (t["cache_write"] + t["cache_read"]) * price["cache_read"]
                      + t["output"] * price["output"]) / 1e6
        else:
            total += a["usage"]["cost"]
    return total


def verdicts(final):
    return {v["deal_breaker_id"]: v["verdict"] for v in final["result"]["deal_breaker_verdicts"]}


def compare(results):
    by = {(r["posting"], r["setup"]): r for r in results}
    rows = []
    ref_failures = sum(1 for r in results if r["setup"] == REFERENCE for a in r["attempts"] if "failure" in a)
    names = [setup_name(c) for c in SETUPS] + ([REPEAT] if any(r["setup"] == REPEAT for r in results) else [])
    for name in names:
        flips = shifts = rec_diff = apply_skip = within1 = over2 = failures = missing = 0
        gaps, xs, ys, costs, steady = [], [], [], [], []
        for pid in POSTINGS:
            r, ref = by.get((pid, name)), by.get((pid, REFERENCE))
            if r is None or ref is None:
                missing += 1
                continue
            failures += sum(1 for a in r["attempts"] if "failure" in a)
            costs.append(sum(a["usage"]["cost"] for a in r["attempts"] if a["usage"]))
            steady.append(steady_cost(r))
            if r["final"] is None or ref["final"] is None:
                missing += 1
                continue
            mine, theirs = verdicts(r["final"]), verdicts(ref["final"])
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
        compared = len(xs)
        cost = sum(costs) / len(costs) if costs else float("nan")
        acceptable = (
            missing == 0
            and flips == 0
            and shifts <= 2
            and rec_diff <= 1
            and apply_skip == 0
            and within1 >= 8
            and over2 == 0
            and failures <= ref_failures
        )
        rows.append({
            "setup": name, "compared": compared, "missing": missing, "flips": flips, "shifts": shifts,
            "rec_diff": rec_diff, "apply_skip": apply_skip, "within1": within1, "over2": over2,
            "mean_gap": sum(gaps) / len(gaps) if gaps else float("nan"),
            "tau": kendall_tau_b(xs, ys) if compared > 1 else float("nan"),
            "failures": failures, "cost": cost, "cost100": cost * 100,
            "steady100": 100 * sum(steady) / len(steady) if steady else float("nan"),
            "output": sum(r["attempts"][-1]["usage"]["tokens"]["output"] for pid in POSTINGS
                          if (r := by.get((pid, name))) and r["attempts"][-1]["usage"]) / max(1, compared),
            "acceptable": acceptable if name != REFERENCE else None,
        })
    return rows


def disagreement(by, pid):
    """How much the setups disagree on a posting: distinct recommendations, score spread, verdict splits."""
    finals = [by[(pid, setup_name(c))]["final"] for c in SETUPS if (pid, setup_name(c)) in by]
    finals = [f for f in finals if f]
    if not finals:
        return 0
    recs = len({f["recommendation"] for f in finals})
    scores = [f["result"]["score"] for f in finals]
    splits = sum(len({verdicts(f).get(db) for f in finals}) - 1 for db in verdicts(finals[0]))
    return recs * 2 + (max(scores) - min(scores)) + splits


def step_report():
    results = load_results()
    by = {(r["posting"], r["setup"]): r for r in results}
    rows = compare(results)
    lines = ["# Evaluation model check: report (PROTOTYPE, local only)", ""]
    run_dates = sorted({r["run_date"] for r in results})
    versions = sorted({json.dumps(r["versions"]) for r in results})
    lines += [f"Run dates: {', '.join(run_dates)}. Prompt: {EVALUATION.version}. Input versions: {'; '.join(versions)}.", ""]
    lines += ["| Setup | Reported model | DB flips | DB unknown shifts | Rec differs | apply↔skip | Score ±1 | Off >2 | Mean gap | Kendall τ | Failures | Output tokens | $/Eval | $/100 measured | $/100 warm cache | Acceptable |",
              "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for row in rows:
        reported = sorted({r["reported_model"] for r in results if r["setup"] == row["setup"]})
        ok = "reference" if row["acceptable"] is None else ("**yes**" if row["acceptable"] else "no")
        lines.append(
            f"| {row['setup']} | {', '.join(reported)} | {row['flips']} | {row['shifts']} | {row['rec_diff']} | {row['apply_skip']} "
            f"| {row['within1']}/{row['compared']} | {row['over2']} | {row['mean_gap']:.1f} | {row['tau']:.2f} | {row['failures']} | {row['output']:.0f} "
            f"| {row['cost']:.4f} | {row['cost100']:.2f} | {row['steady100']:.2f} | {ok} |"
        )
    lines += ["", "## Per posting: recommendation and score", ""]
    cols = [row["setup"] for row in rows]
    lines += ["| Posting | " + " | ".join(c.split("/", 1)[1] for c in cols) + " |",
              "|---|" + "---|" * len(cols)]
    for pid in POSTINGS:
        cells = []
        for c in cols:
            r = by.get((pid, c))
            if r is None:
                cells.append("–")
            elif r["final"] is None:
                cells.append("FAILED")
            else:
                f = r["final"]
                v = "".join({"clear": "c", "violated": "V", "unknown": "?"}[x] for _, x in sorted(verdicts(f).items()))
                cells.append(f"{f['recommendation']} {f['result']['score']} [{v}]")
        name = by.get((pid, REFERENCE), {}).get("company", pid)
        lines.append(f"| {pid} ({name}) | " + " | ".join(cells) + " |")
    lines += ["", "Deal Breaker verdicts in brackets, in id order: c clear, V violated, ? unknown.", ""]
    lines += ["## Failures", ""]
    for r in results:
        for a in r["attempts"]:
            if "failure" in a:
                lines.append(f"- {r['setup']} on {r['posting']}, attempt {a['attempt']}: {a['failure']['kind']}: {a['failure']['reason']}")
    lines += ["", "## Where the setups disagree most: flags and summaries side by side", ""]
    ranked = sorted(POSTINGS, key=lambda p: -disagreement(by, p))[:4]
    for pid in ranked:
        ref = by.get((pid, REFERENCE))
        lines += [f"### {pid}: {ref['company'] if ref else ''} / {ref['title'] if ref else ''}", ""]
        for c in SETUPS:
            r = by.get((pid, setup_name(c)))
            if not r or not r["final"]:
                continue
            f, res = r["final"], r["final"]["result"]
            lines += [f"**{setup_name(c)}**: {f['recommendation']} (LLM said {f['llm_recommendation']}), score {res['score']}", "",
                      f"> {res['summary']}", ""]
            for v in res["deal_breaker_verdicts"]:
                lines.append(f"- DB {v['deal_breaker_id']} {v['verdict']}: {v['explanation']}")
            for colour in ("red", "green"):
                for flag in res[f"{colour}_flags"]:
                    lines.append(f"- {colour}: {flag['point']}")
            lines.append("")
    (OUT / "report.md").write_text("\n".join(lines))
    print("\n".join(lines[:16]))
    print(f"\nFull report: {OUT / 'report.md'}")


if __name__ == "__main__":
    steps = {"pilot": step_pilot, "run": step_run, "repeat": step_repeat, "report": step_report}
    if len(sys.argv) != 2 or sys.argv[1] not in steps:
        sys.exit(__doc__)
    steps[sys.argv[1]]()
