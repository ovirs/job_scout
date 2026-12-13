"""PROTOTYPE, throwaway: Aggregator check for ticket #102 (Phase 2 map #87).

Not production code. Answers: can a block list, board-shape rules and gemini-decision-1
tell Aggregators (aggregators, reposters, staffing and recruiting agencies) from employers,
judged on the boards the role-search yield check (#90) found?

Steps, each cached in <out> so a rerun spends nothing:

  python3 aggregator_check.py boards   --out <dir> --search-cache <yield search_cache.json>
  python3 aggregator_check.py features --out <dir>
  python3 aggregator_check.py gemini   --out <dir>
  python3 aggregator_check.py sheet    --out <dir>        # writes labelling.html for the user
  python3 aggregator_check.py score    --out <dir> --labels <labels.json>

The Google key is read from .scratch/.env (google_api_key) and never printed.
Boards and descriptions stay in <dir>: commit only the aggregate findings.
"""

import argparse
import gzip
import html
import json
import random
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
# In a git worktree the git-ignored .env lives only in the main checkout.
ENV = next((p for p in (REPO / ".scratch/.env", REPO.parents[2] / ".scratch/.env") if p.exists()), REPO / ".scratch/.env")
SUPPORTED_ATS = {"greenhouse", "lever", "ashby"}


# ---------------------------------------------------------------- plumbing

def load_key(name):
    for line in ENV.read_text().splitlines():
        if "=" in line and not line.strip().startswith("#"):
            k, v = line.split("=", 1)
            if k.strip().lower() == name:
                return v.strip().strip("\"'")
    raise SystemExit(f"{name} missing from .scratch/.env")


def http(url, *, headers=None, body=None, timeout=40):
    data = json.dumps(body).encode() if body is not None else None
    h = {"User-Agent": "Mozilla/5.0 (job-scout prototype)", "Accept": "application/json", **(headers or {})}
    if data is not None:
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        try:
            return e.code, e.read()
        except Exception:
            return e.code, b""
    except Exception as e:
        return None, str(e).encode()


def text_of(h):
    h = html.unescape(h or "")
    h = re.sub(r"<(br|/p|/li|/h\d|/div)[^>]*>", "\n", h, flags=re.I)
    h = re.sub(r"<[^>]+>", " ", h)
    h = html.unescape(h)
    return re.sub(r"[ \t\xa0]+", " ", re.sub(r"\n\s*\n+", "\n", h)).strip()


# ---------------------------------------------------------------- step 1: boards

def parse(url):
    """ATS company from a result URL (the yield check's parser, supported ATS only)."""
    u = urllib.parse.urlparse(url or "")
    host = u.netloc.lower().split(":")[0]
    parts = [p for p in u.path.split("/") if p]
    first = parts[0].lower() if parts else None
    if host.endswith("greenhouse.io"):
        if first == "embed":
            first = (urllib.parse.parse_qs(u.query).get("for") or [None])[0]
        return ("greenhouse", first, ".eu." in host) if first else None
    if host.endswith("lever.co"):
        return ("lever", first, ".eu." in host) if first else None
    if host == "jobs.ashbyhq.com":
        return ("ashby", first, False) if first else None
    return None


def companies_from_cache(path):
    found = set()
    for key, data in json.loads(Path(path).read_text()).items():
        rs = ((data.get("web") or {}).get("results") or []) if key.startswith("brave") else (data.get("organic") or [])
        for r in rs:
            p = parse(r.get("url") or r.get("link"))
            if p:
                found.add(p)
    return sorted(found)


def fetch_board(ats, company, eu):
    """-> {name, jobs:[{title, location, dept, text}]} or None."""
    if ats == "greenhouse":
        for base in ("boards-api.greenhouse.io", "boards-api.eu.greenhouse.io") if eu else ("boards-api.greenhouse.io",):
            status, raw = http(f"https://{base}/v1/boards/{company}/jobs?content=true")
            if status == 200:
                jobs = json.loads(raw).get("jobs", [])
                return {"name": next((j.get("company_name") for j in jobs if j.get("company_name")), company),
                        "jobs": [{"title": j.get("title", ""), "location": (j.get("location") or {}).get("name", ""),
                                  "dept": ", ".join(d.get("name", "") for d in j.get("departments") or []),
                                  "text": text_of(j.get("content"))} for j in jobs]}
        return None
    if ats == "lever":
        base = "api.eu.lever.co" if eu else "api.lever.co"
        status, raw = http(f"https://{base}/v0/postings/{company}?mode=json")
        if status != 200:
            return None
        jobs = []
        for j in json.loads(raw):
            cat = j.get("categories") or {}
            locs = [cat.get("location") or ""] + (cat.get("allLocations") or [])
            body = "\n".join([j.get("descriptionPlain") or ""] + [
                (l.get("text") or "") + "\n" + text_of(l.get("content")) for l in j.get("lists") or []] + [j.get("additionalPlain") or ""])
            jobs.append({"title": j.get("text", ""), "location": " | ".join(dict.fromkeys(filter(None, locs))),
                         "dept": " / ".join(filter(None, [cat.get("department"), cat.get("team")])), "text": body.strip()})
        return {"name": company, "jobs": jobs}
    if ats == "ashby":
        status, raw = http(f"https://api.ashbyhq.com/posting-api/job-board/{company}")
        if status != 200:
            return None
        jobs = []
        for j in json.loads(raw).get("jobs", []):
            locs = [j.get("location") or ""] + [s.get("location", "") for s in j.get("secondaryLocations") or []]
            jobs.append({"title": j.get("title", ""), "location": " | ".join(filter(None, locs)),
                         "dept": " / ".join(filter(None, [j.get("department"), j.get("team")])),
                         "text": j.get("descriptionPlain") or text_of(j.get("descriptionHtml"))})
        return {"name": company, "jobs": jobs}
    raise ValueError(ats)


def step_boards(out, search_cache):
    cos = companies_from_cache(search_cache)
    bdir = out / "boards"
    bdir.mkdir(exist_ok=True)
    todo = [c for c in cos if not (bdir / f"{c[0]}__{c[1]}.json.gz").exists()]
    print(f"{len(cos)} companies, {len(todo)} boards to fetch", file=sys.stderr)

    def one(c):
        b = fetch_board(*c)
        (bdir / f"{c[0]}__{c[1]}.json.gz").write_bytes(gzip.compress(json.dumps(b).encode()))
        return b is not None

    with ThreadPoolExecutor(6) as ex:
        ok = list(ex.map(one, todo))
    print(f"fetched {sum(ok)} live of {len(todo)}", file=sys.stderr)
    (out / "companies.json").write_text(json.dumps(cos))


def load_boards(out):
    boards = {}
    for ats, co, _ in json.loads((out / "companies.json").read_text()):
        b = json.loads(gzip.decompress((out / "boards" / f"{ats}__{co}.json.gz").read_bytes()))
        if b is not None and b["jobs"]:
            boards[f"{ats}/{co}"] = b
    return boards


# ---------------------------------------------------------------- step 2: features and layers

SENIORITY = r"\b(senior|sr\.?|staff|principal|lead|junior|jr\.?|mid[- ]level|entry[- ]level|i{1,3}|iv|v|[1-5])\b"
LOC_SUFFIX = re.compile(r"\s*[-–|,(]\s*(remote|hybrid|on[- ]?site|us|usa|united states|[a-z .]+,\s*[a-z]{2})\)?\s*$", re.I)


def norm_title(t):
    t = t.lower()
    t = LOC_SUFFIX.sub("", t)
    t = re.sub(r"\(.*?\)|\[.*?\]", " ", t)
    t = re.sub(r"[^a-z0-9+#]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


# Phrases an Aggregator uses about itself or its client. Checked on the whole description.
# First version also matched employer boilerplate ("if contacted by a recruiting agency", "your recruiting
# partner", "on behalf of the candidate", "for our clients"); these phrases speak of one specific client.
AGENCY_PHRASES = re.compile(
    r"\bour client (is|has|seeks|needs|,)|\bour client, (a|an|the)\b|\babout (our|the) client\b|\bclient of ours\b"
    r"|\bon behalf of (a|an|one of our) (partner|client|customer)|\b(partner|client|hiring) company\b(?! culture)"
    r"|\bjobgether\b|\bthis (position|role|job|opening) is (posted|listed|advertised) (by|on behalf)"
    r"|\bour (hiring )?partner (is|are) (looking|seeking|hiring)|\bwe are (a|an) (leading )?(staffing|recruiting|recruitment) (firm|agency|company)"
    r"|\bcorp[- ]to[- ]corp\b|\bc2c\b|\bcontract[- ]to[- ]hire\b|\bconfidential client\b"
    r"|\b(searching|hiring|recruiting) (for|on behalf of) (a|an|one of our) (client|partner|leading|fast|growing|well)",
    re.I)

# The block list: a shipped seed of well-known Aggregators, matched on the ATS company slug.
# Written before seeing the labels, from general knowledge, not from this data.
SEED_BLOCK = {
    "jobgether", "remotive", "weworkremotely", "remoteok", "dice", "hired", "turing", "toptal", "andela",
    "braintrust", "crossover", "x-team", "gun", "gunio", "lemon", "lemonio", "arc", "arcdev", "terminal",
    "jobot", "insightglobal", "teksystems", "roberthalf", "randstad", "kforce", "apexsystems", "motionrecruitment",
    "cybercoders", "hays", "adecco", "manpower", "kellyservices", "aerotek", "actalent", "modis", "akkodis",
    "harnham", "hireio", "hiredio", "mercor", "outlier", "scaleai-contributors", "dataannotation", "alignerr",
    "talentbridge", "averity", "selbyjennings", "oscar", "oscartech", "durlstonpartners", "trilogy",
}
NAME_WORDS = re.compile(r"staffing|recruit|talent|consult|solutions|search|partners|hire|placement|workforce|jobs|careers", re.I)


def features(slug, b):
    jobs = b["jobs"]
    n = len(jobs)
    titles = Counter(norm_title(j["title"]) for j in jobs)
    stripped = Counter(re.sub(SENIORITY, "", t).strip() for t in titles.elements())
    by_title_locs = defaultdict(set)
    for j in jobs:
        by_title_locs[norm_title(j["title"])].add(j["location"].lower())
    fanout = sum(c for t, c in titles.items() if c >= 3 and len(by_title_locs[t]) >= 3)
    phrase_hits = [bool(AGENCY_PHRASES.search(j["text"] or "")) for j in jobs]
    depts = {j["dept"] for j in jobs if j["dept"]}
    # Repeated description openings across different titles: a reposter's template.
    openings = Counter((j["text"] or "")[:120].lower() for j in jobs if j["text"])
    top_opening = openings.most_common(1)[0][1] / n if openings else 0
    return {
        "slug": slug,
        "name": b["name"],
        "n": n,
        "distinct_title_ratio": round(len(titles) / n, 3),
        "distinct_role_ratio": round(len(stripped) / n, 3),
        "max_title_copies": titles.most_common(1)[0][1],
        "fanout_share": round(fanout / n, 3),
        "phrase_share": round(sum(phrase_hits) / n, 3),
        "phrase_count": sum(phrase_hits),
        "depts": len(depts),
        "top_opening_share": round(top_opening, 3),
        "name_word": bool(NAME_WORDS.search(slug + " " + b["name"])),
    }


def block_layer(f):
    s = f["slug"].split("/", 1)[1]
    return s in SEED_BLOCK or re.sub(r"[^a-z0-9]", "", s) in SEED_BLOCK


# Candidate rules, each on its own so the score step can judge them separately.
RULES = {
    # One job copied per city: many postings, few distinct titles, copies spread across locations.
    "city_fanout": lambda f: f["n"] >= 20 and f["fanout_share"] >= 0.5 and f["distinct_title_ratio"] <= 0.3,
    # Agency language in a sizeable share of descriptions.
    "agency_phrases": lambda f: f["phrase_share"] >= 0.15 and f["phrase_count"] >= 3,
    # A huge board with no department structure.
    "big_flat": lambda f: f["n"] >= 300 and f["depts"] <= 1,
    # Agency-sounding name plus some agency language.
    "name_and_phrases": lambda f: f["name_word"] and f["phrase_share"] >= 0.1,
}


def step_features(out):
    boards = load_boards(out)
    feats = {slug: features(slug, b) for slug, b in boards.items()}
    for f in feats.values():
        f["block"] = block_layer(f)
        f["rules"] = [name for name, rule in RULES.items() if rule(f)]
    (out / "features.json").write_text(json.dumps(feats, indent=1))
    print(f"{len(feats)} boards; block list hits {sum(f['block'] for f in feats.values())};"
          f" rule hits {Counter(r for f in feats.values() for r in f['rules'])}", file=sys.stderr)


# ---------------------------------------------------------------- step 3: gemini-decision-1

QUESTION = {
    "type": "noul",
    "instructions": (
        "The input summarizes one careers board read from an applicant tracking system. "
        "Is this board run by an intermediary that lists jobs at other companies, such as a job aggregator, "
        "a job reposting site, a staffing agency or a recruiting agency, rather than by a company hiring "
        "its own employees?"),
    "criteria": {
        "true_description": (
            "The jobs belong to other companies: descriptions speak of a client or of posting on behalf of "
            "another company, the same job is copied across many cities, or titles span unrelated employers."),
        "false_description": (
            "The company hires for itself: descriptions describe its own product, team and mission, even if "
            "it is a consultancy or contractor whose employees work on client projects."),
    },
}


# Added after labelling: the user also wants IT services and consulting firms kept off the Watchlist.
IT_QUESTION = {
    "type": "noul",
    "instructions": (
        "The input summarizes one careers board read from an applicant tracking system. "
        "Is this board run by an IT services, IT consulting, software development outsourcing or staff "
        "augmentation firm, whose employees build software or run technology for client organizations?"),
    "criteria": {
        "true_description": (
            "The firm sells engineering or consulting work: descriptions mention clients, client projects, "
            "engagements, delivery, nearshore or offshore teams, or placing engineers with customers."),
        "false_description": (
            "The company builds and sells its own product or runs its own service, and its engineers work "
            "on that product."),
    },
}


def summary(b, f, rng):
    titles = Counter(j["title"] for j in b["jobs"])
    sample = rng.sample(b["jobs"], min(5, len(b["jobs"])))
    return json.dumps({
        "board_name": b["name"],
        "posting_count": f["n"],
        "distinct_title_share": f["distinct_title_ratio"],
        "most_copied_title_count": f["max_title_copies"],
        "department_count": f["depts"],
        "top_titles": [f"{t} (x{c})" for t, c in titles.most_common(12)],
        "sample_locations": sorted({j["location"] for j in b["jobs"]})[:10],
        "description_openings": [(j["text"] or "")[:400] for j in sample],
    }, ensure_ascii=False)


def step_gemini(out, question=None, cache_name="gemini.json"):
    question = question or QUESTION
    key = load_key("google_api_key")
    boards = load_boards(out)
    feats = json.loads((out / "features.json").read_text())
    cache_path = out / cache_name
    cache = json.loads(cache_path.read_text()) if cache_path.exists() else {}
    todo = [s for s in feats if s not in cache]
    print(f"{len(todo)} boards to ask", file=sys.stderr)

    def ask(slug):
        rng = random.Random(slug)
        body = {"model": "gemini-decision-1", "input": summary(boards[slug], feats[slug], rng), "questions": {"q": question}}
        for attempt in range(6):
            time.sleep(2.5)  # 2 threads -> ~45 requests a minute
            status, raw = http("https://generativelanguage.googleapis.com/v1beta/decisions",
                               headers={"x-goog-api-key": key}, body=body)
            if status == 200:
                d = json.loads(raw)
                return slug, {"p": d["answers"]["q"]["noul"], "tokens": d["usage"]["total_input_tokens"]}
            if status in (429, 500, 503, None):
                time.sleep(5 * (attempt + 1))
                continue
            return slug, {"error": status, "detail": raw[:300].decode("utf-8", "ignore")}
        return slug, {"error": "gave up"}

    # Free tier: 200 requests and 50,000 tokens a minute. ~1,000 tokens a board -> pace to ~40 a minute.
    with ThreadPoolExecutor(2) as ex:
        for i, (slug, res) in enumerate(ex.map(ask, todo)):
            cache[slug] = res
            if i % 20 == 0:
                cache_path.write_text(json.dumps(cache, indent=1))
                print(f"  {i}/{len(todo)}", file=sys.stderr)
    cache_path.write_text(json.dumps(cache, indent=1))
    errs = [s for s, r in cache.items() if "error" in r]
    print(f"done; {len(errs)} errors; tokens {sum(r.get('tokens', 0) for r in cache.values())}", file=sys.stderr)


# ---------------------------------------------------------------- step 4: labelling sheet

GEMINI_POOL = 0.2  # boards at or above this go into the flagged stratum
RANDOM_SAMPLE = 80  # unflagged boards sampled at random


def flagged(f, g):
    return f["block"] or bool(f["rules"]) or g.get("p", 0) >= GEMINI_POOL


def board_url(slug):
    ats, co = slug.split("/", 1)
    return {"greenhouse": f"https://job-boards.greenhouse.io/{co}", "lever": f"https://jobs.lever.co/{co}",
            "ashby": f"https://jobs.ashbyhq.com/{co}"}[ats]


def step_sheet(out):
    boards = load_boards(out)
    feats = json.loads((out / "features.json").read_text())
    gem = json.loads((out / "gemini.json").read_text())
    flag = sorted(s for s in feats if flagged(feats[s], gem.get(s, {})))
    rest = sorted(s for s in feats if s not in set(flag))
    rng = random.Random(102)
    sample = rng.sample(rest, min(RANDOM_SAMPLE, len(rest)))
    rng.shuffle(flag)
    pool = flag + sorted(sample)
    stratum = {x: "flagged" for x in flag} | {x: "random" for x in sample}
    (out / "strata.json").write_text(json.dumps({"flagged": flag, "random": sample, "rest_total": len(rest)}))
    items = []
    for s in pool:
        b, f = boards[s], feats[s]
        jobs = b["jobs"]
        r = random.Random(s)
        hit = next((m for j in jobs for m in [AGENCY_PHRASES.search(j["text"] or "")] if m), None)
        hit_text = None
        if hit:
            j = next(j for j in jobs if AGENCY_PHRASES.search(j["text"] or ""))
            i = AGENCY_PHRASES.search(j["text"]).start()
            hit_text = j["text"][max(0, i - 200): i + 250]
        items.append({
            "slug": s, "name": b["name"], "url": board_url(s), "n": f["n"], "depts": f["depts"],
            "titles": [f"{t} ×{c}" if c > 1 else t for t, c in Counter(j["title"] for j in jobs).most_common(15)],
            "locations": [f"{l} ×{c}" if c > 1 else l for l, c in Counter(j["location"] for j in jobs).most_common(8)],
            "openings": [(j["text"] or "")[:600] for j in r.sample(jobs, min(3, len(jobs)))],
            "client_mention": hit_text,
            "stratum": stratum[s],
        })
    page = SHEET.replace("__DATA__", json.dumps(items, ensure_ascii=False).replace("</", "<\\/"))
    (out / "labelling.html").write_text(page)
    print(f"sheet: {len(flag)} flagged + {len(sample)} random of {len(rest)} unflagged = {len(pool)} boards", file=sys.stderr)


SHEET = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>PROTOTYPE: Aggregator labelling (#102)</title>
<style>
 body{font:15px/1.45 system-ui,sans-serif;margin:0;background:#f6f6f4;color:#222}
 header{position:sticky;top:0;background:#fff;border-bottom:1px solid #ddd;padding:10px 20px;z-index:2}
 header h1{font-size:16px;margin:0 0 4px} header p{margin:2px 0;font-size:13px;color:#555}
 .tabs{display:flex;gap:8px;margin-top:8px;flex-wrap:wrap;align-items:center}
 .tab{display:flex;flex-direction:column;gap:3px;min-width:260px;padding:6px 10px;border:1px solid #ccc;border-radius:6px;background:#fff;cursor:pointer;text-align:left}
 .tab.on{border-color:#333;box-shadow:inset 0 0 0 1px #333}
 .tab small{color:#555} .prog{height:8px;background:#e4e4e0;border-radius:4px;overflow:hidden}
 .prog i{display:block;height:100%;background:#3a7d44;width:0;transition:width .2s}
 main{max-width:980px;margin:0 auto;padding:16px 20px 120px}
 .card{background:#fff;border:1px solid #ddd;border-radius:8px;padding:16px 18px}
 .card h2{margin:0 0 2px;font-size:20px} .meta{color:#666;font-size:13px;margin-bottom:10px}
 .cols{display:grid;grid-template-columns:1fr 1fr;gap:14px} ul{margin:4px 0;padding-left:18px}
 .open{background:#fafafa;border-left:3px solid #ccc;padding:6px 10px;margin:6px 0;font-size:13px;white-space:pre-wrap}
 .client{border-left-color:#c80}
 .bar{position:fixed;bottom:0;left:0;right:0;background:#fff;border-top:1px solid #ddd;padding:10px 20px;display:flex;gap:10px;align-items:center;justify-content:center;flex-wrap:wrap}
 button{font:inherit;padding:8px 14px;border-radius:6px;border:1px solid #bbb;background:#fff;cursor:pointer}
 button.sel{outline:3px solid #333} .agg{background:#fde2e1} .emp{background:#e1f3e3} .uns{background:#eee} .con{background:#e3e8fb} tr.c{background:#e3e8fb}
 h3{font-size:13px;text-transform:uppercase;letter-spacing:.04em;color:#777;margin:12px 0 2px}
 table{width:100%;border-collapse:collapse;background:#fff;font-size:13px} td,th{border-bottom:1px solid #e6e6e6;padding:6px 8px;vertical-align:top;text-align:left}
 tr.a{background:#fde2e1} tr.u{background:#eee} td.btns{white-space:nowrap} td.btns button{padding:3px 8px;font-size:12px}
 .note{background:#fff8dc;border:1px solid #e8d98a;border-radius:6px;padding:8px 12px;margin-bottom:10px;font-size:14px}
</style></head><body>
<header><h1>PROTOTYPE, throwaway: label boards (ticket "Aggregator check")</h1>
<p><b>Aggregator</b>: a board carrying jobs that are not the company's own (aggregators, reposters, staffing and recruiting agencies).
A contractor or consultancy hiring its <i>own</i> staff is an <b>Employer</b>; mark it <b>IT services / consulting</b> if it is one you'd rather not see.
Labels save in this browser as you go.</p>
<div class="tabs">
 <button class="tab" id="t1" onclick="show(1)"><b>Part 1: read <span id="n1"></span> boards</b><div class="prog"><i id="p1"></i></div><small id="s1"></small></button>
 <button class="tab" id="t2" onclick="show(2)"><b>Part 2: scan a list of <span id="n2"></span></b><div class="prog"><i id="p2"></i></div><small id="s2"></small></button>
 <button onclick="dl()">Download labels.json</button>
</div></header>
<main id="main"></main>
<div class="bar" id="bar1">
 <button onclick="go(-1)">← Prev</button>
 <button class="agg" id="b-aggregator" onclick="lab('aggregator')">Aggregator (a)</button>
 <button class="emp" id="b-employer" onclick="lab('employer')">Employer (e)</button>
 <button class="con" id="b-consulting" onclick="lab('consulting')">IT services / consulting (c)</button>
 <button class="uns" id="b-unsure" onclick="lab('unsure')">Unsure (u)</button>
 <button onclick="go(1)">Next →</button>
 <button onclick="nextUnlabelled()">Next unlabelled</button>
 <small>keys: a / e / c / u, ← →, o opens the board</small>
</div>
<script>
const DATA = __DATA__;
const KEY = "agg-labels-102", SCANNED = "agg-scanned-102";
const CARDS = DATA.filter(d => d.stratum === "flagged"), LIST = DATA.filter(d => d.stratum === "random");
let labels = JSON.parse(localStorage.getItem(KEY) || "{}");
let scanned = localStorage.getItem(SCANNED) === "1";
let part = 1, i = 0;
const esc = s => (s ?? "").replace(/[&<>]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;"}[c]));
const save = () => { localStorage.setItem(KEY, JSON.stringify(labels)); localStorage.setItem(SCANNED, scanned ? "1" : "0"); progress(); };
function progress(){
  const done = CARDS.filter(x => labels[x.slug]).length;
  document.getElementById("n1").textContent = CARDS.length;
  document.getElementById("n2").textContent = LIST.length;
  document.getElementById("p1").style.width = (100 * done / CARDS.length) + "%";
  document.getElementById("s1").textContent = `${done} of ${CARDS.length} labelled` + (part === 1 ? ` · showing ${i + 1}` : "");
  const marked = LIST.filter(x => labels[x.slug] && labels[x.slug] !== "employer").length;
  document.getElementById("p2").style.width = scanned ? "100%" : "0";
  document.getElementById("s2").textContent = (scanned ? "scanned" : "not scanned yet") + ` · ${marked} marked not-Employer`;
  document.getElementById("t1").classList.toggle("on", part === 1);
  document.getElementById("t2").classList.toggle("on", part === 2);
}
function show(p){ part = p; document.getElementById("bar1").style.display = p === 1 ? "flex" : "none"; p === 1 ? renderCard() : renderList(); }
function renderCard(){
  const d = CARDS[i];
  document.getElementById("main").innerHTML = `<div class="card">
   <h2>${esc(d.name)}</h2>
   <div class="meta">${esc(d.slug)} · ${d.n} postings · ${d.depts} departments · <a href="${d.url}" target="_blank" rel="noopener">open board</a></div>
   <div class="cols"><div><h3>Top titles</h3><ul>${d.titles.map(t=>`<li>${esc(t)}</li>`).join("")}</ul></div>
   <div><h3>Top locations</h3><ul>${d.locations.map(t=>`<li>${esc(t)}</li>`).join("")}</ul></div></div>
   ${d.client_mention ? `<h3>A description mentioning a client or agency</h3><div class="open client">…${esc(d.client_mention)}…</div>` : ""}
   <h3>Description openings (random postings)</h3>${d.openings.map(o=>`<div class="open">${esc(o)}</div>`).join("")}</div>`;
  for (const k of ["aggregator","employer","consulting","unsure"]) document.getElementById("b-"+k).classList.toggle("sel", labels[d.slug]===k);
  progress(); window.scrollTo(0,0);
}
function renderList(){
  const rows = LIST.map(d => { const l = labels[d.slug] || "employer";
    return `<tr class="${l==="aggregator"?"a":l==="unsure"?"u":l==="consulting"?"c":""}"><td><b>${esc(d.name)}</b><br><a href="${d.url}" target="_blank" rel="noopener">${esc(d.slug)}</a></td>
     <td>${d.n}</td><td>${d.titles.slice(0,4).map(esc).join("<br>")}</td>
     <td class="btns"><button class="agg ${l==="aggregator"?"sel":""}" onclick="mark('${d.slug}','aggregator')">Aggregator</button>
     <button class="con ${l==="consulting"?"sel":""}" onclick="mark('${d.slug}','consulting')">IT services</button>
     <button class="uns ${l==="unsure"?"sel":""}" onclick="mark('${d.slug}','unsure')">Unsure</button>
     <button class="emp ${l==="employer"?"sel":""}" onclick="mark('${d.slug}','employer')">Employer</button></td></tr>`; }).join("");
  document.getElementById("main").innerHTML = `<div class="note">A random sample of boards that <b>no layer flagged</b>. Every row counts as
   <b>Employer</b> unless you mark it Aggregator, IT services or Unsure. Skim the names and titles; open a board only if something looks off.</div>
   <table><tr><th>Board</th><th>Postings</th><th>Top titles</th><th></th></tr>${rows}</table>
   <p><label><input type="checkbox" id="scanned" ${scanned?"checked":""} onchange="scanned=this.checked;save()"> I've scanned the whole list</label></p>`;
  progress();
}
function mark(slug, k){ labels[slug] = k; save(); renderList(); }
function lab(k){ labels[CARDS[i].slug]=k; save(); if(i<CARDS.length-1) i++; renderCard(); }
function go(n){ i=Math.max(0,Math.min(CARDS.length-1,i+n)); renderCard(); }
function nextUnlabelled(){ const j=CARDS.findIndex((x,k)=>k>i&&!labels[x.slug]); const k=j>=0?j:CARDS.findIndex(x=>!labels[x.slug]); if(k>=0){i=k;renderCard();} else show(2); }
function dl(){
  const left = CARDS.filter(x => !labels[x.slug]).length;
  if ((left || !scanned) && !confirm(`${left} Part 1 boards unlabelled; Part 2 ${scanned ? "scanned" : "not marked as scanned"}. Download anyway?`)) return;
  const out = {...labels};
  if (scanned) for (const d of LIST) out[d.slug] ??= "employer";
  const a=document.createElement("a"); a.href=URL.createObjectURL(new Blob([JSON.stringify(out,null,1)],{type:"application/json"})); a.download="labels.json"; a.click(); }
document.addEventListener("keydown", e => { if(part!==1||e.target.tagName==="INPUT") return;
  ({a:()=>lab("aggregator"),e:()=>lab("employer"),u:()=>lab("unsure"),c:()=>lab("consulting"),ArrowLeft:()=>go(-1),ArrowRight:()=>go(1),o:()=>window.open(CARDS[i].url,"_blank")})[e.key]?.(); });
const first = CARDS.findIndex(x => !labels[x.slug]); i = first >= 0 ? first : 0;
show(1);
</script></body></html>
"""


# ---------------------------------------------------------------- step 4b: top-up sheet for the IT question

IT_TOPUP = 0.5  # unlabelled boards the IT question scores at or above this get labelled in a top-up


def step_sheet_it(out, labels_path):
    boards = load_boards(out)
    feats = json.loads((out / "features.json").read_text())
    gi = json.loads((out / "gemini_it.json").read_text())
    labels = json.loads(labels_path.read_text())
    # One line per company from a web search, with its source, gathered after the user asked for it.
    web = json.loads((out / "web_notes.json").read_text()) if (out / "web_notes.json").exists() else {}
    todo = [s for s in feats if gi[s]["p"] >= IT_TOPUP and (s not in labels or labels[s] == "employer")]
    random.Random(1021).shuffle(todo)
    items = []
    for s in todo:
        b = boards[s]
        jobs = b["jobs"]
        opening = next((j["text"] for j in random.Random(s).sample(jobs, len(jobs)) if j["text"]), "")[:450]
        items.append({"slug": s, "name": b["name"], "url": board_url(s), "n": len(jobs),
                      "titles": [t for t, _ in Counter(j["title"] for j in jobs).most_common(4)],
                      "opening": opening, "was": labels.get(s), "web": web.get(s)})
    (out / "topup_it.json").write_text(json.dumps(todo))
    (out / "labelling-it.html").write_text(SHEET_IT.replace("__DATA__", json.dumps(items, ensure_ascii=False).replace("</", "<\\/")))
    print(f"top-up sheet: {len(todo)} boards ({sum(1 for i in items if i['was'])} relabels)", file=sys.stderr)


SHEET_IT = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>PROTOTYPE: IT services top-up (#102)</title>
<style>
 body{font:14px/1.45 system-ui,sans-serif;margin:0;background:#f6f6f4;color:#222}
 header{position:sticky;top:0;background:#fff;border-bottom:1px solid #ddd;padding:10px 20px;z-index:2}
 header h1{font-size:16px;margin:0 0 4px} header p{margin:2px 0;font-size:13px;color:#555}
 .prog{height:10px;background:#e4e4e0;border-radius:5px;overflow:hidden;max-width:420px;margin:6px 0}
 .prog i{display:block;height:100%;background:#3a7d44;width:0;transition:width .2s}
 main{max-width:1100px;margin:0 auto;padding:12px 20px 60px}
 table{width:100%;border-collapse:collapse;background:#fff} td,th{border-bottom:1px solid #e6e6e6;padding:7px 8px;vertical-align:top;text-align:left}
 td.o{font-size:12px;color:#444;max-width:380px} td.w{font-size:13px;max-width:260px} td.btns{white-space:nowrap}
 button{font:inherit;font-size:12px;padding:4px 8px;border-radius:6px;border:1px solid #bbb;background:#fff;cursor:pointer;margin:1px}
 button.sel{outline:3px solid #333} .agg{background:#fde2e1} .emp{background:#e1f3e3} .uns{background:#eee} .con{background:#e3e8fb}
 tr.aggregator{background:#fde2e1} tr.consulting{background:#e3e8fb} tr.employer{background:#e1f3e3} tr.unsure{background:#eee}
 .was{font-size:11px;color:#a33}
</style></head><body>
<header><h1>PROTOTYPE, throwaway: IT services top-up (ticket "Aggregator check")</h1>
<p>Boards the new IT services question flags that you haven't labelled yet, plus three you left as Employer in the list. No defaults: pick one per row.
<b>IT services</b> = sells engineering, IT or consulting work to clients (consultancy, agency, outsourcing, staff augmentation).
<b>Employer</b> = builds its own product. <b>Aggregator</b> = jobs at other companies.</p>
<div class="prog"><i id="p"></i></div><span id="s"></span> &nbsp; <button onclick="dl()">Download labels-it.json</button></header>
<main><table><tr><th>Board</th><th>What they sell (web search)</th><th>Top titles</th><th>A description opening</th><th></th></tr><tbody id="rows"></tbody></table></main>
<script>
const DATA = __DATA__;
const KEY = "agg-labels-102-it";
let labels = JSON.parse(localStorage.getItem(KEY) || "{}");
const esc = s => (s ?? "").replace(/[&<>]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;"}[c]));
const B = [["consulting","con","IT services"],["employer","emp","Employer"],["aggregator","agg","Aggregator"],["unsure","uns","Unsure"]];
function render(){
  document.getElementById("rows").innerHTML = DATA.map(d => { const l = labels[d.slug] || "";
    return `<tr class="${l}"><td><b>${esc(d.name)}</b><br><a href="${d.url}" target="_blank" rel="noopener">${esc(d.slug)}</a><br>${d.n} postings
      ${d.was ? `<div class="was">you marked: ${d.was} (in the list)</div>` : ""}</td>
      <td class="w">${d.web ? `${esc(d.web[0])}<br><a href="${d.web[1]}" target="_blank" rel="noopener">source</a>` : ""}</td>
      <td>${d.titles.map(esc).join("<br>")}</td><td class="o">${esc(d.opening)}</td>
      <td class="btns">${B.map(([k,c,t]) => `<button class="${c} ${l===k?"sel":""}" onclick="mark('${d.slug}','${k}')">${t}</button>`).join("<br>")}</td></tr>`; }).join("");
  const done = DATA.filter(d => labels[d.slug]).length;
  document.getElementById("p").style.width = (100 * done / DATA.length) + "%";
  document.getElementById("s").textContent = `${done} of ${DATA.length} labelled`;
}
function mark(slug, k){ labels[slug] = k; localStorage.setItem(KEY, JSON.stringify(labels)); render(); }
function dl(){ const left = DATA.filter(d => !labels[d.slug]).length;
  if (left && !confirm(`${left} rows unlabelled. Download anyway?`)) return;
  const a=document.createElement("a"); a.href=URL.createObjectURL(new Blob([JSON.stringify(labels,null,1)],{type:"application/json"})); a.download="labels-it.json"; a.click(); }
render();
</script></body></html>
"""


# ---------------------------------------------------------------- step 5: score

def prf(pred, truth, slugs):
    tp = sum(1 for s in slugs if pred(s) and truth[s])
    fp = sum(1 for s in slugs if pred(s) and not truth[s])
    fn = sum(1 for s in slugs if not pred(s) and truth[s])
    return tp, fp, fn


WIDE = False  # score with IT services / consulting counted as unwanted too (--wide)


def step_score(out, labels_path):
    feats = json.loads((out / "features.json").read_text())
    gem = json.loads((out / "gemini.json").read_text())
    strata = json.loads((out / "strata.json").read_text())
    labels = json.loads(labels_path.read_text())
    target = ("aggregator", "consulting") if WIDE else ("aggregator",)
    truth = {s: v in target for s, v in labels.items() if v in ("aggregator", "employer", "consulting")}
    slugs = sorted(truth)
    rand = [s for s in strata["random"] if s in truth]
    # Aggregators among unflagged boards, extrapolated from the random sample to all unflagged boards.
    missed_est = sum(truth[s] for s in rand) / max(1, len(rand)) * strata["rest_total"]
    L = []
    w = L.append
    w(f"Labelled: {len(labels)} ({Counter(labels.values())}); flagged stratum {len(strata['flagged'])},"
      f" random stratum {len(strata['random'])} of {strata['rest_total']} unflagged.")
    w(f"Aggregators in the random sample: {sum(truth[s] for s in rand)} of {len(rand)}"
      f" -> about {missed_est:.1f} among all unflagged boards.\n")
    w("| layer | flags | TP | FP | FN (labelled) | precision | recall (labelled) | recall (est., incl. unflagged) |")
    w("|---|---|---|---|---|---|---|---|")
    total_agg = sum(truth.values()) - sum(truth[s] for s in rand) + missed_est

    def row(name, pred):
        tp, fp, fn = prf(pred, truth, slugs)
        flags = sum(1 for s in feats if pred(s))
        w(f"| {name} | {flags} | {tp} | {fp} | {fn} | {tp / max(1, tp + fp):.2f} | {tp / max(1, tp + fn):.2f}"
          f" | {tp / max(1e-9, total_agg):.2f} |")

    row("block list (seed)", lambda s: feats[s]["block"])
    for r in RULES:
        row(f"rule: {r}", lambda s, r=r: r in feats[s]["rules"])
    row("rules (any)", lambda s: bool(feats[s]["rules"]))
    for t in (0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9):
        row(f"gemini >= {t}", lambda s, t=t: gem.get(s, {}).get("p", 0) >= t)
    for t in (0.5, 0.7, 0.9):
        row(f"all three (gemini >= {t})", lambda s, t=t: feats[s]["block"] or bool(feats[s]["rules"]) or gem.get(s, {}).get("p", 0) >= t)
    w("\nPer board (labelled), sorted by gemini p:\n")
    w("| board | label | n | block | rules | gemini p |")
    w("|---|---|---|---|---|---|")
    for s in sorted(slugs, key=lambda s: -gem.get(s, {}).get("p", 0)):
        f = feats[s]
        w(f"| {s} | {labels[s]} | {f['n']} | {'x' if f['block'] else ''} | {', '.join(f['rules'])} | {gem.get(s, {}).get('p', 0):.2f} |")
    report = "\n".join(L) + "\n"
    (out / "score.md").write_text(report)
    print(report)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("step", choices=["boards", "features", "gemini", "gemini-it", "sheet", "sheet-it", "score"])
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--search-cache", type=Path)
    ap.add_argument("--labels", type=Path)
    ap.add_argument("--wide", action="store_true", help="count IT services / consulting labels as positives")
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    if a.step == "boards":
        step_boards(a.out, a.search_cache)
    elif a.step == "features":
        step_features(a.out)
    elif a.step == "gemini":
        step_gemini(a.out)
    elif a.step == "gemini-it":
        step_gemini(a.out, IT_QUESTION, "gemini_it.json")
    elif a.step == "sheet-it":
        step_sheet_it(a.out, a.labels)
    elif a.step == "sheet":
        step_sheet(a.out)
    elif a.step == "score":
        WIDE = a.wide
        step_score(a.out, a.labels)
