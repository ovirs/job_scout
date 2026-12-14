"""PROTOTYPE, throwaway: LinkedIn alert hit-rate check for ticket #101 (Phase 2 map #87).

Not production code. Answers: how many companies in past LinkedIn job-alert emails are on a
supported board (Greenhouse, Ashby, Lever), how many does role search already find, and how
many alert postings fit the user's target roles and locations?

Steps, each cached in <out> so a rerun spends nothing:

  python3 linkedin_alert_hit_rate.py parse   --out <dir> --mbox <alerts.mbox>
  python3 linkedin_alert_hit_rate.py resolve --out <dir>
  python3 linkedin_alert_hit_rate.py report  --out <dir> --role-search <aggregator-check companies.json>
  python3 linkedin_alert_hit_rate.py indexed --out <dir> --role-search <aggregator-check companies.json>

The script never fetches linkedin.com. Companies are resolved through public ATS board APIs
(slug probes) and one Serper search per company. The Serper key is read from .scratch/.env
(serper_api_key) and never printed. Emails and caches stay in <dir>, which git ignores;
commit only the aggregate report.
"""

import argparse
import email
import email.policy
import html
import json
import mailbox
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
ENV = next((p for p in (REPO / ".scratch/.env", REPO.parents[2] / ".scratch/.env") if p.exists()), REPO / ".scratch/.env")
SUPPORTED_ATS = {"greenhouse", "lever", "ashby"}


# ---------------------------------------------------------------- plumbing

def serper_key():
    for line in ENV.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            if k.strip().lower() == "serper_api_key":
                return v.strip().strip("\"'")
    raise SystemExit("serper_api_key missing from .scratch/.env")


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
    except Exception as e:
        return None, url, str(e).encode()


class Cache:
    def __init__(self, path):
        self.path = path
        self.data = json.loads(path.read_text()) if path.exists() else {}
        self.spent = Counter()
        self.dirty = 0

    def get(self, key, fetch, kind):
        if key not in self.data:
            result = fetch()
            self.spent[kind] += 1
            if result is not None and isinstance(result, dict) and result.get("error"):
                return result  # don't cache failures
            self.data[key] = result
            self.dirty += 1
            if self.dirty % 25 == 0:
                self.save()
        return self.data[key]

    def save(self):
        self.path.write_text(json.dumps(self.data))


# ---------------------------------------------------------------- step 1: parse the mbox

JOB_URL = re.compile(r"https?://(?:www\.)?linkedin\.com/(?:comm/)?jobs/view/(\d+)")
NOISE = re.compile(
    r"^(actively recruiting|easy apply|promoted|be an early applicant|\d+ (school )?alumni?|\d+ connections?"
    r"|this company is actively hiring|\d+ company alum(ni)?|\d+ school alum(ni)?|hi .*,|your job alert for .*"
    r"|your profile matches|apply with resume.*|new|viewed|top applicant|\d+ applicants?|fast growing"
    r"|.*\b(alum|alumni|connection|connections) work here\b.*|.*\bmatch(es)? your (skills|preferences)\b.*"
    r"|\$[\d,.]+k?.*|[\d,.]+k?\s*-\s*\$?[\d,.]+k?.*|.*/(yr|year|hr|hour)\b.*|medical|vision|dental|401\(k\)|·.*)$",
    re.I,
)


def body_parts(msg):
    text = htm = None
    for part in msg.walk():
        ct = part.get_content_type()
        if ct == "text/plain" and text is None:
            text = part.get_content()
        elif ct == "text/html" and htm is None:
            htm = part.get_content()
    return text, htm


def parse_text(text):
    """LinkedIn's text/plain alert: per job, a few lines (title, company, location, extras) then 'View job: <url>'."""
    rows, buf, query = [], [], None
    for raw in text.splitlines():
        line = raw.strip()
        q = re.match(r"your job alert for (.+?)(?: in (.+))?$", line, re.I)
        if q:
            query = q.group(1)
        m = JOB_URL.search(line)
        if m and (line.lower().startswith("view job") or line.startswith("http")):
            lines = [l for l in buf if l and not NOISE.match(l) and not set(l) <= set("-=_* ")]
            if len(lines) >= 2:
                rows.append({"li_job_id": m.group(1), "title": lines[-3] if len(lines) >= 3 else lines[-2],
                             "company": lines[-2] if len(lines) >= 3 else lines[-1],
                             "location": lines[-1] if len(lines) >= 3 else "", "raw": lines[-5:], "query": query})
            buf = []
        elif set(line) and set(line) <= set("-=_* "):
            buf = []
        else:
            buf.append(line)
    return rows


def strip_tags(s):
    return html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s))).strip()


def parse_html(htm):
    """Fallback: for each job link, the visible text of the table cell around it."""
    rows, seen = [], set()
    for m in re.finditer(r'<a[^>]+href="(https?://(?:www\.)?linkedin\.com/(?:comm/)?jobs/view/(\d+)[^"]*)"[^>]*>(.*?)</a>', htm, re.S | re.I):
        jid = m.group(2)
        t = strip_tags(m.group(3))
        if jid in seen or not t:
            continue
        seen.add(jid)
        # Company and location follow the title link as the next text nodes.
        tail = htm[m.end(): m.end() + 3000]
        texts = [x for x in (strip_tags(c) for c in re.split(r"</(?:p|td|div|tr|a|span)>", tail)) if x]
        texts = [x for x in texts if not NOISE.match(x)]
        if len(texts) >= 1:
            co, loc = (texts[0].split(" · ", 1) + [""])[:2] if " · " in texts[0] else (texts[0], texts[1] if len(texts) > 1 else "")
            rows.append({"li_job_id": jid, "title": t, "company": co.strip(), "location": loc.strip(), "raw": [t] + texts[:4]})
    return rows


def step_parse(out, mbox_path):
    box = mailbox.mbox(mbox_path, factory=lambda f: email.message_from_binary_file(f, policy=email.policy.default))
    emails, rows, failed = 0, {}, []
    for msg in box:
        sender = str(msg.get("From", "")).lower()
        if "linkedin" not in sender:
            continue
        emails += 1
        subject, date = str(msg.get("Subject", "")), str(msg.get("Date", ""))
        text, htm = body_parts(msg)
        found = parse_text(text) if text else []
        how = "text"
        if not found and htm:
            found, how = parse_html(htm), "html"
        if not found:
            failed.append({"subject": subject, "date": date, "sender": sender})
            continue
        for r in found:
            r.update(subject=subject, date=date, how=how, sender=sender)
            rows.setdefault(r["li_job_id"], r)  # dedupe the same job across alerts
    (out / "alerts.json").write_text(json.dumps(list(rows.values()), indent=1))
    (out / "parse_failed.json").write_text(json.dumps(failed, indent=1))
    cos = Counter(r["company"] for r in rows.values())
    print(f"{emails} LinkedIn emails, {len(failed)} unparsed, {len(rows)} distinct jobs, {len(cos)} distinct companies")
    print("subjects:", Counter(re.sub(r"\d+", "#", f["subject"])[:60] for f in failed).most_common(8))
    for r in list(rows.values())[:12]:
        print(f"  {r['how']:4} | {r['title'][:50]:50} | {r['company'][:30]:30} | {r['location'][:30]}")


# ---------------------------------------------------------------- URL parsing (from the role-search yield check)

UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
OTHER_ATS = {  # host suffix -> ats name (company slug parsed loosely; enough to count)
    "myworkdayjobs.com": "workday", "myworkdaysite.com": "workday", "apply.workable.com": "workable",
    "smartrecruiters.com": "smartrecruiters", "jobvite.com": "jobvite", "bamboohr.com": "bamboohr",
    "recruitee.com": "recruitee", "ats.rippling.com": "rippling", "icims.com": "icims",
    "jazzhr.com": "jazzhr", "applytojob.com": "jazzhr", "breezy.hr": "breezy",
    "dover.com": "dover", "teamtailor.com": "teamtailor", "pinpointhq.com": "pinpoint",
    "paylocity.com": "paylocity", "ultipro.com": "ukg", "ukg.net": "ukg", "adp.com": "adp", "oraclecloud.com": "oracle",
    "taleo.net": "taleo", "successfactors.com": "successfactors", "personio.de": "personio", "personio.com": "personio",
    "gem.com": "gem", "trinethire.com": "trinet", "paycomonline.net": "paycom", "freshteam.com": "freshteam",
}
JOB_BOARDS = ("linkedin.com", "indeed.com", "glassdoor.", "ziprecruiter.com", "builtin", "simplyhired.com", "monster.com",
              "dice.com", "wellfound.com", "levels.fyi", "jobgether.com", "talent.com", "jooble.org", "lensa.com",
              "careerbuilder.com", "otta.com", "welcometothejungle.com", "ycombinator.com", "remoterocketship.com",
              "hiring.cafe", "jobright.ai", "himalayas.app", "remotive.com", "weworkremotely.com", "tealhq.com")


def parse_url(url):
    u = urllib.parse.urlparse(url or "")
    host = u.netloc.lower().split(":")[0]
    parts = [p for p in u.path.split("/") if p]
    q = urllib.parse.parse_qs(u.query)
    first = parts[0].lower() if parts else None
    if host.endswith("greenhouse.io"):
        if first == "embed":
            return "greenhouse", (q.get("for", [""])[0] or "").lower() or None
        return "greenhouse", first
    if host.endswith("lever.co"):
        return "lever", first
    if host == "jobs.ashbyhq.com":
        return "ashby", first
    for suffix, ats in OTHER_ATS.items():
        if host.endswith(suffix):
            return ats, host.split(".")[0] if host.count(".") >= 2 and ats not in ("workable", "smartrecruiters", "rippling", "yc", "wellfound") else first
    return None


# ---------------------------------------------------------------- boards (from the role-search yield check)

def fetch_board(ats, slug):
    """-> {'name': str|None, 'jobs': [{title, location, remote}]} or None if no such board."""
    if ats == "greenhouse":
        status, _, raw = http(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs")
        if status != 200:
            return None
        jobs = [{"title": j.get("title", ""), "location": (j.get("location") or {}).get("name", ""), "remote": False}
                for j in json.loads(raw).get("jobs", [])]
        s2, _, raw2 = http(f"https://boards-api.greenhouse.io/v1/boards/{slug}")
        name = json.loads(raw2).get("name") if s2 == 200 else None
        return {"name": name, "jobs": jobs}
    if ats == "lever":
        status, _, raw = http(f"https://api.lever.co/v0/postings/{slug}?mode=json")
        if status != 200:
            return None
        jobs = []
        for j in json.loads(raw):
            cat = j.get("categories") or {}
            locs = [cat.get("location") or ""] + (cat.get("allLocations") or [])
            jobs.append({"title": j.get("text", ""), "location": " | ".join(dict.fromkeys(filter(None, locs))),
                         "remote": j.get("workplaceType") == "remote"})
        return {"name": None, "jobs": jobs}
    if ats == "ashby":
        status, _, raw = http(f"https://api.ashbyhq.com/posting-api/job-board/{slug}")
        if status != 200:
            return None
        jobs = []
        for j in json.loads(raw).get("jobs", []):
            locs = [j.get("location") or ""] + [s.get("location", "") for s in j.get("secondaryLocations") or []]
            jobs.append({"title": j.get("title", ""), "location": " | ".join(filter(None, locs)),
                         "remote": bool(j.get("isRemote")) or (j.get("workplaceType") or "").lower() == "remote"})
        return {"name": None, "jobs": jobs}
    raise ValueError(ats)


# ---------------------------------------------------------------- relevance (from the role-search yield check)

SW = r"software|back[- ]?end|full[- ]?stack|front[- ]?end|platform|infrastructure|systems|distributed|product|swe|ml|machine learning|ai|data"
NYC = re.compile(r"new york|\bnyc\b|\bny\b|brooklyn|manhattan|queens|jersey city|hoboken|newark|stamford|white plains|long island", re.I)
US = re.compile(r"\b(us|u\.s\.|usa|united states|americas|north america)\b", re.I)
NON_US = re.compile(r"\b(uk|united kingdom|london|emea|europe|germany|berlin|poland|spain|portugal|france|paris|netherlands|amsterdam"
                    r"|ireland|dublin|india|bangalore|bengaluru|hyderabad|canada|toronto|vancouver|montreal|latam|brazil|mexico|argentina"
                    r"|colombia|apac|australia|sydney|singapore|japan|tokyo|israel|tel aviv|romania|switzerland|zurich|sweden|denmark"
                    r"|norway|finland|philippines|south africa|nigeria|kenya|turkey|ukraine|czech|hungary|serbia|greece|italy)\b", re.I)


def role_of(title):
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


def loc_of(location, remote_flag=False):
    loc = location or ""
    if NYC.search(loc):
        return "nyc"
    if remote_flag or re.search(r"remote|anywhere", loc, re.I):
        if NON_US.search(loc) and not US.search(loc):
            return "remote-non-us"
        return "remote"
    return None


def relevant(title, location, remote=False):
    return bool(role_of(title)) and loc_of(location, remote) in ("nyc", "remote")


# ---------------------------------------------------------------- step 2: resolve companies to boards

SUFFIX = re.compile(r"\b(inc|incorporated|llc|l\.l\.c|ltd|limited|corp|corporation|co|company|gmbh|plc|pbc|lp|llp|s\.a|ag|holdings?)\b\.?", re.I)


def norm(s):
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    s = SUFFIX.sub(" ", s.replace("&", " and "))
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def slug_candidates(name):
    n = norm(name)
    words = n.split()
    if not words:
        return []
    c = ["".join(words), "-".join(words)]
    if words[-1] in ("ai", "labs", "lab", "hq", "technologies", "technology", "health", "inc", "io", "app", "software", "group") and len(words) > 1:
        c += ["".join(words[:-1]), "-".join(words[:-1])]
    return list(dict.fromkeys(x for x in c if len(x) >= 2))


def title_sim(a, b):
    na, nb = norm(a), norm(b)
    return SequenceMatcher(None, na, nb).ratio()


def name_sim(a, b):
    return SequenceMatcher(None, norm(a).replace(" ", ""), norm(b).replace(" ", "")).ratio()


def serper(cache, key, q):
    def fetch():
        for attempt in range(3):  # Google via Serper sometimes returns an empty first page; a retry fixes it
            status, _, raw = http("https://google.serper.dev/search", headers={"X-API-KEY": key}, body={"q": q, "num": 10})
            if status != 200:
                print(f"  serper {status}: {raw[:200]!r}", file=sys.stderr)
                return {"error": status}
            data = json.loads(raw)
            if data.get("organic"):
                return data
            time.sleep(2)
        return data
    data = cache.get(f"serper|{q}", fetch, "serper")
    return [r.get("link") for r in (data.get("organic") or [])]


def resolve_company(company, titles, cache, key):
    """-> dict(kind=supported|unsupported|unresolved, ats, slug, evidence, board_jobs)."""
    cands = slug_candidates(company)
    evidence = []

    def board(ats, slug):
        return cache.get(f"board|{ats}|{slug}", lambda: fetch_board(ats, slug), "board")

    def title_hit(b):
        return max((title_sim(t, j["title"]) for t in titles for j in b["jobs"]), default=0) >= 0.85

    # 1. Search: one Serper query per company, quoted name plus its first alert title.
    q = f'"{company}" "{titles[0]}" -site:linkedin.com'
    urls = serper(cache, key, q)
    hits = [(p, u) for u in urls if (p := parse_url(u))]
    # Also count a company careers page that names an ATS host in its URL path (rare) - skipped.
    supported = [(p, u) for p, u in hits if p[0] in SUPPORTED_ATS and p[1]]
    for (ats, slug), u in supported:
        if name_sim(slug, company) >= 0.6 or slug in cands:
            b = board(ats, slug)
            if b is not None:
                return {"kind": "supported", "ats": ats, "slug": slug, "evidence": f"search: {u}",
                        "confirmed": "title" if title_hit(b) else "name", "n_jobs": len(b["jobs"]),
                        "relevant_jobs": sum(relevant(j["title"], j["location"], j["remote"]) for j in b["jobs"])}
            evidence.append(f"search hit {ats}/{slug}, board gone")
    # 2. Slug probes on the three supported ATS.
    for slug in cands:
        for ats in ("greenhouse", "ashby", "lever"):
            b = board(ats, slug)
            if b is None:
                continue
            by_title = title_hit(b)
            by_name = b["name"] is not None and name_sim(b["name"], company) >= 0.8
            if by_title or by_name or slug == cands[0]:
                return {"kind": "supported", "ats": ats, "slug": slug, "evidence": f"slug probe {ats}/{slug}",
                        "confirmed": "title" if by_title else "name" if by_name else "slug only",
                        "n_jobs": len(b["jobs"]), "relevant_jobs": sum(relevant(j["title"], j["location"], j["remote"]) for j in b["jobs"])}
    # 3. Unsupported ATS seen in the search results.
    other = [(p, u) for p, u in hits if p[0] not in SUPPORTED_ATS]
    if other:
        (ats, slug), u = other[0]
        return {"kind": "unsupported", "ats": ats, "slug": slug, "evidence": f"search: {u}"}
    # 4. Nothing: own careers site, LinkedIn-only, or not indexed.
    hosts = [urllib.parse.urlparse(u).netloc.lower() for u in urls]
    boards_only = all(any(b in h for b in JOB_BOARDS) for h in hosts) if hosts else True
    return {"kind": "unresolved", "ats": None, "slug": None,
            "evidence": "; ".join(evidence) or ("only job boards in results" if boards_only else "own site or no ATS host"),
            "top_hosts": hosts[:5]}


def step_resolve(out):
    rows = json.loads((out / "alerts.json").read_text())
    by_co = defaultdict(list)
    for r in rows:
        by_co[r["company"]].append(r["title"])
    cache = Cache(out / "resolve_cache.json")
    key = serper_key()
    res = {}

    def one(co):
        return co, resolve_company(co, by_co[co], cache, key)

    with ThreadPoolExecutor(4) as pool:
        for i, (co, r) in enumerate(pool.map(one, sorted(by_co))):
            res[co] = r
            if i % 25 == 0:
                print(f"  {i}/{len(by_co)} {co!r}: {r['kind']} {r.get('ats')}", file=sys.stderr)
    cache.save()
    (out / "resolved.json").write_text(json.dumps(res, indent=1))
    print(f"spent: {dict(cache.spent)}")
    print(Counter(r["kind"] for r in res.values()))


# ---------------------------------------------------------------- step 3: report

# Hand-checked false matches: the board found belongs to another company, or the name is no company.
NOT_SUPPORTED = {
    "Hinge": "dating app; hinge-health is Hinge Health",
    "LinkedIn": "LinkedIn does not hire on Lever",
    "Confidential": "LinkedIn's placeholder for a hidden employer",
}
ARCHITECT = re.compile(r"\barchitect", re.I)


def bucket(x):
    if x["kind"] == "supported":
        return "supported" if x["confirmed"] in ("title", "name") else "supported, slug only"
    return x["kind"]


def step_report(out, role_search_path):
    rows = json.loads((out / "alerts.json").read_text())
    res = json.loads((out / "resolved.json").read_text())
    for co, why in NOT_SUPPORTED.items():
        if co in res:
            res[co] = {"kind": "unresolved", "ats": None, "slug": None, "evidence": f"override: {why}"}
    rs = {(a, s.lower()) for a, s, *_ in json.loads(Path(role_search_path).read_text())}

    for r in rows:
        r["relevant"] = relevant(r["title"], r["location"])
        r["architect"] = bool(ARCHITECT.search(r["title"])) and loc_of(r["location"]) in ("nyc", "remote")
    cos = defaultdict(list)
    for r in rows:
        cos[r["company"]].append(r)

    def table(names):
        """Companies per bucket, plus distinct boards for supported ones."""
        t, ats, boards, missed = Counter(), Counter(), set(), {}
        for co in names:
            x = res[co]
            b = bucket(x)
            t[b] += 1
            if x["kind"] == "unsupported":
                ats[x["ats"]] += 1
            if b == "supported":
                key = (x["ats"], x["slug"])
                boards.add(key)
                ats[x["ats"]] += 1
                if key not in rs:
                    missed[key] = x
        return t, ats, boards, missed

    L = ["# LinkedIn alert hit-rate check: raw report", ""]
    dates = sorted(email.utils.parsedate_to_datetime(r["date"]) for r in rows if r.get("date"))
    L += [f"- Alert jobs (distinct LinkedIn job ids): {len(rows)}, at {len(cos)} company names",
          f"- Date range: {dates[0]:%Y-%m-%d} to {dates[-1]:%Y-%m-%d}" if dates else "- Date range: unknown",
          f"- Alert queries: {dict(Counter((r.get('query') or 'unknown').lower() for r in rows).most_common())}",
          f"- Relevant (role-search roles, NYC or US-remote): {sum(r['relevant'] for r in rows)} jobs at "
          f"{len({r['company'] for r in rows if r['relevant']})} companies",
          f"- Architect titles in NYC or US-remote (not a role-search role): {sum(r['architect'] for r in rows)} jobs at "
          f"{len({r['company'] for r in rows if r['architect']})} companies",
          f"- Overrides: {NOT_SUPPORTED}", ""]
    sets = (("All alert companies", list(cos)),
            ("Companies with a relevant alert job", [c for c, v in cos.items() if any(r["relevant"] for r in v)]),
            ("Companies with an architect alert job", [c for c, v in cos.items() if any(r["architect"] for r in v)]))
    for label, names in sets:
        t, ats, boards, missed = table(names)
        L += [f"## {label} ({len(names)})", "", "| bucket | companies |", "|---|---|"]
        L += [f"| {k} | {t[k]} |" for k in ("supported", "supported, slug only", "unsupported", "unresolved")]
        new_rel = [x for x in missed.values() if x.get("relevant_jobs")]
        L += ["", f"- Distinct supported boards: {len(boards)}; already in role search: {len(boards) - len(missed)}; "
                  f"missed: {len(missed)}; missed with relevant postings on the board now: {len(new_rel)} "
                  f"({sum(x['relevant_jobs'] for x in new_rel)} postings)",
              f"- By ATS: {dict(ats.most_common())}"]
        sizes = sorted(x["n_jobs"] for x in missed.values())
        if sizes:
            L += [f"- Missed boards' size: median {sizes[len(sizes) // 2]}, under 20 postings: {sum(s < 20 for s in sizes)}, "
                  f"empty: {sum(s == 0 for s in sizes)}"]
        L += [""]
    # Jobs, not companies: how many alert jobs sit where the app could pull them.
    jb = Counter()
    for r in rows:
        x = res[r["company"]]
        b = bucket(x)
        if b == "supported":
            b += ", in role search" if (x["ats"], x["slug"]) in rs else ", missed by role search"
        jb[(b, r["relevant"])] += 1
    L += ["## Alert jobs by where their company is", "", "| bucket | all jobs | relevant jobs |", "|---|---|---|"]
    for b in sorted({k for k, _ in jb}):
        L += [f"| {b} | {jb[(b, True)] + jb[(b, False)]} | {jb[(b, True)]} |"]
    unres = Counter(res[c]["evidence"] for c in cos if res[c]["kind"] == "unresolved")
    L += ["", f"Unresolved reasons: {dict(unres)}", ""]
    (out / "report.md").write_text("\n".join(L))
    print("\n".join(L))
    with open(out / "companies.tsv", "w") as f:  # for the user to spot-check; stays in <out>, git-ignored
        f.write("company\tjobs\trelevant\tarchitect\tbucket\tats\tslug\tin_role_search\tboard_jobs\tboard_relevant\tevidence\n")
        for co, v in sorted(cos.items(), key=lambda kv: -len(kv[1])):
            x = res[co]
            f.write("\t".join(map(str, [co, len(v), sum(r["relevant"] for r in v), sum(r["architect"] for r in v), bucket(x),
                                        x.get("ats"), x.get("slug"), (x.get("ats"), x.get("slug")) in rs,
                                        x.get("n_jobs", ""), x.get("relevant_jobs", ""), x["evidence"]])) + "\n")


# ---------------------------------------------------------------- step 4: are the missed boards indexed?

HOSTS = {"ashby": ["jobs.ashbyhq.com"], "lever": ["jobs.lever.co"],
         "greenhouse": ["job-boards.greenhouse.io", "boards.greenhouse.io"]}


def step_indexed(out, role_search_path):
    """For supported boards role search missed that hold relevant postings now: does Google index
    their engineering postings at all? If yes, broader role searches could reach them; if no, only
    an outside source like LinkedIn alerts can."""
    res = json.loads((out / "resolved.json").read_text())
    rs = {(a, s.lower()) for a, s, *_ in json.loads(Path(role_search_path).read_text())}
    boards = {(x["ats"], x["slug"]) for co, x in res.items()
              if co not in NOT_SUPPORTED and bucket(x) == "supported" and (x["ats"], x["slug"]) not in rs and x.get("relevant_jobs")}
    cache = Cache(out / "resolve_cache.json")
    key = serper_key()
    out_rows = {}
    for ats, slug in sorted(boards):
        titles = []
        for host in HOSTS[ats]:
            titles += [t for t in serper_titles(cache, key, f"site:{host}/{slug} engineer")]
            if titles:
                break
        out_rows[f"{ats}/{slug}"] = {"indexed": len(titles), "relevant_titles": sum(bool(role_of(t)) for t in titles)}
    cache.save()
    (out / "indexed.json").write_text(json.dumps(out_rows, indent=1))
    n = len(out_rows)
    print(f"spent: {dict(cache.spent)}")
    print(f"missed boards with relevant postings now: {n}")
    print(f"  any engineering posting indexed: {sum(v['indexed'] > 0 for v in out_rows.values())}")
    print(f"  a role-matching title indexed:   {sum(v['relevant_titles'] > 0 for v in out_rows.values())}")
    print(f"  nothing indexed:                 {sum(v['indexed'] == 0 for v in out_rows.values())}")


def serper_titles(cache, key, q):
    def fetch():
        status, _, raw = http("https://google.serper.dev/search", headers={"X-API-KEY": key}, body={"q": q, "num": 10})
        return json.loads(raw) if status == 200 else {"error": status}
    data = cache.get(f"serper|{q}", fetch, "serper")
    return [r.get("title", "") for r in (data.get("organic") or [])]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("step", choices=["parse", "resolve", "report", "indexed"])
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--mbox", type=Path)
    ap.add_argument("--role-search", type=Path)
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    if a.step == "parse":
        step_parse(a.out, a.mbox)
    elif a.step == "resolve":
        step_resolve(a.out)
    elif a.step == "report":
        step_report(a.out, a.role_search)
    else:
        step_indexed(a.out, a.role_search)


if __name__ == "__main__":
    main()
