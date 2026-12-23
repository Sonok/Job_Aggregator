"""One fetcher per job-board system. Each returns a list of raw postings:

    {"title", "url", "location", "posted_at" (epoch seconds or None), "hint"}

`hint` is free text from the board (department, team, employment type) used
to help classify the posting.
"""
import json
import re
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

UA = "job-aggregator/0.1"
TIMEOUT = 45


def _request(url, body=None):
    headers = {"User-Agent": UA, "Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers)
    last = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                return json.loads(resp.read())
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503, 504):
                raise
            last = e
        except (urllib.error.URLError, TimeoutError) as e:
            last = e
        time.sleep(1.5 * (attempt + 1))
    raise last


def _iso(s):
    if not s:
        return None
    try:
        return int(datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp())
    except ValueError:
        return None


def greenhouse(board):
    data = _request(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs")
    out = []
    for j in data.get("jobs", []):
        meta = " ".join(str(m.get("value")) for m in (j.get("metadata") or []) if m.get("value"))
        out.append({
            "title": j["title"].strip(),
            "url": j["absolute_url"],
            "location": (j.get("location") or {}).get("name") or "",
            "posted_at": _iso(j.get("first_published") or j.get("updated_at")),
            "hint": meta,
        })
    return out


def lever(site):
    data = _request(f"https://api.lever.co/v0/postings/{site}?mode=json")
    out = []
    for j in data:
        cat = j.get("categories") or {}
        locs = cat.get("allLocations") or ([cat["location"]] if cat.get("location") else [])
        out.append({
            "title": j["text"].strip(),
            "url": j["hostedUrl"],
            "location": "; ".join(locs),
            "posted_at": int(j["createdAt"] / 1000) if j.get("createdAt") else None,
            "hint": " ".join(filter(None, [cat.get("commitment"), cat.get("department"), cat.get("team")])),
        })
    return out


def ashby(board):
    data = _request(f"https://api.ashbyhq.com/posting-api/job-board/{board}")
    out = []
    for j in data.get("jobs", []):
        if j.get("isListed") is False:
            continue
        locs = [j.get("location") or ""] + [s.get("location", "") for s in j.get("secondaryLocations") or []]
        out.append({
            "title": j["title"].strip(),
            "url": j.get("jobUrl") or j.get("applyUrl"),
            "location": "; ".join(x for x in locs if x),
            "posted_at": _iso(j.get("publishedAt")),
            "hint": " ".join(filter(None, [j.get("employmentType"), j.get("department"), j.get("team")])),
        })
    return out


# Workday has no "list everything cheaply" call, so search for early-career terms.
WORKDAY_SEARCHES = ["intern", "new grad", "graduate", "university", "co-op", "early career"]
WORKDAY_MAX_PER_SEARCH = 400


def _workday_date(text):
    """'Posted 3 Days Ago' / 'Posted Today' / 'Posted 30+ Days Ago' -> epoch."""
    if not text:
        return None
    now = datetime.now(timezone.utc)
    t = text.lower()
    if "today" in t:
        return int(now.timestamp())
    if "yesterday" in t:
        return int((now - timedelta(days=1)).timestamp())
    m = re.search(r"(\d+)\+?\s+day", t)
    if m:
        return int((now - timedelta(days=int(m.group(1)))).timestamp())
    return None


def workday(spec):
    tenant, wd, site = spec.split("/")
    base = f"https://{tenant}.{wd}.myworkdayjobs.com"
    api = f"{base}/wday/cxs/{tenant}/{site}/jobs"
    seen, out = set(), []
    for term in WORKDAY_SEARCHES:
        offset = 0
        while offset < WORKDAY_MAX_PER_SEARCH:
            data = _request(api, {"appliedFacets": {}, "limit": 20, "offset": offset, "searchText": term})
            posts = data.get("jobPostings") or []
            for j in posts:
                path = j.get("externalPath")
                if not path or path in seen:
                    continue
                seen.add(path)
                out.append({
                    "title": (j.get("title") or "").strip(),
                    "url": f"{base}/{site}{path}",
                    "location": j.get("locationsText") or "",
                    "posted_at": _workday_date(j.get("postedOn")),
                    "hint": "",
                })
            offset += 20
            if len(posts) < 20:
                break
    return out


def workable(account):
    data = _request(f"https://apply.workable.com/api/v1/widget/accounts/{account}")
    out = []
    for j in data.get("jobs", []):
        loc = ", ".join(x for x in [j.get("city"), j.get("state"), j.get("country")] if x)
        if j.get("telecommuting"):
            loc = (loc + " (Remote)").strip()
        out.append({
            "title": j["title"].strip(),
            "url": j.get("url") or j.get("shortlink"),
            "location": loc,
            "posted_at": _iso(j.get("published_on") or j.get("created_at")),
            "hint": " ".join(filter(None, [j.get("employment_type"), j.get("department")])),
        })
    return out


def rippling(board):
    data = _request(f"https://api.rippling.com/platform/api/ats/v1/board/{board}/jobs")
    by_url = {}
    for j in data:
        loc = (j.get("workLocation") or {}).get("label") or ""
        cur = by_url.get(j["url"])
        if cur:  # the same job is listed once per location
            if loc and loc not in cur["location"]:
                cur["location"] += "; " + loc
            continue
        by_url[j["url"]] = {
            "title": j["name"].strip(),
            "url": j["url"],
            "location": loc,
            "posted_at": None,
            "hint": (j.get("department") or {}).get("label") or "",
        }
    return list(by_url.values())


EIGHTFOLD_SEARCHES = ["intern", "new grad", "graduate"]


def eightfold(spec):
    host, domain = spec.split("|")
    seen, out = set(), []
    for term in EIGHTFOLD_SEARCHES:
        start = 0
        while start < 300:
            q = urllib.parse.urlencode({"domain": domain, "query": term, "start": start, "num": 10})
            data = _request(f"https://{host}/api/apply/v2/jobs?{q}")
            posts = data.get("positions") or []
            for j in posts:
                if j["id"] in seen:
                    continue
                seen.add(j["id"])
                locs = [x.replace(",", ", ") for x in (j.get("locations") or [j.get("location") or ""])]
                out.append({
                    "title": (j.get("posting_name") or j.get("name") or "").strip(),
                    "url": j.get("canonicalPositionUrl") or f"https://{host}/careers/job/{j['id']}",
                    "location": "; ".join(x for x in locs if x),
                    "posted_at": j.get("t_create"),
                    "hint": j.get("department") or "",
                })
            start += 10
            if len(posts) < 10:
                break
    return out


AMAZON_SEARCHES = ["intern", "new grad", "graduate"]


def amazon(_unused=""):
    seen, out = set(), []
    for term in AMAZON_SEARCHES:
        offset = 0
        while offset < 800:
            q = urllib.parse.urlencode({"base_query": term, "result_limit": 100, "offset": offset, "sort": "recent"})
            data = _request(f"https://www.amazon.jobs/en/search.json?{q}")
            posts = data.get("jobs") or []
            for j in posts:
                path = j.get("job_path")
                if not path or path in seen:
                    continue
                seen.add(path)
                try:
                    posted = int(datetime.strptime(j.get("posted_date", ""), "%B %d, %Y")
                                 .replace(tzinfo=timezone.utc).timestamp())
                except ValueError:
                    posted = None
                out.append({
                    "title": (j.get("title") or "").strip(),
                    "url": "https://www.amazon.jobs" + path,
                    "location": j.get("normalized_location") or j.get("location") or "",
                    "posted_at": posted,
                    "hint": "",
                })
            offset += 100
            if len(posts) < 100:
                break
    return out


FETCHERS = {
    "amazon": amazon,
    "greenhouse": greenhouse,
    "lever": lever,
    "ashby": ashby,
    "workday": workday,
    "workable": workable,
    "rippling": rippling,
    "eightfold": eightfold,
}


def fetch(src):
    """src looks like 'greenhouse:janestreet'."""
    kind, _, arg = src.partition(":")
    return FETCHERS[kind](arg)


def _strip_html(html):
    import html as _html
    text = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", html)
    text = re.sub(r"(?i)<(br|/p|/li|/div|/h\d)[^>]*>", "\n", text)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"[ \t]+", " ", _html.unescape(text))


def describe(src, url):
    """Full text of one posting, for reading requirements and eligibility."""
    import html as _html
    kind, _, arg = src.partition(":")
    if kind == "greenhouse":
        m = re.search(r"(?:gh_jid=|/jobs/)(\d+)", url)
        if m:
            data = _request(f"https://boards-api.greenhouse.io/v1/boards/{arg}/jobs/{m.group(1)}")
            return _strip_html(_html.unescape(data.get("content") or ""))
    if kind == "ashby":
        for j in _request(f"https://api.ashbyhq.com/posting-api/job-board/{arg}").get("jobs", []):
            if j.get("jobUrl") == url:
                return j.get("descriptionPlain") or _strip_html(j.get("descriptionHtml") or "")
    if kind == "lever":
        data = _request(f"https://api.lever.co/v0/postings/{arg}/{url.rstrip('/').rsplit('/', 1)[-1]}?mode=json")
        parts = [data.get("descriptionPlain") or ""] + [
            x.get("text", "") + "\n" + _strip_html(x.get("content", "")) for x in data.get("lists") or []
        ] + [data.get("additionalPlain") or ""]
        return "\n".join(parts)
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        return _strip_html(resp.read().decode("utf-8", "replace"))


# Community-maintained lists; they link to each company's own careers page.
COMMUNITY_LISTS = {
    "intern": "https://raw.githubusercontent.com/SimplifyJobs/Summer2027-Internships/dev/.github/scripts/listings.json",
    "new_grad": "https://raw.githubusercontent.com/SimplifyJobs/New-Grad-Positions/dev/.github/scripts/listings.json",
}
COMMUNITY_ROLE = {"Quant": "quant", "AI/ML/Data": "ml", "Software": "swe", "Software Engineering": "swe",
                  "Hardware": "hardware", "Data Science, AI & Machine Learning": "ml"}


def community(level):
    """Return active entries from a community list, tagged with the list's level."""
    out = []
    for j in _request(COMMUNITY_LISTS[level]):
        if not (j.get("active") and j.get("is_visible", True)):
            continue
        out.append({
            "company_name": j.get("company_name") or "",
            "title": (j.get("title") or "").strip(),
            "url": j.get("url") or "",
            "location": "; ".join(j.get("locations") or []),
            "posted_at": j.get("date_posted"),
            "hint": " ".join(j.get("terms") or []),
            "level": level,
            "role_hint": COMMUNITY_ROLE.get(j.get("category"), "other"),
        })
    return out
