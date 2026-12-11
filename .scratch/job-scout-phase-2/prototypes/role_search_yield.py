"""PROTOTYPE, throwaway: role-search yield check for ticket #90 (Phase 2 map #87).

Not production code. Answers: how many live, relevant postings do real role
searches find on Brave and Serper, and on which ATS hosts?

Run:  python3 .scratch/job-scout-phase-2/prototypes/role_search_yield.py --out <dir>

Keys are read from .scratch/.env (brave_api_key, serper_api_key) and never printed.
Search responses are cached in <dir>/search_cache.json, so a rerun spends no credits.
Raw results stay in <dir> (Brave's terms allow transient storage only): commit only
the aggregate report.
"""

import argparse
import json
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
ENV = REPO / ".scratch/.env"

ROLES = {
    "staff": '"staff software engineer"',
    "senior": '"senior software engineer"',
    "data": '"data engineer"',
}
LOCS = {"remote": "remote", "nyc": '"New York"'}
SUPPORTED_HOSTS = ["boards.greenhouse.io", "job-boards.greenhouse.io", "jobs.lever.co", "jobs.ashbyhq.com"]
UNSUPPORTED_HOSTS = [
    "apply.workable.com", "jobs.smartrecruiters.com", "myworkdayjobs.com", "jobs.jobvite.com",
    "bamboohr.com", "recruitee.com", "ats.rippling.com", "icims.com",
]
BRAVE_PAGES, BRAVE_COUNT = 3, 20  # up to 60 results
SERPER_PAGES = 6  # 10 per page, up to 60 results


# ---------------------------------------------------------------- plumbing

def load_keys():
    keys = {}
    for line in ENV.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            keys[k.strip().lower()] = v.strip().strip("\"'")
    return keys["brave_api_key"], keys["serper_api_key"]


def http(url, *, headers=None, body=None, accept="application/json", timeout=20):
    data = json.dumps(body).encode() if body is not None else None
    h = {"User-Agent": "Mozilla/5.0 (job-scout prototype)", "Accept": accept, **(headers or {})}
    if data is not None:
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.geturl(), r.read()
    except urllib.error.HTTPError as e:
        try:
            return e.code, url, e.read()
        except Exception:
            return e.code, url, b""
    except Exception as e:  # timeouts, DNS, TLS
        return None, url, str(e).encode()


class SearchCache:
    def __init__(self, path):
        self.path = path
        self.data = json.loads(path.read_text()) if path.exists() else {}
        self.spent = Counter()

    def get(self, key, fetch):
        if key not in self.data:
            result = fetch()
            if "error" in result:
                return result  # don't cache failures
            self.data[key] = result
            self.path.write_text(json.dumps(self.data))
        return self.data[key]


def brave(cache, key, q, freshness=None, pages=BRAVE_PAGES):
    out = []
    for page in range(pages):
        params = {"q": q, "count": BRAVE_COUNT, "offset": page}
        if freshness:
            params["freshness"] = freshness
        url = "https://api.search.brave.com/res/v1/web/search?" + urllib.parse.urlencode(params)

        def fetch():
            for attempt in range(4):
                time.sleep(1.1)  # stay well under any per-second limit
                status, _, raw = http(url, headers={"X-Subscription-Token": key})
                cache.spent["brave"] += 1
                if status == 200:
                    return json.loads(raw)
                if status == 429:
                    time.sleep(2 * (attempt + 1))
                    continue
                print(f"  brave {status}: {raw[:200]!r}", file=sys.stderr)
                return {"error": status}
            return {"error": 429}

        data = cache.get(f"brave|{freshness}|{page}|{q}", fetch)
        results = (data.get("web") or {}).get("results") or []
        for r in results:
            out.append({"url": r.get("url"), "title": r.get("title", ""), "age": r.get("page_age") or r.get("age")})
        if len(results) < BRAVE_COUNT or not (data.get("query") or {}).get("more_results_available", True):
            break
    return out


def serper(cache, key, q):
    out = []
    for page in range(1, SERPER_PAGES + 1):
        def fetch():
            for attempt in range(3):  # Google via Serper sometimes returns an empty page 1; a retry fixes it
                status, _, raw = http("https://google.serper.dev/search", headers={"X-API-KEY": key},
                                      body={"q": q, "num": 10, "page": page})
                cache.spent["serper"] += 1
                if status != 200:
                    print(f"  serper {status}: {raw[:200]!r}", file=sys.stderr)
                    return {"error": status}
                data = json.loads(raw)
                if data.get("organic") or page > 1:
                    return data
                cache.spent["serper_empty_retry"] += 1
                time.sleep(2)
            return data

        data = cache.get(f"serper|{page}|{q}", fetch)
        results = data.get("organic") or []
        for r in results:
            out.append({"url": r.get("link"), "title": r.get("title", ""), "age": r.get("date")})
        if len(results) < 10:
            break
    return out


# ---------------------------------------------------------------- URL parsing

UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)


def parse(url):
    """-> dict(ats, company, posting_id, host) or None."""
    u = urllib.parse.urlparse(url or "")
    host = u.netloc.lower().split(":")[0]
    parts = [p for p in u.path.split("/") if p]
    q = urllib.parse.parse_qs(u.query)
    first = parts[0] if parts else None

    def res(ats, company, pid):
        return {"ats": ats, "company": (company or "").lower() or None, "posting_id": pid, "host": host}

    if host.endswith("greenhouse.io"):
        if first in ("embed",):
            return res("greenhouse", q.get("for", [None])[0], q.get("token", [None])[0])
        pid = parts[2] if len(parts) >= 3 and parts[1] == "jobs" and parts[2].isdigit() else None
        return res("greenhouse", first, pid)
    if host.endswith("lever.co"):
        pid = parts[1] if len(parts) >= 2 and UUID.match(parts[1]) else None
        return res("lever", first, pid)
    if host == "jobs.ashbyhq.com":
        pid = parts[1] if len(parts) >= 2 and UUID.match(parts[1]) else None
        return res("ashby", first, pid)
    if host == "apply.workable.com":
        pid = parts[2] if len(parts) >= 3 and parts[1] == "j" else None
        return res("workable", first, pid)
    if host.endswith("smartrecruiters.com"):
        m = re.match(r"^(\d{6,})", parts[1]) if len(parts) >= 2 else None
        return res("smartrecruiters", first, m.group(1) if m else None)
    if host.endswith("myworkdayjobs.com"):
        pid = parts[-1] if "job" in parts and parts[-1] != "job" else None
        return res("workday", host.split(".")[0], pid)
    if host.endswith("jobvite.com"):
        pid = parts[2] if len(parts) >= 3 and parts[1] == "job" else None
        return res("jobvite", first, pid)
    if host.endswith("bamboohr.com"):
        pid = parts[1] if len(parts) >= 2 and parts[0] == "careers" and parts[1].isdigit() else None
        return res("bamboohr", host.split(".")[0], pid)
    if host.endswith("recruitee.com"):
        pid = parts[1] if len(parts) >= 2 and parts[0] == "o" else None
        return res("recruitee", host.split(".")[0], pid)
    if host == "ats.rippling.com":
        pid = parts[2] if len(parts) >= 3 and parts[1] == "jobs" else None
        return res("rippling", first, pid)
    if host.endswith("icims.com"):
        pid = parts[1] if len(parts) >= 2 and parts[0] == "jobs" and parts[1].isdigit() else None
        return res("icims", host.split(".")[0].removeprefix("careers-"), pid)
    return None


SUPPORTED_ATS = {"greenhouse", "lever", "ashby"}


# ---------------------------------------------------------------- boards (supported ATS)

def fetch_board(ats, company, eu=False):
    """-> list of jobs {id, title, location, remote, published} or None if the board is gone."""
    if ats == "greenhouse":
        for base in ("boards-api.greenhouse.io", "boards-api.eu.greenhouse.io") if eu else ("boards-api.greenhouse.io",):
            status, _, raw = http(f"https://{base}/v1/boards/{company}/jobs")
            if status == 200:
                return [{"id": str(j["id"]), "title": j.get("title", ""),
                         "location": (j.get("location") or {}).get("name", ""), "remote": False,
                         "published": j.get("first_published") or j.get("updated_at")}
                        for j in json.loads(raw).get("jobs", [])]
        return None
    if ats == "lever":
        base = "api.eu.lever.co" if eu else "api.lever.co"
        status, _, raw = http(f"https://{base}/v0/postings/{company}?mode=json")
        if status != 200:
            return None
        jobs = []
        for j in json.loads(raw):
            cat = j.get("categories") or {}
            locs = [cat.get("location") or ""] + (cat.get("allLocations") or [])
            jobs.append({"id": j["id"], "title": j.get("text", ""), "location": " | ".join(dict.fromkeys(filter(None, locs))),
                         "remote": j.get("workplaceType") == "remote",
                         "published": time.strftime("%Y-%m-%d", time.gmtime(j["createdAt"] / 1000)) if j.get("createdAt") else None})
        return jobs
    if ats == "ashby":
        status, _, raw = http(f"https://api.ashbyhq.com/posting-api/job-board/{company}")
        if status != 200:
            return None
        jobs = []
        for j in json.loads(raw).get("jobs", []):
            locs = [j.get("location") or ""] + [s.get("location", "") for s in j.get("secondaryLocations") or []]
            jobs.append({"id": j["id"].lower(), "title": j.get("title", ""), "location": " | ".join(filter(None, locs)),
                         "remote": bool(j.get("isRemote")) or (j.get("workplaceType") or "").lower() == "remote",
                         "published": j.get("publishedAt")})
        return jobs
    raise ValueError(ats)


# ---------------------------------------------------------------- liveness (unsupported ATS)

CLOSED = re.compile(r"no longer (available|accepting|open|active)|position has been filled|job (is )?(not found|closed|expired)"
                    r"|this job (has )?(expired|closed)|page not found|job you are looking for|isn.t available|posting has (expired|closed)", re.I)


def check_unsupported(url, p):
    """-> 'live' | 'closed' | 'unknown' (best effort; see report for caveats)."""
    if p["ats"] == "smartrecruiters" and p["posting_id"]:
        status, _, raw = http(f"https://api.smartrecruiters.com/v1/companies/{p['company']}/postings/{p['posting_id']}")
        return "live" if status == 200 else "closed" if status == 404 else "unknown"
    if p["ats"] == "workday":
        u = urllib.parse.urlparse(url)
        parts = [x for x in u.path.split("/") if x]
        if parts and re.match(r"^[a-z]{2}-[A-Z]{2}$", parts[0]):
            parts = parts[1:]
        if len(parts) >= 3 and "job" in parts:
            site = parts[0]
            rest = "/".join(parts[parts.index("job") + 1:])
            status, _, _ = http(f"https://{u.netloc}/wday/cxs/{p['company']}/{site}/job/{rest}")
            return "live" if status == 200 else "closed" if status in (404, 410) else "unknown"
        return "unknown"
    status, final, raw = http(url, accept="text/html")
    if p["ats"] == "rippling" and status == 200:
        m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', raw.decode("utf-8", "ignore"), re.S)
        post = json.loads(m.group(1))["props"]["pageProps"].get("apiData", {}).get("jobPost") if m else None
        return "live" if post and post.get("uuid", "").lower() == p["posting_id"].lower() else "closed"
    if status in (404, 410):
        return "closed"
    if status != 200:
        return "unknown"
    text = raw[:400_000].decode("utf-8", "ignore")
    if CLOSED.search(text):
        return "closed"
    # Redirected from a posting to the board root usually means the posting is gone.
    if p["posting_id"] and p["posting_id"] not in urllib.parse.unquote(final):
        return "closed"
    return "live"


# ---------------------------------------------------------------- relevance

SW = r"software|back[- ]?end|full[- ]?stack|front[- ]?end|platform|infrastructure|systems|distributed|product|swe|ml|machine learning|ai|data"
NYC = re.compile(r"new york|\bnyc\b|\bny\b|brooklyn|manhattan|queens|jersey city|hoboken|newark|stamford|white plains|long island", re.I)
US = re.compile(r"\b(us|u\.s\.|usa|united states|americas|north america)\b", re.I)
NON_US = re.compile(r"\b(uk|united kingdom|london|emea|europe|germany|berlin|poland|spain|portugal|france|paris|netherlands|amsterdam"
                    r"|ireland|dublin|india|bangalore|bengaluru|hyderabad|canada|toronto|vancouver|montreal|latam|brazil|mexico|argentina"
                    r"|colombia|apac|australia|sydney|singapore|japan|tokyo|israel|tel aviv|romania|switzerland|zurich|sweden|denmark"
                    r"|norway|finland|philippines|south africa|nigeria|kenya|turkey|ukraine|czech|hungary|serbia|greece|italy)\b", re.I)


def role_of(title):
    """Set of target roles a title matches (a Staff Data Engineer matches both staff and data)."""
    t = title.lower()
    eng = re.search(r"\b(engineer|developer)\b", t)
    roles = set()
    if eng and re.search(r"\bstaff\b", t) and (re.search(rf"\b({SW})\b", t) or "staff engineer" in t):
        roles.add("staff")
    if eng and re.search(r"\b(senior|sr\.?)\b", t) and re.search(rf"\b({SW})\b", t):
        roles.add("senior")
    if re.search(r"\bdata (platform |infrastructure )?engineer", t):
        roles.add("data")
    return roles


def loc_of(location, remote_flag):
    """'nyc' | 'remote' | 'remote-non-us' | None."""
    loc = location or ""
    if NYC.search(loc):
        return "nyc"
    if remote_flag or re.search(r"remote|anywhere", loc, re.I):
        if NON_US.search(loc) and not US.search(loc):
            return "remote-non-us"
        return "remote"
    return None


def relevant(job, role=None):
    roles = role_of(job["title"])
    return (role in roles if role else bool(roles)) and loc_of(job["location"], job["remote"]) in ("nyc", "remote")


# ---------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True, type=Path)
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    brave_key, serper_key = load_keys()
    cache = SearchCache(args.out / "search_cache.json")

    def chain(hosts):
        return " OR ".join(f"site:{h}" for h in hosts)

    # 1. Searches. run = (role, loc, group, provider, variant)
    runs = {}
    for role, rq in ROLES.items():
        for loc, lq in LOCS.items():
            base = f"{rq} {lq}"
            print(f"searching {role}/{loc} ...", file=sys.stderr)
            runs[(role, loc, "supported", "brave", "all")] = brave(cache, brave_key, f"{base} {chain(SUPPORTED_HOSTS)}")
            runs[(role, loc, "supported", "brave", "pm")] = brave(cache, brave_key, f"{base} {chain(SUPPORTED_HOSTS)}", "pm")
            runs[(role, loc, "supported", "serper", "all")] = serper(cache, serper_key, f"{base} {chain(SUPPORTED_HOSTS)}")
            runs[(role, loc, "unsupported", "brave", "all")] = brave(cache, brave_key, f"{base} {chain(UNSUPPORTED_HOSTS)}")
            runs[(role, loc, "unsupported", "serper", "all")] = serper(cache, serper_key, f"{base} {chain(UNSUPPORTED_HOSTS)}")
            runs[(role, loc, "supported", "brave", "deep")] = brave(cache, brave_key, f"{base} {chain(SUPPORTED_HOSTS)}", pages=10)
            for h in SUPPORTED_HOSTS:
                runs[(role, loc, "single:" + h, "brave", "all")] = brave(cache, brave_key, f"{base} site:{h}")
                runs[(role, loc, "single:" + h, "serper", "all")] = serper(cache, serper_key, f"{base} site:{h}")

    # 2. Parse every URL.
    for results in runs.values():
        for r in results:
            r["p"] = parse(r["url"])

    # 3. Boards for every supported company found.
    companies = {(r["p"]["ats"], r["p"]["company"], ".eu." in r["p"]["host"])
                 for rs in runs.values() for r in rs if r["p"] and r["p"]["ats"] in SUPPORTED_ATS and r["p"]["company"]}
    print(f"fetching {len(companies)} boards ...", file=sys.stderr)
    with ThreadPoolExecutor(8) as ex:
        boards = dict(zip([(a, c) for a, c, _ in companies], ex.map(lambda k: fetch_board(*k), companies)))
    board_ids = {k: ({j["id"]: j for j in v} if v is not None else None) for k, v in boards.items()}

    # 4. Liveness for unsupported postings.
    unsup = {r["url"]: r["p"] for rs in runs.values() for r in rs
             if r["p"] and r["p"]["ats"] not in SUPPORTED_ATS and r["p"]["posting_id"]}
    print(f"checking {len(unsup)} unsupported postings ...", file=sys.stderr)
    with ThreadPoolExecutor(8) as ex:
        unsup_state = dict(zip(unsup, ex.map(lambda u: check_unsupported(u, unsup[u]), unsup)))

    # 5. Classify each result.
    for (role, loc, group, prov, var), rs in runs.items():
        for r in rs:
            p = r["p"]
            r["cls"] = cls = {"posting": False, "live": False, "role": False, "relevant": False, "key": None, "loc": None}
            if not p or not p["company"]:
                continue
            if p["ats"] in SUPPORTED_ATS:
                if not p["posting_id"]:
                    continue
                cls["posting"] = True
                cls["key"] = (p["ats"], p["company"], p["posting_id"].lower())
                job = (board_ids.get((p["ats"], p["company"])) or {}).get(p["posting_id"].lower())
                if job:
                    cls["live"] = True
                    cls["role"] = role in role_of(job["title"])
                    cls["loc"] = loc_of(job["location"], job["remote"])
                    cls["relevant"] = relevant(job, role)
                    cls["published"] = job.get("published")
            elif p["posting_id"]:
                cls["posting"] = True
                cls["key"] = (p["ats"], p["company"], p["posting_id"].lower())
                state = unsup_state.get(r["url"], "unknown")
                cls["live"] = state == "live"
                cls["unknown"] = state == "unknown"
                cls["role"] = role in role_of(r["title"])  # search title: location not checkable here
                cls["relevant"] = cls["live"] and cls["role"]

    # 6. Report.
    report = build_report(runs, boards, cache)
    (args.out / "report.md").write_text(report)
    (args.out / "raw.json").write_text(json.dumps(
        {"|".join(k): [{"url": r["url"], "title": r["title"], "age": r["age"], "cls": {
            kk: (list(vv) if isinstance(vv, tuple) else vv) for kk, vv in r["cls"].items()}} for r in rs]
         for k, rs in runs.items()}, indent=1))
    print(report)


def stats(rs):
    live = {r["cls"]["key"] for r in rs if r["cls"]["live"]}
    return {
        "returned": len(rs),
        "postings": len({r["cls"]["key"] for r in rs if r["cls"]["posting"]}),
        "live": len(live),
        "role": len({r["cls"]["key"] for r in rs if r["cls"]["live"] and r["cls"]["role"]}),
        "relevant": len({r["cls"]["key"] for r in rs if r["cls"]["relevant"]}),
        "companies": len({(r["p"]["ats"], r["p"]["company"]) for r in rs if r["p"] and r["p"]["company"]}),
        "unknown": len({r["cls"]["key"] for r in rs if r["cls"].get("unknown")}),
    }


def build_report(runs, boards, cache):
    L = []
    w = L.append
    w("# Role-search yield check: raw report\n")
    w(f"Search requests spent this run (0 = all from cache): {dict(cache.spent)}\n")

    w("## Per search\n")
    w("Postings = distinct posting URLs; live = still on the ATS; role = live and title matches the role;"
      " relevant = role and (NYC metro or US-eligible remote; unsupported ATS: location not checked).\n")
    w("| role | loc | hosts | provider | variant | returned | postings | live | role | relevant | companies | liveness unknown |")
    w("|---|---|---|---|---|---|---|---|---|---|---|---|")
    for (role, loc, group, prov, var), rs in runs.items():
        if group.startswith("single:"):
            continue
        s = stats(rs)
        w(f"| {role} | {loc} | {group} | {prov} | {var} | {s['returned']} | {s['postings']} | {s['live']} | {s['role']}"
          f" | {s['relevant']} | {s['companies']} | {s['unknown']} |")

    w("\n## Totals by provider (main runs, no freshness)\n")
    w("| provider | hosts | returned | postings | live | role | relevant | companies |")
    w("|---|---|---|---|---|---|---|---|")
    for prov in ("brave", "serper"):
        for group in ("supported", "unsupported"):
            rs = [r for k, v in runs.items() if k[2] == group and k[3] == prov and k[4] == "all" for r in v]
            s = stats(rs)
            w(f"| {prov} | {group} | {s['returned']} | {s['postings']} | {s['live']} | {s['role']} | {s['relevant']} | {s['companies']} |")

    w("\n## Brave vs Serper overlap (live postings / relevant postings / companies)\n")
    w("| hosts | Brave only | both | Serper only |")
    w("|---|---|---|---|")
    for group in ("supported", "unsupported"):
        def sets(prov):
            rs = [r for k, v in runs.items() if k[2] == group and k[3] == prov and k[4] == "all" for r in v]
            return ({r["cls"]["key"] for r in rs if r["cls"]["live"]},
                    {r["cls"]["key"] for r in rs if r["cls"]["relevant"]},
                    {(r["p"]["ats"], r["p"]["company"]) for r in rs if r["p"] and r["p"]["company"]})
        b, s = sets("brave"), sets("serper")
        cell = lambda f: " / ".join(str(len(f(x, y))) for x, y in zip(b, s))
        w(f"| {group} | {cell(lambda x, y: x - y)} | {cell(lambda x, y: x & y)} | {cell(lambda x, y: y - x)} |")

    w("\n## By ATS (all main runs, both providers, deduplicated)\n")
    w("| ATS | results | distinct postings | live | relevant | companies |")
    w("|---|---|---|---|---|---|")
    by = defaultdict(list)
    for k, v in runs.items():
        if k[4] == "all" and not k[2].startswith("single:"):
            for r in v:
                by[r["p"]["ats"] if r["p"] else "other host"].append(r)
    for ats, rs in sorted(by.items(), key=lambda kv: -len(kv[1])):
        s = stats(rs)
        w(f"| {ats} | {s['returned']} | {s['postings']} | {s['live']} | {s['relevant']} | {s['companies']} |")

    w("\n## Does the OR chain lose results? (supported hosts, live postings)\n")
    w("Brave chain at full depth (10 pages, up to 200) against four single-host runs (3 pages each, up to 240 together)."
      " Serper chain and singles both read up to 6 pages.\n")
    w("| provider | role | loc | chain returned | chain live | singles returned | singles live (union) | only in singles | only in chain |")
    w("|---|---|---|---|---|---|---|---|---|")
    for prov, var in (("brave", "deep"), ("serper", "all")):
        for role in ROLES:
            for loc in LOCS:
                chr_ = runs[(role, loc, "supported", prov, var)]
                ch = {r["cls"]["key"] for r in chr_ if r["cls"]["live"]}
                sir = [r for h in SUPPORTED_HOSTS for r in runs[(role, loc, "single:" + h, prov, "all")]]
                si = {r["cls"]["key"] for r in sir if r["cls"]["live"]}
                w(f"| {prov} | {role} | {loc} | {len(chr_)} | {len(ch)} | {len(sir)} | {len(si)} | {len(si - ch)} | {len(ch - si)} |")
    for prov in ("brave", "serper"):
        w(f"\n{prov} single-host runs, results returned per host (summed over searches): " + ", ".join(
            f"{h}: {sum(len(runs[(r, l, 'single:' + h, prov, 'all')]) for r in ROLES for l in LOCS)}" for h in SUPPORTED_HOSTS))
    w("\n## Everything found on supported hosts, any run (live postings / relevant / companies)\n")
    for prov in ("brave", "serper"):
        rs = [r for k, v in runs.items() if k[3] == prov and (k[2] == "supported" or k[2].startswith("single:")) and k[4] != "pm" for r in v]
        s = stats(rs)
        w(f"- {prov}: {s['live']} / {s['relevant']} / {s['companies']}")
    both = [r for k, v in runs.items() if (k[2] == "supported" or k[2].startswith("single:")) and k[4] != "pm" for r in v]
    s = stats(both)
    w(f"- both: {s['live']} / {s['relevant']} / {s['companies']}")

    w("\n## Does Brave freshness=pm hide live postings? (supported hosts)\n")
    w("| role | loc | live, no filter | live, pm | hidden by pm | of those hidden, published > 31 days ago | pm only |")
    w("|---|---|---|---|---|---|---|")
    cutoff = time.strftime("%Y-%m-%d", time.gmtime(time.time() - 31 * 86400))
    for role in ROLES:
        for loc in LOCS:
            a = {r["cls"]["key"]: r for r in runs[(role, loc, "supported", "brave", "all")] if r["cls"]["live"]}
            m = {r["cls"]["key"]: r for r in runs[(role, loc, "supported", "brave", "pm")] if r["cls"]["live"]}
            hidden = [a[k] for k in a.keys() - m.keys()]
            old = sum(1 for r in hidden if (r["cls"].get("published") or "9")[:10] < cutoff)
            w(f"| {role} | {loc} | {len(a)} | {len(m)} | {len(hidden)} | {old} | {len(m.keys() - a.keys())} |")

    w("\n## Board pull: what the discovered supported companies' whole boards hold\n")
    w("Discovery adds a company to the Watchlist and the Pipeline pulls its whole board, so this is the real yield.\n")
    live_boards = {k: v for k, v in boards.items() if v is not None}
    all_jobs = [j for v in live_boards.values() for j in v]
    w(f"- Companies found on supported ATS: {len(boards)} ({len(live_boards)} with a live board, "
      f"{len(boards) - len(live_boards)} gone or unreadable)")
    w(f"- Their boards hold {len(all_jobs)} live postings in total")
    for role in ROLES:
        rel = [j for j in all_jobs if relevant(j, role)]
        w(f"- {role}: {sum(1 for j in all_jobs if role in role_of(j['title']))} title matches, {len(rel)} also NYC or US remote,"
          f" at {len({id(v) for v in live_boards.values() if any(relevant(j, role) for j in v)})} companies")
    rel_any = [j for j in all_jobs if relevant(j)]
    w(f"- Any of the three roles, NYC or US remote: {len(rel_any)} postings at "
      f"{sum(1 for v in live_boards.values() if any(relevant(j) for j in v))} companies")
    locs = Counter(loc_of(j["location"], j["remote"]) for j in all_jobs if role_of(j["title"]))
    w(f"- Location of title-matching postings: {dict(locs)}")
    w("\nBiggest boards found (live postings, relevant postings):")
    for (ats, co), v in sorted(live_boards.items(), key=lambda kv: -len(kv[1]))[:12]:
        w(f"- {ats}/{co}: {len(v)}, {sum(1 for j in v if relevant(j))}")
    w("\nPer ATS: " + ", ".join(
        f"{ats}: {sum(1 for (a, _) in live_boards if a == ats)} boards, "
        f"{sum(1 for (a, _), v in live_boards.items() if a == ats for j in v if relevant(j))} relevant"
        for ats in sorted(SUPPORTED_ATS)))
    return "\n".join(L) + "\n"


if __name__ == "__main__":
    main()
