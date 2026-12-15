"""PROTOTYPE, throwaway: Screening threshold check for ticket #98 (Phase 2 map #87).

Not production code. Answers: how does gemini-decision-1 score real titles, locations and
Focuses, and what thresholds separate yes from no?

Screening Rules used (the user's choice for this check):
  Target Titles: Staff Software Engineer, Senior Software Engineer, Data Engineer
  Focuses: "data-heavy", "backend-heavy" on both Software Engineer titles; none on Data Engineer
  Acceptable Locations: New York City (on-site or hybrid), Remote within the US

Steps, each cached in screening-threshold-data/ (git-ignored) so a rerun spends nothing:

  python3 screening_threshold_check.py sample   # picks postings from the aggregator check's board cache + the app DB
  python3 screening_threshold_check.py links    # posting URLs and ATS workplace fields (for the sheet and the rescore)
  python3 screening_threshold_check.py score    # title/location wordings, Focuses, quick match
  python3 screening_threshold_check.py sheet    # writes labelling.html for the user
  python3 screening_threshold_check.py report --labels <labels.json>

The Google key is read from .scratch/.env (google_api_key) and never printed. The Career Profile
and Preferences are read from the running app's database at score time and never written to disk.
"""

import argparse
import glob
import gzip
import json
import random
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
MAIN = next((p for p in (REPO, REPO.parents[2]) if (p / ".scratch/.env").exists()), REPO)
ENV = MAIN / ".scratch/.env"
OUT = HERE / "screening-threshold-data"
BOARDS = MAIN / ".claude/worktrees/aggregator-check/.scratch/job-scout-phase-2/prototypes/aggregator-check-data"
DB_CONTAINER = "job_scout-db-1"
URL = "https://generativelanguage.googleapis.com/v1beta/decisions"

TARGETS = {"staff_swe": "Staff Software Engineer", "senior_swe": "Senior Software Engineer", "data_eng": "Data Engineer"}
FOCUS_TITLES = {"staff_swe", "senior_swe"}
FOCUSES = {"data": "data-heavy", "backend": "backend-heavy"}


# ---------------------------------------------------------------- plumbing

def load_key(name):
    for line in ENV.read_text().splitlines():
        if "=" in line and not line.strip().startswith("#"):
            k, v = line.split("=", 1)
            if k.strip().lower() == name:
                return v.strip().strip("\"'")
    raise SystemExit(f"{name} missing from .scratch/.env")


def decide(key, inp, questions):
    body = json.dumps({"model": "gemini-decision-1", "input": inp, "questions": questions}).encode()
    for attempt in range(6):
        req = urllib.request.Request(URL, data=body, headers={"x-goog-api-key": key, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                d = json.loads(r.read())
                return {"answers": d["answers"], "tokens": d["usage"]["total_input_tokens"]}
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 503):
                time.sleep(5 * (attempt + 1))
                continue
            return {"error": e.code, "detail": e.read()[:300].decode("utf-8", "ignore")}
        except Exception as e:  # network
            time.sleep(5 * (attempt + 1))
            err = str(e)
    return {"error": "gave up", "detail": err}


def sql_json(query):
    """Run a query that returns one JSON value, in the app's Postgres container."""
    out = subprocess.run(["docker", "exec", DB_CONTAINER, "psql", "-U", "job_scout", "-d", "job_scout", "-At", "-c", query],
                         check=True, capture_output=True, text=True).stdout
    return json.loads(out or "null")


# ---------------------------------------------------------------- step 1: sample

# Title strata: (name, regex on title, how many). Order matters: a title lands in the first stratum it matches.
TITLE_STRATA = [
    ("data-entry", r"data entry", 2),
    ("sales-eng", r"sales engineer", 2),
    ("forward-deployed", r"forward deployed", 2),
    ("solutions-eng", r"solutions engineer", 2),
    ("sre", r"site reliability engineer", 2),
    ("security-eng", r"security engineer", 2),
    ("eng-manager", r"engineering manager", 3),
    ("product-manager", r"product manager", 2),
    ("design-systems", r"design systems", 2),
    ("data-scientist", r"data scientist", 2),
    ("data-analyst", r"data analyst", 2),
    ("analytics-eng", r"analytics engineer", 3),
    ("ml-eng", r"machine learning engineer", 3),
    ("mts", r"member of technical staff", 3),
    ("principal-swe", r"principal software engineer", 3),
    ("senior-staff", r"senior staff", 3),
    ("staff-or-senior-swe", r"(staff|senior)\s*/\s*(staff|senior)", 2),
    ("data-eng", r"\bdata (platform |infrastructure )?engineer\b", 8),
    ("staff-swe", r"^staff software engineer", 8),
    ("senior-swe", r"^(senior|sr\.?) software engineer", 8),
    ("senior-specialty", r"^(senior|sr\.?) (backend|back-end|frontend|front-end|full.?stack|platform|infrastructure|mobile|ios|android) engineer", 6),
    ("staff-engineer", r"^staff engineer\b|staff (backend|frontend|full.?stack|platform|infrastructure) engineer", 4),
    ("swe-no-level", r"^software engineer\b", 3),
    ("lead-swe", r"^(lead|principal) (backend|data|software)", 2),
]

# Location strata: (name, predicate on location string, how many).
NYC = r"new york|\bnyc\b|brooklyn|manhattan"
NON_US = r"\b(uk|united kingdom|london|canada|toronto|latam|latin america|brazil|são paulo|sao paulo|mexico|europe|emea|india|germany|poland|spain|apac|singapore|australia|ireland|dublin)\b"
LOC_STRATA = [
    ("multi-with-nyc", lambda l: ("|" in l or ";" in l) and re.search(NYC, l, re.I), 5),
    ("multi-no-nyc", lambda l: ("|" in l or ";" in l) and not re.search(NYC, l, re.I) and not re.search("remote", l, re.I), 3),
    ("remote-mixed", lambda l: re.search("remote", l, re.I) and re.search(r"us|united states|usa", l, re.I) and re.search(r"canada|north america|americas", l, re.I), 3),
    ("remote-non-us", lambda l: re.search("remote", l, re.I) and re.search(NON_US, l, re.I) and not re.search(r"\b(us|usa|united states)\b", l, re.I), 6),
    ("remote-us", lambda l: re.search("remote", l, re.I) and re.search(r"\b(us|usa|united states)\b", l, re.I), 7),
    ("nyc-remote", lambda l: re.search("remote", l, re.I) and re.search(NYC, l, re.I), 3),
    ("remote-bare", lambda l: re.fullmatch(r"\s*remote\s*", l, re.I), 2),
    ("nyc", lambda l: re.search(NYC, l, re.I), 7),
    ("hybrid-bare", lambda l: re.fullmatch(r"\s*hybrid\s*", l, re.I), 1),
    ("us-bare", lambda l: re.fullmatch(r"\s*(united states|usa|us)\s*", l, re.I), 2),
    ("new-york-state", lambda l: re.search(r"albany|buffalo|rochester, ny|syracuse|long island|white plains|jersey city|hoboken|newark", l, re.I), 2),
    ("other-us-city", lambda l: re.search(r"san francisco|seattle|austin|chicago|boston|los angeles|denver", l, re.I), 4),
    ("non-us-city", lambda l: re.search(r"london|toronto|bengaluru|dublin|paris|berlin|tokyo|singapore", l, re.I), 4),
]

FOCUS_KEYWORDS = r"\b(data|backend|back-end|platform|infrastructure|distributed|storage|pipeline|database|api)\b"
FOCUS_OTHER = r"\b(frontend|front-end|full.?stack|mobile|ios|android|product|growth|web|ux|ui)\b"


def board_jobs():
    labels = json.loads((BOARDS / "labels-merged.json").read_text())
    gem = json.loads((BOARDS / "gemini.json").read_text())
    jobs = []
    for f in sorted(glob.glob(str(BOARDS / "boards/*.json.gz"))):
        slug = Path(f).name[:-8].replace("__", "/", 1)
        if labels.get(slug, "employer") != "employer" or gem.get(slug, {}).get("p", 0) >= 0.4:
            continue
        b = json.load(gzip.open(f))
        if not b:
            continue
        for k, j in enumerate(b["jobs"]):
            if j["title"].strip() and j["location"].strip():
                jobs.append({"id": f"{slug}#{k}", "company": b["name"], "title": j["title"].strip(),
                             "location": j["location"].strip(), "text": j["text"] or ""})
    return jobs


def own_postings():
    rows = sql_json("""select json_agg(json_build_object('id', 'own#' || p.id, 'company', p.company, 'title', p.title,
        'location', coalesce(p.location_text, ''), 'text', p.description, 'triage', t.value) order by p.id)
        from job_postings p left join triages t on t.job_posting_id = p.id""")
    return rows or []


def step_sample():
    OUT.mkdir(exist_ok=True)
    rng = random.Random(98)
    jobs = board_jobs()
    rng.shuffle(jobs)
    own = own_postings()
    print(f"{len(jobs)} board jobs on employer boards, {len(own)} own postings", file=sys.stderr)

    picked, seen_titles, seen_locs = {}, set(), set()

    def take(j, why):
        picked.setdefault(j["id"], {**j, "why": []})["why"].append(why)

    for j in own:
        take(j, "own")
    for name, pat, n in TITLE_STRATA:
        got = 0
        for j in jobs:
            t = j["title"].lower()
            first = next((s for s, p, _ in TITLE_STRATA if re.search(p, t, re.I)), None)
            if first == name and t not in seen_titles:
                take(j, f"title:{name}")
                seen_titles.add(t)
                got += 1
                if got == n:
                    break
    for name, pred, n in LOC_STRATA:
        got = 0
        for j in jobs:
            loc = j["location"]
            first = next((s for s, p, _ in LOC_STRATA if p(loc)), None)
            if first == name and loc.lower() not in seen_locs and j["id"] not in picked:
                take(j, f"loc:{name}")
                seen_locs.add(loc.lower())
                got += 1
                if got == n:
                    break
    tl = list(picked.values())

    # Focus set: the user's own postings plus Senior/Staff SWE postings in acceptable places,
    # half with data/backend keywords in the title and half without.
    swe = [j for j in jobs if re.search(r"^(senior|sr\.?|staff) (software )?engineer\b", j["title"], re.I)
           and re.search(NYC + r"|remote.*\b(us|usa|united states)\b|\b(us|usa|united states)\b.*remote", j["location"], re.I)
           and len(j["text"]) > 1500]
    kw = [j for j in swe if re.search(FOCUS_KEYWORDS, j["title"], re.I)]
    other = [j for j in swe if not re.search(FOCUS_KEYWORDS, j["title"], re.I)]
    focus, companies = list(own), {}
    for pool, n in ((kw, 14), (other, 14)):
        got = 0
        for j in pool:
            if companies.get(j["company"], 0) >= 1:
                continue  # one posting per company keeps the set varied
            companies[j["company"]] = 1
            focus.append(j)
            got += 1
            if got == n:
                break

    (OUT / "titles_locations.json").write_text(json.dumps([{k: v for k, v in j.items() if k != "text"} for j in tl], indent=1))
    (OUT / "focus.json").write_text(json.dumps(focus, indent=1))
    print(f"title/location set: {len(tl)}; focus set: {len(focus)}", file=sys.stderr)


# ---------------------------------------------------------------- step 1b: links and workplace fields

def fetch_raw(ats, company):
    """-> [{title, location, url, workplace}] straight from the ATS API, or None."""
    def get(url):
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (job-scout prototype)", "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=40) as r:
                return json.loads(r.read())
        except Exception:
            return None
    if ats == "greenhouse":
        for base in ("boards-api.greenhouse.io", "boards-api.eu.greenhouse.io"):
            d = get(f"https://{base}/v1/boards/{company}/jobs?content=true")
            if d:
                return [{"title": j.get("title", "").strip(), "location": ((j.get("location") or {}).get("name") or "").strip(),
                         "url": j.get("absolute_url"),
                         "workplace": {"offices": [o.get("name") for o in j.get("offices") or []],
                                       "metadata": {m.get("name"): m.get("value") for m in j.get("metadata") or []
                                                    if re.search(r"remote|workplace|location|hybrid|office", m.get("name") or "", re.I)}}}
                        for j in d.get("jobs", [])]
        return None
    if ats == "lever":
        for base in ("api.lever.co", "api.eu.lever.co"):
            d = get(f"https://{base}/v0/postings/{company}?mode=json")
            if d is not None:
                out = []
                for j in d:
                    cat = j.get("categories") or {}
                    locs = [cat.get("location") or ""] + (cat.get("allLocations") or [])
                    out.append({"title": j.get("text", "").strip(), "location": " | ".join(dict.fromkeys(filter(None, locs))).strip(),
                                "url": j.get("hostedUrl"), "workplace": {"workplaceType": j.get("workplaceType")}})
                return out
        return None
    if ats == "ashby":
        d = get(f"https://api.ashbyhq.com/posting-api/job-board/{company}")
        if not d:
            return None
        out = []
        for j in d.get("jobs", []):
            locs = [j.get("location") or ""] + [s.get("location", "") for s in j.get("secondaryLocations") or []]
            out.append({"title": j.get("title", "").strip(), "location": " | ".join(filter(None, locs)).strip(), "url": j.get("jobUrl"),
                        "workplace": {"isRemote": j.get("isRemote"), "workplaceType": j.get("workplaceType")}})
        return out
    raise ValueError(ats)


def board_url(slug):
    ats, co = slug.split("/", 1)
    return {"greenhouse": f"https://job-boards.greenhouse.io/{co}", "lever": f"https://jobs.lever.co/{co}",
            "ashby": f"https://jobs.ashbyhq.com/{co}"}[ats]


def step_links():
    tl = json.loads((OUT / "titles_locations.json").read_text())
    focus = json.loads((OUT / "focus.json").read_text())
    items = {j["id"]: j for j in tl + focus}
    links = {}
    own = sql_json("select json_object_agg('own#' || id, coalesce(url, '')) from job_postings") or {}
    for jid, url in own.items():
        if jid in items:
            links[jid] = {"url": url or None, "live": bool(url), "workplace": None}
    slugs = sorted({jid.split("#")[0] for jid in items if not jid.startswith("own#")})

    def one(slug):
        ats, co = slug.split("/", 1)
        return slug, fetch_raw(ats, co)

    with ThreadPoolExecutor(6) as ex:
        raw = dict(ex.map(one, slugs))
    for jid, j in items.items():
        if jid.startswith("own#"):
            continue
        slug = jid.split("#")[0]
        rows = raw.get(slug) or []
        hit = next((r for r in rows if r["title"] == j["title"] and r["location"] == j["location"]), None) \
            or next((r for r in rows if r["title"] == j["title"]), None)
        links[jid] = {"url": hit["url"] if hit else board_url(slug), "live": bool(hit), "workplace": hit["workplace"] if hit else None}
    (OUT / "links.json").write_text(json.dumps(links, indent=1))
    print(f"links: {sum(v['live'] for v in links.values())} postings still live, "
          f"{sum(not v['live'] for v in links.values())} closed (board link); {sum(r is None for r in raw.values())} boards failed",
          file=sys.stderr)


# ---------------------------------------------------------------- step 2: score

TITLE_CRITERIA = {
    "true_description": "The job is one of the target roles: the same kind of work at the same level. Words that only add a team, "
                        "product area or technology (e.g. 'Staff Software Engineer, Payments') do not change the role.",
    "false_description": "The job is different work (e.g. sales, site reliability, security, data science, analytics, "
                         "management, product, design) or a different level from every target title.",
}

Q_TITLE_ONE = {"type": "noul",
               "instructions": "Is the job title in `title` the same role as one of these target titles: "
                               + "; ".join(TARGETS.values()) + "?",
               "criteria": TITLE_CRITERIA}

Q_TITLE_EACH = {f"title_{k}": {"type": "noul", "instructions": f"Is the job title in `title` the same role as the target title '{v}'?",
                               "criteria": TITLE_CRITERIA} for k, v in TARGETS.items()}

Q_TITLE_CHOICE = {"type": "choice",
                  "instructions": "Which target title is the job in `title` the same role as? Same kind of work at the same level; "
                                  "words that only add a team, product area or technology do not change the role.",
                  "criteria": {**TARGETS, "other": "None of the target titles: different work or a different level."}}

Q_LOCATION = {"type": "noul",
              "instructions": "Is the job in `location` somewhere the candidate accepts: on-site or hybrid in New York City "
                              "(including its metro area), or remote within the United States? If several places are listed, "
                              "answer yes when any one of them is acceptable.",
              "criteria": {"true_description": "At least one listed place is in the New York City area, or the job is remote "
                                               "and open to people in the United States.",
                           "false_description": "Every listed place is outside the New York City area and not remote, or the "
                                                "job is remote only outside the United States."}}


# Second title wording, after the first labels: a level word in a Target Title binds; a bare title means any level.
TITLE_CRITERIA_V2 = {
    "true_description": "The job is one of the target roles. A target title that names a level (Senior, Staff) matches only "
                        "that level; a target title without a level (Data Engineer) matches that role at any level. Words that "
                        "only add a team, product area or technology (e.g. 'Staff Software Engineer, Payments', 'Senior Backend "
                        "Engineer') do not change the role.",
    "false_description": "The job is different work (e.g. sales, site reliability, security, data science, analytics, machine "
                         "learning, management, product, design), or a software engineering job at a level other than Senior or "
                         "Staff (e.g. Senior Staff, Principal, Lead, or no level).",
}
Q_TITLE_V2 = {"type": "noul",
              "instructions": "Is the job title in `title` the same role as one of these target titles: "
                              + "; ".join(TARGETS.values()) + "?",
              "criteria": TITLE_CRITERIA_V2}


# Third title wording: general rules only, so it works for any user's Target Titles (the role list is the only input).
TITLE_CRITERIA_V3 = {
    "true_description": "The job is the same kind of work as one of the target titles. If a target title names a level (such as "
                        "Junior, Senior, Staff, Principal or Lead), the job must be at that level; if it names no level, any "
                        "level matches. Words that only add a team, product area, technology or specialty do not change the role.",
    "false_description": "The job is a different kind of work, even if its title shares words with a target title, or it is at "
                         "a different level than the target title names.",
}
Q_TITLE_V3 = {"type": "noul",
              "instructions": "Is the job title in `title` the same role as one of these target titles: "
                              + "; ".join(TARGETS.values()) + "?",
              "criteria": TITLE_CRITERIA_V3}

# Focus in the user's own words, after the first labels; as written, and with the subfields they avoid.
FOCUS_V2 = {
    "user_words": "backend work on APIs and data services",
    "user_words_excl": "backend work on APIs and data services, rather than a specialized subfield such as infrastructure, "
                       "storage, replication, observability or machine learning",
}


def deal_breaker_questions():
    rows = sql_json("""select json_object_agg('db_' || i.deal_breaker_id, i.text) from deal_breaker_set_items i
        join deal_breaker_set_versions v on v.id = i.set_version_id
        where v.number = (select max(number) from deal_breaker_set_versions)""") or {}
    return {k: {"type": "noul", "instructions": f"Does the job in `description` hit this deal-breaker of the candidate's: {t}"}
            for k, t in rows.items()}


def workplace_text(w):
    """ATS workplace fields as one short phrase, or None."""
    if not w:
        return None
    parts = []
    if w.get("isRemote") is not None:
        parts.append("remote" if w["isRemote"] else "not remote")
    if w.get("workplaceType"):
        parts.append(str(w["workplaceType"]).lower())
    if w.get("offices"):
        parts.append("offices: " + "; ".join(filter(None, w["offices"])))
    for k, v in (w.get("metadata") or {}).items():
        if v:
            parts.append(f"{k}: {v if isinstance(v, str) else json.dumps(v)}")
    return ", ".join(dict.fromkeys(parts)) or None


def focus_questions():
    qs = {}
    for k, words in FOCUSES.items():
        qs[f"raw_{k}"] = {"type": "noul", "instructions": f"Does the job in `description` fit this focus: {words}?"}
    qs["exp_data"] = {"type": "noul",
                      "instructions": "Is the job in `description` data-heavy: is much of the work building or running data "
                                      "systems such as pipelines, warehouses, data platforms or large-scale data processing?"}
    qs["exp_backend"] = {"type": "noul",
                         "instructions": "Is the job in `description` backend-heavy: is much of the work on server-side systems "
                                         "such as APIs, services, databases or distributed systems, rather than frontend, mobile "
                                         "or other client work?"}
    return qs


Q_QUICK = {"type": "noul",
           "instructions": "Is the job in `posting` a potential match for the candidate described in `candidate` "
                           "(career profile and preferences): would they plausibly want to apply?",
           "criteria": {"true_description": "The role's kind of work, level and domain fit the candidate's experience and "
                                            "stated preferences well enough to be worth a closer look.",
                        "false_description": "The role clearly does not fit the candidate's experience, level or preferences."}}


def run(cache_name, items, make):
    key = load_key("google_api_key")
    path = OUT / cache_name
    cache = json.loads(path.read_text()) if path.exists() else {}
    todo = [j for j in items if j["id"] not in cache or "error" in cache[j["id"]]]
    print(f"{cache_name}: {len(todo)} to ask", file=sys.stderr)

    def ask(j):
        inp, qs = make(j)
        time.sleep(0.5)
        return j["id"], decide(key, inp, qs)

    with ThreadPoolExecutor(4) as ex:
        for i, (jid, res) in enumerate(ex.map(ask, todo)):
            cache[jid] = res
            if i % 25 == 0:
                path.write_text(json.dumps(cache, indent=1))
    path.write_text(json.dumps(cache, indent=1))
    errs = {k: v for k, v in cache.items() if "error" in v}
    print(f"  done; {len(errs)} errors {list(errs.values())[:2]}", file=sys.stderr)


def step_score(only=None):
    tl = json.loads((OUT / "titles_locations.json").read_text())
    focus = json.loads((OUT / "focus.json").read_text())
    tl_input = lambda j: json.dumps({"title": j["title"], "location": j["location"]})
    links = json.loads((OUT / "links.json").read_text()) if (OUT / "links.json").exists() else {}
    dbq = deal_breaker_questions() if only and "focus_v2" in only else {}
    steps = {
        # The production shape: one request with the two Screening questions.
        "prod": ("score_prod.json", tl, lambda j: (tl_input(j), {"title": Q_TITLE_ONE, "location": Q_LOCATION})),
        # The alternative title wordings, scored apart so their token cost can be read on its own.
        "each": ("score_each.json", tl, lambda j: (tl_input(j), Q_TITLE_EACH)),
        "choice": ("score_choice.json", tl, lambda j: (tl_input(j), {"choice": Q_TITLE_CHOICE})),
        # Second title wording, with the production input and with the title alone.
        "v2": ("score_title_v2.json", tl, lambda j: (tl_input(j), {"title": Q_TITLE_V2})),
        "v2_alone": ("score_title_v2_alone.json", tl, lambda j: (json.dumps({"title": j["title"]}), {"title": Q_TITLE_V2})),
        # Location with the ATS workplace fields added, where the ATS gives any.
        "loc_wp": ("score_location_wp.json", tl, lambda j: (json.dumps({"location": j["location"], **(
            {"workplace": wt} if (wt := workplace_text((links.get(j["id"]) or {}).get("workplace"))) else {})}), {"location": Q_LOCATION})),
        "v3": ("score_title_v3.json", tl, lambda j: (tl_input(j), {"title": Q_TITLE_V3})),
        "focus_v2": ("score_focus_v2.json", focus, lambda j: (json.dumps({"title": j["title"], "description": j["text"]}), {
            **{k: {"type": "noul", "instructions": f"Does the job in `description` fit this focus: {w}?"} for k, w in FOCUS_V2.items()},
            **dbq})),
        "focus": ("score_focus.json", focus,
                  lambda j: (json.dumps({"title": j["title"], "description": j["text"]}), focus_questions())),
    }
    for name, (cache, items, make) in steps.items():
        if (not only and name not in ("v2", "v2_alone", "loc_wp", "v3", "focus_v2")) or (only and name in only):
            run(cache, items, make)
    if not only or "quick" in only:
        docs = sql_json("""select json_object_agg(kind, text) from (select distinct on (kind) kind, text
            from document_versions where kind in ('career-profile', 'preferences') order by kind, number desc) d""")
        candidate = {"career_profile": docs.get("career-profile", ""), "preferences": docs.get("preferences", "")}
        run("score_quick.json", focus, lambda j: (json.dumps({"candidate": candidate, "posting": {
            "title": j["title"], "location": j["location"], "description": j["text"]}}), {"quick": Q_QUICK}))


# ---------------------------------------------------------------- pre-filled title/location labels (for the user to correct)

def prelabel_title(t):
    """-> (label, borderline). My reading of the three Target Titles; the user corrects it."""
    s = t.lower()
    if re.search(r"data (platform |infrastructure )?engineer\b", s) and not re.search(r"manager|analytics|scien", s):
        return "yes", bool(re.search(r"senior staff|principal|lead|platform|infrastructure|tech lead|intern|junior|associate", s))
    senior = re.search(r"\b(senior|sr\.?)\b", s) and not re.search(r"senior staff", s)
    staff = re.search(r"\bstaff\b", s) and not re.search(r"senior staff|member of technical staff", s)
    swe = re.search(r"software engineer|software developer", s) and not re.search(r"manager|forward deployed", s)
    spec = re.search(r"(backend|back-end|frontend|front-end|full.?stack|platform|infrastructure|mobile|ios|android) engineer", s)
    if (senior or staff) and swe:
        return "yes", bool(re.search(r"/|lead|tech lead", s))
    if re.search(r"^(lead|principal) software engineer", s):
        return "no", True
    if re.search(r"manager|director|head of|sales|solutions|forward deployed|site reliability|security|scientist|analyst|"
                 r"designer|product|data entry|recruit|account|support|machine learning|\bml\b|analytics", s):
        return "no", bool(re.search(r"machine learning|\bml\b|analytics engineer|site reliability", s))
    if (senior or staff) and (spec or re.search(r"^staff engineer\b", s)):
        return "yes", True
    if re.search(r"senior staff|principal|member of technical staff", s):
        return "no", True
    if re.search(r"^software engineer\b", s):
        return "no", True
    return "no", False


def prelabel_location(l):
    s = l.lower()
    if not s.strip():
        return "yes", True
    nyc = re.search(NYC, s)
    us_remote = re.search("remote", s) and (re.search(r"\b(us|usa|united states)\b|u\.s\.", s) or re.search(r"north america|americas", s)
                                            or (re.search(NYC, s) and "remote in" in s))
    if nyc or us_remote:
        return "yes", bool(re.search(r"north america|americas|canada|new york state|albany|buffalo|rochester|syracuse", s)
                           or (re.search(r"remote.*(pst|time zone|est|eastern|pacific|east coast)", s)))
    if re.fullmatch(r"\s*remote\s*", s) or re.fullmatch(r"\s*(united states|usa|us|hybrid)\s*", s):
        return "yes" if "remote" in s else "no", True
    if re.search(r"jersey city|hoboken|newark|white plains|long island|stamford", s):
        return "yes", True
    return "no", False


# ---------------------------------------------------------------- step 3: labelling sheet

def step_sheet():
    tl = json.loads((OUT / "titles_locations.json").read_text())
    focus = json.loads((OUT / "focus.json").read_text())
    links = json.loads((OUT / "links.json").read_text()) if (OUT / "links.json").exists() else {}
    rows = []
    for j in tl:
        tlab, tb = prelabel_title(j["title"])
        llab, lb = prelabel_location(j["location"])
        rows.append({"id": j["id"], "company": j["company"], "title": j["title"], "location": j["location"],
                     "title_pre": tlab, "title_border": tb, "loc_pre": llab, "loc_border": lb,
                     "url": (links.get(j["id"]) or {}).get("url"), "live": (links.get(j["id"]) or {}).get("live")})
    cards = []
    rng = random.Random(7)
    order = focus[:]
    rng.shuffle(order)
    for j in order:
        pre = {"interested": "interesting", "ignored": "not"}.get(j.get("triage"))
        cards.append({"id": j["id"], "company": j["company"], "title": j["title"], "location": j["location"],
                      "text": j["text"], "pre": pre,
                      "url": (links.get(j["id"]) or {}).get("url"), "live": (links.get(j["id"]) or {}).get("live")})
    page = SHEET.replace("__ROWS__", json.dumps(rows, ensure_ascii=False).replace("</", "<\\/")) \
                .replace("__CARDS__", json.dumps(cards, ensure_ascii=False).replace("</", "<\\/"))
    (OUT / "labelling.html").write_text(page)
    print(f"sheet: {len(cards)} Focus cards, {len(rows)} title/location rows "
          f"({sum(r['title_border'] or r['loc_border'] for r in rows)} borderline) -> {OUT / 'labelling.html'}", file=sys.stderr)


SHEET = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>PROTOTYPE: Screening labels (#98)</title>
<style>
 body{font:15px/1.45 system-ui,sans-serif;margin:0;background:#f6f6f4;color:#222}
 header{position:sticky;top:0;background:#fff;border-bottom:1px solid #ddd;padding:10px 20px;z-index:2}
 header h1{font-size:16px;margin:0 0 4px} header p{margin:2px 0;font-size:13px;color:#555}
 .tabs{display:flex;gap:8px;margin-top:8px;flex-wrap:wrap;align-items:center}
 .tab{display:flex;flex-direction:column;gap:3px;min-width:260px;padding:6px 10px;border:1px solid #ccc;border-radius:6px;background:#fff;cursor:pointer;text-align:left}
 .tab.on{border-color:#333;box-shadow:inset 0 0 0 1px #333}
 .tab small{color:#555} .prog{height:8px;background:#e4e4e0;border-radius:4px;overflow:hidden}
 .prog i{display:block;height:100%;background:#3a7d44;width:0;transition:width .2s}
 main{max-width:1040px;margin:0 auto;padding:16px 20px 120px}
 .card{background:#fff;border:1px solid #ddd;border-radius:8px;padding:16px 18px}
 .card h2{margin:0 0 2px;font-size:20px} .meta{color:#666;font-size:13px;margin-bottom:10px}
 .desc{white-space:pre-wrap;font-size:14px;background:#fafafa;border-left:3px solid #ccc;padding:8px 12px}
 .more{max-height:none} .clip{max-height:420px;overflow:hidden}
 .bar{position:fixed;bottom:0;left:0;right:0;background:#fff;border-top:1px solid #ddd;padding:10px 20px;display:flex;gap:10px;align-items:center;justify-content:center;flex-wrap:wrap}
 button{font:inherit;padding:8px 14px;border-radius:6px;border:1px solid #bbb;background:#fff;cursor:pointer}
 button.sel{outline:3px solid #333} .yes{background:#e1f3e3} .no{background:#fde2e1} .uns{background:#eee}
 table{width:100%;border-collapse:collapse;background:#fff;font-size:13px} td,th{border-bottom:1px solid #e6e6e6;padding:5px 8px;vertical-align:top;text-align:left}
 tr.b{background:#fff8dc} td.num{color:#777;text-align:right;font-variant-numeric:tabular-nums} td.btns{white-space:nowrap} td.btns button{padding:2px 7px;font-size:12px}
 .note{background:#fff8dc;border:1px solid #e8d98a;border-radius:6px;padding:8px 12px;margin-bottom:10px;font-size:14px}
 .tri{display:inline-block;background:#e3e8fb;border-radius:4px;padding:1px 6px;font-size:12px;margin-left:6px}
</style></head><body>
<header><h1>PROTOTYPE, throwaway: Screening threshold check labels</h1>
<p><b>Target Titles</b>: Staff Software Engineer · Senior Software Engineer · Data Engineer. <b>Focuses</b> (on the two SWE titles): data-heavy, backend-heavy.
<b>Acceptable Locations</b>: New York City (on-site or hybrid) · Remote within the US. Labels save in this browser as you go.</p>
<div class="tabs">
 <button class="tab" id="t1" onclick="show(1)"><b>Part 1: is this posting interesting? (<span id="n1"></span>)</b><div class="prog"><i id="p1"></i></div><small id="s1"></small></button>
 <button class="tab" id="t2" onclick="show(2)"><b>Part 2: check my title and location labels (<span id="n2"></span>)</b><div class="prog"><i id="p2"></i></div><small id="s2"></small></button>
 <button onclick="dl()">Download labels.json</button>
</div></header>
<main id="main"></main>
<div class="bar" id="bar1">
 <button onclick="go(-1)">← Prev</button>
 <button class="yes" id="b-interesting" onclick="lab('interesting')">Interesting (i)</button>
 <button class="no" id="b-not" onclick="lab('not')">Not interesting (n)</button>
 <button class="uns" id="b-unsure" onclick="lab('unsure')">Unsure (u)</button>
 <button onclick="go(1)">Next →</button>
 <button onclick="nextUnlabelled()">Next unlabelled</button>
 <small>keys: i / n / u, ← →, m shows the whole description</small>
</div>
<script>
const ROWS = __ROWS__, CARDS = __CARDS__;
const KEY = "screening-labels-98";
let st = JSON.parse(localStorage.getItem(KEY) || "null") || {focus:{}, title:{}, loc:{}, checked:false};
for (const c of CARDS) if (c.pre && !(c.id in st.focus)) st.focus[c.id] = c.pre;
let part = 1, i = 0, full = false;
const esc = s => (s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const save = () => { localStorage.setItem(KEY, JSON.stringify(st)); progress(); };
const link = x => x.url ? ` <a href="${esc(x.url)}" target="_blank" rel="noopener">${x.live ? "open posting" : "posting closed: open board"}</a>` : "";
const tl = r => st.title[r.id] ?? r.title_pre, ll = r => st.loc[r.id] ?? r.loc_pre;
function progress(){
  const done = CARDS.filter(c => st.focus[c.id]).length;
  document.getElementById("n1").textContent = CARDS.length; document.getElementById("n2").textContent = ROWS.length;
  document.getElementById("p1").style.width = (100*done/CARDS.length)+"%";
  document.getElementById("s1").textContent = `${done} of ${CARDS.length} labelled` + (part===1?` · showing ${i+1}`:"");
  const changed = Object.keys(st.title).length + Object.keys(st.loc).length;
  document.getElementById("p2").style.width = st.checked ? "100%" : "0";
  document.getElementById("s2").textContent = (st.checked ? "checked" : "not checked yet") + ` · ${changed} labels changed`;
  document.getElementById("t1").classList.toggle("on", part===1); document.getElementById("t2").classList.toggle("on", part===2);
}
function show(p){ part=p; document.getElementById("bar1").style.display = p===1?"flex":"none"; p===1?renderCard():renderRows(); }
function renderCard(){
  const c = CARDS[i];
  document.getElementById("main").innerHTML = `<div class="card">
   <h2>${esc(c.title)}${c.pre?`<span class="tri">pre-filled from your Triage</span>`:""}</h2>
   <div class="meta">${esc(c.company)} · ${esc(c.location)} ·${link(c)}</div>
   <div class="note">Judge the <b>work</b>, not the company, pay or location: would this be worth a closer look, from the title and the responsibilities?</div>
   <div class="desc ${full?"":"clip"}">${esc(c.text)}</div>
   ${full?"":`<p><button onclick="full=true;renderCard()">Show the whole description (m)</button></p>`}</div>`;
  for (const k of ["interesting","not","unsure"]) document.getElementById("b-"+k).classList.toggle("sel", st.focus[c.id]===k);
  progress(); window.scrollTo(0,0);
}
const btn = (kind, id, v, cur) => `<button class="${v==="yes"?"yes":v==="no"?"no":"uns"} ${cur===v?"sel":""}" onclick="mark('${kind}','${id}','${v}')">${v}</button>`;
function renderRows(){
  const rows = ROWS.map((r, n) => `<tr class="${r.title_border||r.loc_border?"b":""}">
    <td class="num">${n+1}</td><td>${esc(r.title)}<br><small>${esc(r.company)} ·${link(r)}</small></td>
    <td class="btns">${["yes","no","unsure"].map(v=>btn("title",r.id,v,tl(r))).join(" ")}${r.title_border?" ⚑":""}</td>
    <td>${esc(r.location)}</td>
    <td class="btns">${["yes","no","unsure"].map(v=>btn("loc",r.id,v,ll(r))).join(" ")}${r.loc_border?" ⚑":""}</td></tr>`).join("");
  document.getElementById("main").innerHTML = `<div class="note">I pre-filled each row. <b>Title</b>: is it one of your three Target Titles
   (same work, same level)? <b>Location</b>: is it acceptable to you? Rows I was unsure about are yellow and flagged ⚑; please look at those
   closely and skim the rest. Click to change a label.</div>
   <table><tr><th>#</th><th>Title</th><th>Title match?</th><th>Location</th><th>Acceptable?</th></tr>${rows}</table>
   <p><label><input type="checkbox" ${st.checked?"checked":""} onchange="st.checked=this.checked;save()"> I've checked the whole list</label></p>`;
  progress();
}
function mark(kind, id, v){ const r = ROWS.find(x=>x.id===id); const pre = kind==="title"?r.title_pre:r.loc_pre;
  if (v===pre) delete st[kind][id]; else st[kind][id]=v; save(); renderRows(); }
function lab(k){ st.focus[CARDS[i].id]=k; save(); if(i<CARDS.length-1){i++; full=false;} renderCard(); }
function go(n){ i=Math.max(0,Math.min(CARDS.length-1,i+n)); full=false; renderCard(); }
function nextUnlabelled(){ const k=CARDS.findIndex((c,j)=>j>i&&!st.focus[c.id]); const m=k>=0?k:CARDS.findIndex(c=>!st.focus[c.id]); if(m>=0){i=m;full=false;renderCard();} else show(2); }
function dl(){
  const left = CARDS.filter(c=>!st.focus[c.id]).length;
  if ((left || !st.checked) && !confirm(`${left} Part 1 postings unlabelled; Part 2 ${st.checked?"checked":"not marked as checked"}. Download anyway?`)) return;
  const out = {focus: st.focus, title: {}, location: {}, checked: st.checked};
  for (const r of ROWS){ out.title[r.id]=tl(r); out.location[r.id]=ll(r); }
  const a=document.createElement("a"); a.href=URL.createObjectURL(new Blob([JSON.stringify(out,null,1)],{type:"application/json"})); a.download="labels.json"; a.click(); }
document.addEventListener("keydown", e => { if(part!==1||e.target.tagName==="INPUT") return;
  ({i:()=>lab("interesting"),n:()=>lab("not"),u:()=>lab("unsure"),ArrowLeft:()=>go(-1),ArrowRight:()=>go(1),m:()=>{full=true;renderCard();}})[e.key]?.(); });
const first = CARDS.findIndex(c=>!st.focus[c.id]); i = first>=0?first:0;
show(1);
</script></body></html>
"""


# ---------------------------------------------------------------- step 4: report

def title_scores(prod, each, choice):
    """Per posting: {wording: P(title matches a target)}."""
    out = {}
    for jid, r in prod.items():
        if "error" in r:
            continue
        s = {"one_noul": r["answers"]["title"]["noul"]}
        e = each.get(jid, {})
        if "answers" in e:
            s["per_title_max"] = max(e["answers"][f"title_{k}"]["noul"] for k in TARGETS)
        c = choice.get(jid, {})
        if "answers" in c:
            probs = c["answers"]["choice"]["probabilities"]
            s["choice_1_minus_other"] = 1 - probs.get("other", 0)
            s["choice_pick"] = c["answers"]["choice"]["choice"]
        out[jid] = s
    return out


def sweep(pairs):
    """pairs: [(score, truth bool)] -> rows of (threshold, tp, fp, fn, tn)."""
    rows = []
    for th in [0.05, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 0.95]:
        tp = sum(1 for s, y in pairs if y and s >= th)
        fp = sum(1 for s, y in pairs if not y and s >= th)
        fn = sum(1 for s, y in pairs if y and s < th)
        tn = sum(1 for s, y in pairs if not y and s < th)
        rows.append((th, tp, fp, fn, tn))
    return rows


def auc(pairs):
    pos = [s for s, y in pairs if y]
    neg = [s for s, y in pairs if not y]
    if not pos or not neg:
        return float("nan")
    return sum((p > n) + 0.5 * (p == n) for p in pos for n in neg) / (len(pos) * len(neg))


def spread(xs):
    xs = sorted(xs)
    if not xs:
        return "-"
    q = lambda f: xs[min(len(xs) - 1, int(f * len(xs)))]
    return f"n={len(xs)} min {xs[0]:.2f} · p10 {q(.1):.2f} · median {q(.5):.2f} · p90 {q(.9):.2f} · max {xs[-1]:.2f}"


def section(lines, name, pairs, wrong_ids=None):
    lines.append(f"\n### {name}\n")
    lines.append(f"- yes: {spread([s for s, y in pairs if y])}")
    lines.append(f"- no:  {spread([s for s, y in pairs if not y])}")
    lines.append(f"- AUC {auc(pairs):.3f}\n")
    lines.append("| threshold | passed yes | passed no (false positives) | missed yes | blocked no |")
    lines.append("|---|---|---|---|---|")
    for th, tp, fp, fn, tn in sweep(pairs):
        lines.append(f"| {th} | {tp} | {fp} | {fn} | {tn} |")


def step_report(labels_path):
    labels = json.loads(Path(labels_path).read_text())
    tl = {j["id"]: j for j in json.loads((OUT / "titles_locations.json").read_text())}
    focus = {j["id"]: j for j in json.loads((OUT / "focus.json").read_text())}
    load = lambda n: json.loads((OUT / n).read_text()) if (OUT / n).exists() else {}
    prod, each, choice = load("score_prod.json"), load("score_each.json"), load("score_choice.json")
    fsc, quick = load("score_focus.json"), load("score_quick.json")
    ts = title_scores(prod, each, choice)
    L = ["# Screening threshold check: results\n"]

    # Titles
    L.append("## Title question\n")
    tlab = {k: v == "yes" for k, v in labels["title"].items() if v in ("yes", "no")}
    for w in ("one_noul", "per_title_max", "choice_1_minus_other"):
        section(L, w, [(ts[k][w], y) for k, y in tlab.items() if k in ts and w in ts[k]])
    L.append("\n### Title cases sorted by the production wording (one_noul)\n")
    L.append("| label | one_noul | per_title_max | choice 1−other | choice pick | title |")
    L.append("|---|---|---|---|---|---|")
    for k in sorted(tlab, key=lambda k: -ts.get(k, {}).get("one_noul", 0)):
        s = ts.get(k, {})
        L.append(f"| {'yes' if tlab[k] else 'no'} | {s.get('one_noul', 0):.2f} | {s.get('per_title_max', 0):.2f} | "
                 f"{s.get('choice_1_minus_other', 0):.2f} | {s.get('choice_pick', '')} | {tl[k]['title']} |")

    # Locations
    L.append("\n## Location question\n")
    llab = {k: v == "yes" for k, v in labels["location"].items() if v in ("yes", "no")}
    lpairs = [(prod[k]["answers"]["location"]["noul"], y) for k, y in llab.items() if "answers" in prod.get(k, {})]
    section(L, "location", lpairs)
    L.append("\n### Location cases sorted by score\n")
    L.append("| label | score | location |")
    L.append("|---|---|---|")
    for k in sorted(llab, key=lambda k: -prod.get(k, {}).get("answers", {}).get("location", {}).get("noul", 0)):
        L.append(f"| {'yes' if llab[k] else 'no'} | {prod[k]['answers']['location']['noul']:.2f} | {tl[k]['location']} |")

    # Focuses
    L.append("\n## Focuses and quick match\n")
    flab = {k: v == "interesting" for k, v in labels["focus"].items() if v in ("interesting", "not")}
    fs = {}
    for k, r in fsc.items():
        if "answers" in r:
            a = r["answers"]
            fs[k] = {"raw": max(a["raw_data"]["noul"], a["raw_backend"]["noul"]),
                     "expanded": max(a["exp_data"]["noul"], a["exp_backend"]["noul"]),
                     **{q: a[q]["noul"] for q in a}}
        if "answers" in quick.get(k, {}):
            fs.setdefault(k, {})["quick"] = quick[k]["answers"]["quick"]["noul"]
    for w in ("raw", "expanded", "quick"):
        section(L, w, [(fs[k][w], y) for k, y in flab.items() if k in fs and w in fs[k]])
    L.append("\n### Focus cases sorted by label, then expanded score\n")
    L.append("| label | raw data | raw backend | exp data | exp backend | quick | title (company) |")
    L.append("|---|---|---|---|---|---|---|")
    for k in sorted(flab, key=lambda k: (not flab[k], -fs.get(k, {}).get("expanded", 0))):
        s = fs.get(k, {})
        g = lambda q: f"{s[q]:.2f}" if q in s else "-"
        L.append(f"| {'interesting' if flab[k] else 'not'} | {g('raw_data')} | {g('raw_backend')} | {g('exp_data')} | "
                 f"{g('exp_backend')} | {g('quick')} | {focus[k]['title']} ({focus[k]['company']}) |")

    # Tokens
    L.append("\n## Input tokens per request\n")
    for name, c in (("production (title + location)", prod), ("per-title noul x3", each), ("choice", choice),
                    ("Focus (4 questions, full description)", fsc), ("quick match", quick)):
        t = sorted(r["tokens"] for r in c.values() if "tokens" in r)
        if t:
            L.append(f"- {name}: median {t[len(t)//2]}, max {t[-1]}, n={len(t)} → ${t[len(t)//2] * 0.10 / 1e6:.6f} a request at $0.10/M")
    (OUT / "report.md").write_text("\n".join(L) + "\n")
    print(f"wrote {OUT / 'report.md'}", file=sys.stderr)


# ---------------------------------------------------------------- step 5: full run on every cached board posting

BUDGET_USD = 5.0
PRICE = 0.10 / 1e6
TH = {"title": 0.3, "location": 0.4, "focus": 0.1}


def spent():
    total = 0
    for n in ("full_tl.json", "full_focus.json"):
        if (OUT / n).exists():
            total += sum(r.get("tokens", 0) for r in json.loads((OUT / n).read_text()).values())
    return total * PRICE


def run_budgeted(cache_name, items, make, threads=24):
    key = load_key("google_api_key")
    path = OUT / cache_name
    cache = json.loads(path.read_text()) if path.exists() else {}
    todo = [j for j in items if j["id"] not in cache or "error" in cache[j["id"]]]
    base = spent()
    print(f"{cache_name}: {len(todo)} to ask; spent so far ${base:.2f}", file=sys.stderr)
    used = 0
    stop = False

    def ask(j):
        if stop:
            return j["id"], None
        inp, qs = make(j)
        return j["id"], decide(key, inp, qs)

    with ThreadPoolExecutor(threads) as ex:
        for i, (jid, res) in enumerate(ex.map(ask, todo)):
            if res is None:
                continue
            cache[jid] = res
            used += res.get("tokens", 0)
            if base + used * PRICE >= BUDGET_USD and not stop:
                stop = True
                print(f"  BUDGET: ${base + used * PRICE:.2f} reached; stopping", file=sys.stderr)
            if i % 1000 == 0:
                path.write_text(json.dumps(cache))
                print(f"  {i}/{len(todo)} · ${base + used * PRICE:.2f}", file=sys.stderr)
    path.write_text(json.dumps(cache))
    errs = sum(1 for v in cache.values() if "error" in v)
    print(f"  done; {errs} errors; spent ${spent():.2f}", file=sys.stderr)
    return not stop


def is_data_eng(title):
    return bool(re.search(r"\bdata (platform |infrastructure )?engineer", title, re.I))


def step_full():
    jobs = board_jobs()
    print(f"{len(jobs)} postings on employer boards", file=sys.stderr)
    qs = {"title_v3": Q_TITLE_V3, "title_v2": Q_TITLE_V2, "location": Q_LOCATION}
    ok = run_budgeted("full_tl.json", jobs,
                      lambda j: (json.dumps({"title": j["title"], "location": j["location"]}), qs))
    if not ok:
        return
    tl = json.loads((OUT / "full_tl.json").read_text())
    a = lambda j, q: tl[j["id"]]["answers"][q]["noul"]
    passed = [j for j in jobs if "answers" in tl.get(j["id"], {}) and a(j, "location") >= TH["location"]
              and max(a(j, "title_v3"), a(j, "title_v2")) >= TH["title"]]
    need = [j for j in passed if not is_data_eng(j["title"])]
    fq = {"focus": {"type": "noul", "instructions": f"Does the job in `description` fit this focus: {FOCUS_V2['user_words_excl']}?"}}
    run_budgeted("full_focus.json", need, lambda j: (json.dumps({"title": j["title"], "description": j["text"]}), fq))


def step_full_report():
    jobs = {j["id"]: j for j in board_jobs()}
    tl = json.loads((OUT / "full_tl.json").read_text())
    fc = json.loads((OUT / "full_focus.json").read_text()) if (OUT / "full_focus.json").exists() else {}
    a = lambda k, q: tl[k]["answers"][q]["noul"]
    ok = [k for k in tl if "answers" in tl[k]]
    print(f"postings scored: {len(ok)} of {len(jobs)}; boards: {len({k.split('#')[0] for k in ok})}")
    loc = [k for k in ok if a(k, "location") >= TH["location"]]
    print(f"location >= {TH['location']}: {len(loc)}")
    for w in ("title_v3", "title_v2"):
        t = [k for k in ok if a(k, w) >= TH["title"]]
        both = [k for k in loc if a(k, w) >= TH["title"]]
        de = [k for k in both if is_data_eng(jobs[k]["title"])]
        swe = [k for k in both if not is_data_eng(jobs[k]["title"])]
        f = [k for k in swe if "answers" in fc.get(k, {})]
        for th in (0.1, 0.3):
            fp = [k for k in f if fc[k]["answers"]["focus"]["noul"] >= th]
            print(f"{w}: title {len(t)}; title+location {len(both)} (Data Engineer {len(de)}, others {len(swe)}, "
                  f"Focus scored {len(f)}); Focus>={th}: {len(fp)} -> to evaluate {len(de) + len(fp)} "
                  f"at {len({k.split('#')[0] for k in de + fp})} companies")
    from collections import Counter
    both = [k for k in loc if a(k, "title_v3") >= TH["title"] and not is_data_eng(jobs[k]["title"])]
    print("top titles passing title_v3 + location:", Counter(jobs[k]["title"] for k in both).most_common(25))
    print(f"spent ${spent():.2f}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("step", choices=["sample", "links", "score", "sheet", "report", "full", "full_report"])
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--labels")
    a = ap.parse_args()
    {"sample": step_sample, "links": step_links, "score": lambda: step_score(a.only), "sheet": step_sheet,
     "report": lambda: step_report(a.labels), "full": step_full, "full_report": step_full_report}[a.step]()
