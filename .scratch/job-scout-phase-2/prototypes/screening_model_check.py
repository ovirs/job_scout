"""PROTOTYPE, throwaway: Screening model check for ticket #108 (Phase 2 map #87).

Not production code. Answers: does gemini-decision-2 beat gemini-decision-1 on the labelled sets of
the Screening threshold check (#98) and the Aggregator check (#102)?

Changes only the model id. Questions, inputs and labels are imported from the two earlier scripts,
read from their worktrees (their data is git-ignored there and stays there):

  .claude/worktrees/screening-threshold-check/.scratch/job-scout-phase-2/prototypes/
  .claude/worktrees/aggregator-check/.scratch/job-scout-phase-2/prototypes/

Both models are asked again today, interleaved request by request, so latency and any drift in
gemini-decision-1 since the earlier runs show up too. Every answer is cached in
screening-model-data/ (git-ignored), so a rerun spends nothing.

  python3 screening_model_check.py ask       # ~3,600 requests, about $0.50
  python3 screening_model_check.py report    # writes screening-model-data/report.md

The Google key is read from .scratch/.env (google_api_key) and never printed.
"""

import importlib.util
import json
import random
import statistics
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
MAIN = HERE.parents[5]  # .claude/worktrees/<this>/.scratch/job-scout-phase-2/prototypes -> repo root
WT = MAIN / ".claude/worktrees"
OUT = HERE / "screening-model-data"
URL = "https://generativelanguage.googleapis.com/v1beta/decisions"
MODELS = ("gemini-decision-1", "gemini-decision-2")
PRICE = 0.10 / 1e6


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


ST = load("stc", WT / "screening-threshold-check/.scratch/job-scout-phase-2/prototypes/screening_threshold_check.py")
AG = load("agc", WT / "aggregator-check/.scratch/job-scout-phase-2/prototypes/aggregator_check.py")
AGD = WT / "aggregator-check/.scratch/job-scout-phase-2/prototypes/aggregator-check-data"


def decide(key, model, inp, questions):
    """-> {answers, tokens, ms} or {error}. ms is the wall time of the successful call only."""
    body = json.dumps({"model": model, "input": inp, "questions": questions}).encode()
    err = None
    for attempt in range(6):
        req = urllib.request.Request(URL, data=body, headers={"x-goog-api-key": key, "Content-Type": "application/json"})
        t0 = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                raw = r.read()
            ms = (time.perf_counter() - t0) * 1000
            d = json.loads(raw)
            return {"answers": d["answers"], "tokens": d["usage"]["total_input_tokens"], "ms": round(ms, 1),
                    "usage": d["usage"], "extra_keys": sorted(set(d) - {"answers", "usage"})}
        except urllib.error.HTTPError as e:
            err = f"{e.code} {e.read()[:300].decode('utf-8', 'ignore')}"
            if e.code in (429, 500, 503):
                time.sleep(5 * (attempt + 1))
                continue
            return {"error": err}
        except Exception as e:  # network
            err = str(e)
            time.sleep(5 * (attempt + 1))
    return {"error": f"gave up: {err}"}


# ---------------------------------------------------------------- the jobs: (cache name, items, make)

def jobs():
    tl = json.loads((ST.OUT / "titles_locations.json").read_text())
    focus = json.loads((ST.OUT / "focus.json").read_text())
    tl_input = lambda j: json.dumps({"title": j["title"], "location": j["location"]})
    fq = {k: {"type": "noul", "instructions": f"Does the job in `description` fit this focus: {w}?"} for k, w in ST.FOCUS_V2.items()}
    boards = AG.load_boards(AGD)
    feats = json.loads((AGD / "features.json").read_text())
    board_items = [{"id": s} for s in sorted(feats) if s in boards]
    # Same summary as the Aggregator check: its random sample of descriptions is seeded by the slug.
    board_input = lambda j: AG.summary(boards[j["id"]], feats[j["id"]], random.Random(j["id"]))
    return {
        # Production shape of #98: title v1 and location in one request.
        "prod": (tl, lambda j: (tl_input(j), {"title": ST.Q_TITLE_ONE, "location": ST.Q_LOCATION})),
        "v2": (tl, lambda j: (tl_input(j), {"title": ST.Q_TITLE_V2})),
        "v3": (tl, lambda j: (tl_input(j), {"title": ST.Q_TITLE_V3})),
        "focus": (focus, lambda j: (json.dumps({"title": j["title"], "description": j["text"]}), fq)),
        # The Aggregator check asked its two questions in separate requests; so does this.
        "agg": (board_items, lambda j: (board_input(j), {"q": AG.QUESTION})),
        "it": (board_items, lambda j: (board_input(j), {"q": AG.IT_QUESTION})),
    }


def step_ask(only=None):
    OUT.mkdir(exist_ok=True)
    key = ST.load_key("google_api_key")
    path = OUT / "answers.json"
    cache = json.loads(path.read_text()) if path.exists() else {}
    lock = threading.Lock()
    todo = []
    for name, (items, make) in jobs().items():
        if only and name not in only:
            continue
        for j in items:
            for m in MODELS:  # interleaved, so both models see the same load and time of day
                ck = f"{name}|{m}|{j['id']}"
                if ck not in cache or "error" in cache[ck]:
                    todo.append((ck, m, j, make))
    print(f"{len(todo)} requests to ask", file=sys.stderr)

    def ask(t):
        ck, m, j, make = t
        inp, qs = make(j)
        return ck, decide(key, m, inp, qs)

    with ThreadPoolExecutor(4) as ex:
        for i, (ck, res) in enumerate(ex.map(ask, todo)):
            with lock:
                cache[ck] = res
            if i % 200 == 0:
                path.write_text(json.dumps(cache))
                print(f"  {i}/{len(todo)}", file=sys.stderr)
    path.write_text(json.dumps(cache))
    errs = [v["error"] for v in cache.values() if "error" in v]
    tokens = sum(v.get("tokens", 0) for v in cache.values())
    print(f"done; {len(errs)} errors {errs[:2]}; {tokens} tokens = ${tokens * PRICE:.2f}", file=sys.stderr)


# ---------------------------------------------------------------- report

GRID = [0.005, 0.01, 0.02, 0.03, 0.05, 0.1, 0.15, 0.2, 0.25, 0.3, 0.35, 0.4, 0.45, 0.5, 0.6, 0.7, 0.8, 0.9, 0.95, 0.99]


def counts(pairs, th):
    return (sum(1 for s, y in pairs if y and s >= th), sum(1 for s, y in pairs if not y and s >= th))


def suggest(pairs, ref_th, ref_pairs):
    """Highest grid threshold on `pairs` that passes at least as many yes cases as the reference does at ref_th."""
    need = counts(ref_pairs, ref_th)[0]
    ok = [th for th in GRID if counts(pairs, th)[0] >= need]
    return max(ok) if ok else min(GRID)


def pct(xs, f):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(f * len(xs)))]


def step_report():
    A = json.loads((OUT / "answers.json").read_text())
    labels = json.loads((ST.OUT / "labels.json").read_text())
    old = lambda n: json.loads((ST.OUT / n).read_text())
    tl_old = {"prod": old("score_prod.json"), "v2": old("score_title_v2.json"), "v3": old("score_title_v3.json"),
              "focus": old("score_focus_v2.json")}
    agg_old = {"agg": json.loads((AGD / "gemini.json").read_text()), "it": json.loads((AGD / "gemini_it.json").read_text())}

    def score(job, model, jid, q):
        r = A.get(f"{job}|{model}|{jid}", {})
        return r["answers"][q]["noul"] if "answers" in r else None

    def old_score(job, jid, q):
        if job in agg_old:
            r = agg_old[job].get(jid, {})
            return r.get("p")
        r = tl_old[job].get(jid, {})
        return r["answers"][q]["noul"] if "answers" in r else None

    L = ["# Screening model check: results\n",
         "Columns: **d1 (old)** is gemini-decision-1 as scored in the earlier check; **d1** and **d2** were asked today, "
         "interleaved. Pass counts read `yes passed / no passed`.\n"]

    # ---------------- screening questions
    tlab = {k: v == "yes" for k, v in labels["title"].items() if v in ("yes", "no")}
    llab = {k: v == "yes" for k, v in labels["location"].items() if v in ("yes", "no")}
    flab = {k: v == "interesting" for k, v in labels["focus"].items() if v in ("interesting", "not")}
    QS = [  # (name, job, question, labels, threshold chosen on d1)
        ("Title v1 (\"same kind of work at the same level\")", "prod", "title", tlab, 0.3),
        ("Title v2 (spelled-out levels, tuned to the user)", "v2", "title", tlab, 0.3),
        ("Title v3 (general rules)", "v3", "title", tlab, 0.3),
        ("Location", "prod", "location", llab, 0.4),
        ("Focus, user's words with exclusions", "focus", "user_words_excl", flab, 0.1),
        ("Focus, user's words without exclusions", "focus", "user_words", flab, 0.5),
    ]
    L.append("## Screening questions (#98 labels)\n")
    L.append("| Question | n yes / no | AUC d1 (old) | AUC d1 | AUC d2 | d1 at its threshold | d2 at the same threshold | "
             "d2 threshold keeping d1's yes count | d2 there |")
    L.append("|---|---|---|---|---|---|---|---|---|")
    detail = []
    for name, job, q, lab, th in QS:
        p = {src: [(s, y) for k, y in lab.items() if (s := f(k)) is not None] for src, f in (
            ("old", lambda k: old_score(job, k, q)),
            ("d1", lambda k: score(job, MODELS[0], k, q)),
            ("d2", lambda k: score(job, MODELS[1], k, q)))}
        ny, nn = sum(lab.values()), sum(not v for v in lab.values())
        s2 = suggest(p["d2"], th, p["d1"])
        c = lambda src, t: "{} / {}".format(*counts(p[src], t))
        L.append(f"| {name} | {ny} / {nn} | {ST.auc(p['old']):.3f} | {ST.auc(p['d1']):.3f} | {ST.auc(p['d2']):.3f} | "
                 f"{th}: {c('d1', th)} | {c('d2', th)} | {s2} | {c('d2', s2)} |")
        detail.append(f"\n### {name}\n")
        for src in ("d1", "d2"):
            detail.append(f"- {src} yes: {ST.spread([s for s, y in p[src] if y])}")
            detail.append(f"- {src} no:  {ST.spread([s for s, y in p[src] if not y])}")
        detail.append("\n| threshold | d1 yes passed | d1 no passed | d2 yes passed | d2 no passed |")
        detail.append("|---|---|---|---|---|")
        for t in GRID:
            a, b = counts(p["d1"], t)
            c2, d = counts(p["d2"], t)
            detail.append(f"| {t} | {a} | {b} | {c2} | {d} |")
        # Cases the two models disagree on most, against the label.
        d1s = {k: score(job, MODELS[0], k, q) for k in lab}
        d2s = {k: score(job, MODELS[1], k, q) for k in lab}
        moved = sorted((k for k in lab if d1s[k] is not None and d2s[k] is not None),
                       key=lambda k: -abs(d2s[k] - d1s[k]))[:8]
        items = {j["id"]: j for j in json.loads((ST.OUT / ("focus.json" if job == "focus" else "titles_locations.json")).read_text())}
        field = "location" if q == "location" else "title"
        detail.append("\nLargest moves between models:\n")
        detail.append("| label | d1 | d2 | text |")
        detail.append("|---|---|---|---|")
        for k in moved:
            detail.append(f"| {'yes' if lab[k] else 'no'} | {d1s[k]:.3f} | {d2s[k]:.3f} | {items[k][field]} |")

    # ---------------- aggregator questions
    mlab = json.loads((AGD / "labels-merged.json").read_text())
    feats = json.loads((AGD / "features.json").read_text())
    slugs = [s for s in sorted(feats) if f"agg|{MODELS[0]}|{s}" in A]
    wording = lambda s: "agency_phrases" in feats[s]["rules"]
    truth = {s: v in ("aggregator", "consulting") for s, v in mlab.items() if v in ("aggregator", "consulting", "employer")}
    truth_agg = {s: v == "aggregator" for s, v in mlab.items() if v in ("aggregator", "consulting", "employer")}
    src_score = {"old": lambda job, s: old_score(job, s, "q"),
                 "d1": lambda job, s: score(job, MODELS[0], s, "q"),
                 "d2": lambda job, s: score(job, MODELS[1], s, "q")}

    def prf(src, ta, ti, tr, use_it=True):
        f = src_score[src]
        pred = lambda s: (f("agg", s) or 0) >= ta or (use_it and (f("it", s) or 0) >= ti) or wording(s)
        tp = sum(1 for s in tr if pred(s) and tr[s])
        fp = sum(1 for s in tr if pred(s) and not tr[s])
        fn = sum(1 for s in tr if not pred(s) and tr[s])
        flagged = sum(1 for s in slugs if pred(s))
        return flagged, tp, fp, fn

    def row(label, src, ta, ti, tr, use_it=True):
        fl, tp, fp, fn = prf(src, ta, ti, tr, use_it)
        return f"| {label} | {fl} | {tp} | {fp} | {fn} | {tp / max(1, tp + fp):.2f} | {tp / max(1, tp + fn):.2f} |"

    L.append("\n## Aggregator check (#102 labels)\n")
    L.append(f"{len(slugs)} boards; labels: {sum(truth_agg.values())} Aggregators, "
             f"{sum(truth.values()) - sum(truth_agg.values())} IT Services Firms, {sum(not v for v in truth.values())} employers. "
             "Every row includes the agency-wording rule.\n")
    for src in ("old", "d1", "d2"):
        for job, tr in (("agg", truth_agg), ("it", truth)):
            L.append(f"- AUC {job} question, {src}: "
                     f"{ST.auc([(src_score[src](job, s), y) for s, y in tr.items() if src_score[src](job, s) is not None]):.3f}")
    L.append("\n| Rule set | Flagged of all boards | Right | Wrong | Missed | Precision | Recall |")
    L.append("|---|---|---|---|---|---|---|")
    for src in ("old", "d1", "d2"):
        L.append(row(f"{src}: Aggregator ≥ 0.4 (Aggregators only)", src, 0.4, 0, truth_agg, use_it=False))
    for src in ("old", "d1", "d2"):
        L.append(row(f"{src}: Aggregator ≥ 0.4, IT ≥ 0.7", src, 0.4, 0.7, truth))
    L.append("\nd2 threshold sweep (Aggregators or IT Services Firms):\n")
    L.append("| Aggregator ≥ | IT ≥ | Flagged | Right | Wrong | Missed | Precision | Recall |")
    L.append("|---|---|---|---|---|---|---|---|")
    for ta in (0.1, 0.2, 0.3, 0.4, 0.5, 0.7):
        for ti in (0.3, 0.5, 0.6, 0.7, 0.8, 0.9):
            L.append(row(f"{ta} | {ti}", "d2", ta, ti, truth).replace("| ", "| ", 1))
    L.append("\nLabelled boards that d1 and d2 judge differently at 0.4 / 0.7:\n")
    L.append("| board | label | agg d1 | agg d2 | IT d1 | IT d2 |")
    L.append("|---|---|---|---|---|---|")
    for s in sorted(truth):
        a1, a2 = src_score["d1"]("agg", s), src_score["d2"]("agg", s)
        i1, i2 = src_score["d1"]("it", s), src_score["d2"]("it", s)
        if None in (a1, a2, i1, i2):
            continue
        if ((a1 >= 0.4) != (a2 >= 0.4)) or ((i1 >= 0.7) != (i2 >= 0.7)):
            L.append(f"| {s} | {mlab[s]} | {a1:.3f} | {a2:.3f} | {i1:.3f} | {i2:.3f} |")

    # ---------------- drift: today's d1 against the earlier d1
    L.append("\n## gemini-decision-1 today against the earlier run\n")
    L.append("| Question | n | median abs change | max abs change |")
    L.append("|---|---|---|---|")
    for job, q, ids in (("prod", "title", tlab), ("prod", "location", llab), ("v2", "title", tlab), ("v3", "title", tlab),
                        ("focus", "user_words_excl", flab), ("agg", "q", truth), ("it", "q", truth)):
        diffs = [abs(a - b) for k in ids if (a := score(job, MODELS[0], k, q)) is not None and (b := old_score(job, k, q)) is not None]
        if diffs:
            L.append(f"| {job} {q} | {len(diffs)} | {statistics.median(diffs):.4f} | {max(diffs):.4f} |")

    # ---------------- tokens, cost, latency, response shape
    L.append("\n## Tokens, cost and latency (client-side wall time, 4 threads, home connection)\n")
    L.append("| Request | Model | n | median tokens | $ per request | latency median ms | p90 ms | max ms |")
    L.append("|---|---|---|---|---|---|---|---|")
    for job in ("prod", "v2", "v3", "focus", "agg", "it"):
        for m in MODELS:
            rs = [v for k, v in A.items() if k.startswith(f"{job}|{m}|") and "tokens" in v]
            if not rs:
                continue
            t = statistics.median(r["tokens"] for r in rs)
            ms = [r["ms"] for r in rs]
            L.append(f"| {job} | {m} | {len(rs)} | {t:.0f} | ${t * PRICE:.6f} | {statistics.median(ms):.0f} | {pct(ms, .9):.0f} | {max(ms):.0f} |")
    for m in MODELS:
        rs = [v for k, v in A.items() if f"|{m}|" in k and "answers" in v]
        ps = [a["noul"] for r in rs for a in r["answers"].values() if "noul" in a]
        keys = sorted({k for r in rs for a in r["answers"].values() for k in a})
        ukeys = sorted({k for r in rs for k in r["usage"]})
        L.append(f"\n- {m}: noul range {min(ps):.4f} to {max(ps):.4f}; share below 0.01 {sum(p < 0.01 for p in ps) / len(ps):.1%}, "
                 f"above 0.99 {sum(p > 0.99 for p in ps) / len(ps):.1%}; answer fields {keys}; usage fields {ukeys}; "
                 f"other top-level fields {sorted({k for r in rs for k in r['extra_keys']})}")
    L.append(f"\nTotal spent today: ${sum(v.get('tokens', 0) for v in A.values()) * PRICE:.2f}")

    (OUT / "report.md").write_text("\n".join(L + ["\n## Detail\n"] + detail) + "\n")
    print(f"wrote {OUT / 'report.md'}", file=sys.stderr)


if __name__ == "__main__":
    step = sys.argv[1] if len(sys.argv) > 1 else "report"
    {"ask": lambda: step_ask(sys.argv[2:] or None), "report": step_report}[step]()
