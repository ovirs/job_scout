"""PROTOTYPE, throwaway: Workday board read check for ticket #100 (Phase 2 map #87).

Not production code. Answers: can a polite, sequential script read whole Workday
boards through the internal `cxs` endpoints without HTTP 429, at what request cost,
and what does the job list carry without a description call?

Run:
  python3 workday_board_read.py survey --out <dir>                 # one list request per board
  python3 workday_board_read.py read --out <dir> --board HOST/SITE [--details all|N]

Polite by construction: one request at a time, PACE seconds apart, no retries, an
honest User-Agent. The first 429 on a cluster (wd1, wd12, ...) stops every later
request to that cluster for the rest of the run. Every request is logged to
<dir>/requests.jsonl; board data goes to <dir>/boards/. Commit only the report.
"""

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

PACE = 2.0  # seconds between requests
UA = "job-scout-prototype/0.1 (personal job search; one request at a time)"
LIMIT = 20  # the cxs job list rejects larger pages

# Boards found by the role-search yield check (#90), on clusters this machine can reach.
# wd1 and wd5 are left out: Cloudflare still challenges this IP there after #90's burst.
BOARDS = [
    "bigcommerce.wd12.myworkdayjobs.com/Commerce",
    "blackline.wd108.myworkdayjobs.com/blacklinecareers",
    "buildertrend.wd108.myworkdayjobs.com/External_Careers",
    "capitalone.wd12.myworkdayjobs.com/Capital_One",
    "chathamfinancial.wd501.myworkdayjobs.com/ChathamFinancial",
    "cisive.wd108.myworkdayjobs.com/Cisive",
    "experity.wd108.myworkdayjobs.com/Experity_Careers",
    "fortune.wd108.myworkdayjobs.com/Fortune",
    "jdpa.wd501.myworkdayjobs.com/JDPower",
    "lseg.wd3.myworkdayjobs.com/Careers",
    "manulife.wd3.myworkdayjobs.com/MFCJH_Jobs",
    "netflix.wd108.myworkdayjobs.com/Netflix",
    "openlane.wd115.myworkdayjobs.com/OPENLANE_Careers",
    "pax8inc.wd12.myworkdayjobs.com/Pax8Careers",
    "postman.wd108.myworkdayjobs.com/careers",
    "rfcuny.wd108.myworkdayjobs.com/RFCUNY",
    "roche.wd3.myworkdayjobs.com/roche-ext",
    "salesforce.wd12.myworkdayjobs.com/External_Career_Site",
    "sidley.wd501.myworkdayjobs.com/US",
    "southland.wd504.myworkdayjobs.com/External",
    "stord.wd503.myworkdayjobs.com/Stord_External_Career",
    "tapestry.wd108.myworkdayjobs.com/Tapestry_Careers",
    "workiva.wd503.myworkdayjobs.com/careers",
]


class Client:
    def __init__(self, out):
        self.log = open(out / "requests.jsonl", "a")
        self.blocked = set()  # clusters that answered 429
        self.last = 0.0
        self.count = 0

    def call(self, url, body=None):
        host = url.split("/")[2]
        cluster = host.split(".")[1]
        if cluster in self.blocked:
            return None, None
        wait = self.last + PACE - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method="POST" if data else "GET", headers={
            "User-Agent": UA, "Accept": "application/json", "Accept-Language": "en-US",
            **({"Content-Type": "application/json"} if data else {}),
        })
        t0 = time.monotonic()
        headers = {}
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                status, raw, headers = r.status, r.read(), dict(r.headers)
        except urllib.error.HTTPError as e:
            status, raw, headers = e.code, e.read(), dict(e.headers)
        except Exception as e:  # noqa: BLE001 - prototype: log and carry on
            status, raw = -1, repr(e).encode()
        self.last = time.monotonic()
        self.count += 1
        entry = {"t": time.time(), "url": url, "status": status, "ms": round((self.last - t0) * 1000),
                 "bytes": len(raw), "server": headers.get("server") or headers.get("Server"),
                 "cf_mitigated": headers.get("cf-mitigated"), "retry_after": headers.get("Retry-After")}
        self.log.write(json.dumps(entry) + "\n")
        self.log.flush()
        if status == 429:
            self.blocked.add(cluster)
            print(f"  !! 429 on {cluster} ({url}); stopping all requests to {cluster}", file=sys.stderr)
            return status, None
        try:
            return status, json.loads(raw)
        except ValueError:
            return status, None


def api(board):
    host, site = board.split("/")
    tenant = host.split(".")[0]
    return f"https://{host}/wday/cxs/{tenant}/{site}"


def list_page(c, board, offset):
    return c.call(api(board) + "/jobs", {"appliedFacets": {}, "limit": LIMIT, "offset": offset, "searchText": ""})


def survey(c, out):
    rows = []
    for b in BOARDS:
        status, d = list_page(c, b, 0)
        row = {"board": b, "status": status, "total": (d or {}).get("total"),
               "facets": [f.get("facetParameter") for f in (d or {}).get("facets", [])],
               "first_page": (d or {}).get("jobPostings", [])}
        rows.append(row)
        print(f"{status} total={row['total']} {b}")
    (out / "survey.json").write_text(json.dumps(rows, indent=1))


def read(c, out, board, details):
    t0 = time.monotonic()
    n0 = c.count
    status, d = list_page(c, board, 0)
    if not d:
        print(f"list failed: {status}")
        return
    total, postings, pages, page_totals = d.get("total"), list(d.get("jobPostings", [])), 1, [d.get("total")]
    offset = LIMIT
    while offset < (total or 0):
        status, d = list_page(c, board, offset)
        pages += 1
        if not d:
            print(f"  page at offset {offset} failed: {status}")
            break
        got = d.get("jobPostings", [])
        page_totals.append(d.get("total"))
        if not got:
            print(f"  empty page at offset {offset} (total {total})")
            break
        postings.extend(got)
        offset += LIMIT
    list_secs = time.monotonic() - t0
    print(f"list: {len(postings)}/{total} postings, {pages} requests, {list_secs:.0f}s")

    want = postings if details == "all" else postings[: int(details)]
    infos, d0, dstatus = [], time.monotonic(), {}
    for p in want:
        status, d = c.call(api(board) + p["externalPath"])
        dstatus[status] = dstatus.get(status, 0) + 1
        if d:
            info = d.get("jobPostingInfo", {})
            info["_desc_len"] = len(info.pop("jobDescription", "") or "")
            infos.append(info)
        if status == 429:
            break
    detail_secs = time.monotonic() - d0
    print(f"details: {len(infos)}/{len(want)} fetched, statuses {dstatus}, {detail_secs:.0f}s")
    result = {"board": board, "total": total, "list_requests": pages, "list_secs": round(list_secs),
              "postings_listed": len(postings), "page_totals": page_totals, "postings": postings,
              "details_requested": len(want), "detail_statuses": dstatus, "detail_secs": round(detail_secs),
              "details": infos, "requests": c.count - n0, "blocked": sorted(c.blocked)}
    (out / "boards").mkdir(exist_ok=True)
    (out / "boards" / (board.replace("/", "__") + ".json")).write_text(json.dumps(result, indent=1))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["survey", "read"])
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--board", action="append", default=[])
    ap.add_argument("--details", default="5", help="'all' or a number of postings")
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    c = Client(a.out)
    if a.cmd == "survey":
        survey(c, a.out)
    else:
        for b in a.board:
            print(f"== {b}")
            read(c, a.out, b, a.details)
    print(f"{c.count} requests; blocked clusters: {sorted(c.blocked) or 'none'}")


if __name__ == "__main__":
    main()
