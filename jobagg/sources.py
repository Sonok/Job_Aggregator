"""One fetcher per job-board system. Each returns a list of raw postings:

    {"title", "url", "location", "posted_at" (epoch seconds or None), "hint"}

`hint` is free text from the board (department, team, employment type) used
to help classify the posting.
"""
import json
import re
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

UA = "job-aggregator/0.1"
TIMEOUT = 45


def _request(url, body=None, extra=None, raw=False):
    headers = {"User-Agent": UA, "Accept": "application/json", **(extra or {})}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers)
    last = None
    for attempt in range(5):
        wait = 1.5 * (attempt + 1)
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                return resp.read().decode("utf-8", "replace") if raw else json.loads(resp.read())
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503, 504):
                raise
            last = e
            if e.code == 429:   # asked to slow down: wait properly before trying again
                if e.headers.get("Cf-Mitigated") and attempt >= 2:
                    raise           # still refused after two long waits: a bot check, leave it alone
                after = e.headers.get("Retry-After") or ""
                wait = min(90, int(after)) if after.isdigit() else 30 * (attempt + 1)
        except (urllib.error.URLError, TimeoutError) as e:
            last = e
            if attempt >= 2:
                break
        time.sleep(wait)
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
WORKDAY_MAX_PER_SEARCH = 1200
WORKDAY_QUIET_PAGES = 4         # stop a search after this many pages in a row with nothing new and early-career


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
    tenant, wd, site, *host = spec.split("/")   # a 4th part is the host name when it differs from the tenant
    base = f"https://{host[0] if host else tenant}.{wd}.myworkdayjobs.com"
    api = f"{base}/wday/cxs/{tenant}/{site}/jobs"
    from . import classify
    seen, out = set(), []
    # A small site is read whole; a large one is searched. Search results come
    # most-relevant first and the match is loose ("intern" also finds "internal"),
    # so each search runs until the early-career titles have clearly run out.
    first = _request(api, {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": ""})
    terms = [""] if (first.get("total") or 0) <= 300 else WORKDAY_SEARCHES
    for term in terms:
        offset = quiet = 0
        while offset < WORKDAY_MAX_PER_SEARCH and quiet < WORKDAY_QUIET_PAGES:
            data = _request(api, {"appliedFacets": {}, "limit": 20, "offset": offset, "searchText": term})
            posts = data.get("jobPostings") or []
            fresh = any(j.get("externalPath") not in seen and classify.level_of(j.get("title") or "") for j in posts)
            quiet = 0 if fresh or not term else quiet + 1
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
            time.sleep(0.25)   # Workday limits how fast one client may page across its sites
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
    host, domain, *micro = spec.split("|")   # a 3rd part names a microsite (e.g. a campus site), read whole
    seen, out = set(), []
    for term in [""] if micro else EIGHTFOLD_SEARCHES:
        start = 0
        while start < 300:
            q = urllib.parse.urlencode({"domain": domain, "query": term, "start": start, "num": 10,
                                        **({"microsite": micro[0]} if micro else {})})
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


def smartrecruiters(company):
    out, offset = [], 0
    while offset < 2000:
        data = _request(f"https://api.smartrecruiters.com/v1/companies/{company}/postings?limit=100&offset={offset}")
        posts = data.get("content") or []
        for j in posts:
            loc = j.get("location") or {}
            place = ", ".join(x for x in [loc.get("city"), loc.get("region"), (loc.get("country") or "").upper()] if x)
            out.append({
                "title": (j.get("name") or "").strip(),
                "url": f"https://jobs.smartrecruiters.com/{company}/{j['id']}",
                "location": place + (" (Remote)" if loc.get("remote") else ""),
                "posted_at": _iso(j.get("releasedDate")),
                "hint": " ".join(filter(None, [(j.get("typeOfEmployment") or {}).get("label"),
                                               (j.get("experienceLevel") or {}).get("label"),
                                               (j.get("department") or {}).get("label")])),
            })
        offset += 100
        if len(posts) < 100:
            break
    return out


JANE_STREET_CITIES = {"NYC": "New York, NY", "LDN": "London, UK", "HKG": "Hong Kong", "SGP": "Singapore",
                      "AMS": "Amsterdam, Netherlands", "CHI": "Chicago, IL"}


def janestreet(_unused=""):
    out = []
    for j in _request("https://www.janestreet.com/jobs/main.json"):
        out.append({
            "title": (j.get("position") or "").strip(),
            "url": f"https://www.janestreet.com/join-jane-street/position/{j['id']}/",
            "location": JANE_STREET_CITIES.get(j.get("city"), j.get("city") or ""),
            "posted_at": None,
            "hint": " ".join(filter(None, [j.get("availability"), j.get("category")])),
        })
    return out


def gem(board):
    out = []
    for j in _request(f"https://api.gem.com/job_board/v0/{board}/job_posts/"):
        out.append({
            "title": (j.get("title") or "").strip(),
            "url": j.get("absolute_url"),
            "location": (j.get("location") or {}).get("name") or "",
            "posted_at": _iso(j.get("first_published_at")),
            "hint": " ".join(filter(None, [j.get("employment_type")] + [d.get("name") for d in j.get("departments") or []])),
        })
    return out


ASHBY_PAGE_QUERY = (
    "query ApiJobBoardWithTeams($organizationHostedJobsPageName: String!) { jobBoard: jobBoardWithTeams("
    "organizationHostedJobsPageName: $organizationHostedJobsPageName) { jobPostings { id title locationName"
    " employmentType secondaryLocations { locationName } } } }")


def ashbypage(board):
    """Ashby boards whose posting API is switched off: read what the hosted page reads."""
    data = _request("https://jobs.ashbyhq.com/api/non-user-graphql?op=ApiJobBoardWithTeams", {
        "operationName": "ApiJobBoardWithTeams", "variables": {"organizationHostedJobsPageName": board},
        "query": ASHBY_PAGE_QUERY})
    out = []
    for j in ((data.get("data") or {}).get("jobBoard") or {}).get("jobPostings") or []:
        locs = [j.get("locationName") or ""] + [s.get("locationName", "") for s in j.get("secondaryLocations") or []]
        out.append({
            "title": (j.get("title") or "").strip(),
            "url": f"https://jobs.ashbyhq.com/{board}/{j['id']}",
            "location": "; ".join(x for x in locs if x),
            "posted_at": None,
            "hint": j.get("employmentType") or "",
        })
    return out


def peopleforce(host):
    out = []
    for j in _request(f"https://{host}/careers.json"):
        out.append({
            "title": (j.get("title") or "").strip(),
            "url": j.get("vacancy_url"),
            "location": (j.get("location") or {}).get("name") or "",
            "posted_at": int(j["created_at"] / 1000) if isinstance(j.get("created_at"), (int, float)) else None,
            "hint": " ".join(filter(None, [(j.get("work_type") or {}).get("name"), (j.get("department") or {}).get("name")])),
        })
    return out


def comeet(spec):
    uid, token = spec.split("|")
    out = []
    for j in _request(f"https://www.comeet.co/careers-api/2.0/company/{uid}/positions?token={token}"):
        loc = j.get("location") or {}
        out.append({
            "title": (j.get("name") or "").strip(),
            "url": j.get("url_active_page") or j.get("url_comeet_hosted_page"),
            "location": (loc.get("name") or "") + (" (Remote)" if loc.get("is_remote") else ""),
            "posted_at": _iso(j.get("time_updated")),
            "hint": " ".join(filter(None, [j.get("employment_type"), j.get("department")])),
        })
    return out


def hibob(company):
    base = f"https://{company}.careers.hibob.com"
    out = []
    for j in _request(f"{base}/api/job-ad", extra={"companyidentifier": company}).get("jobAdDetails") or []:
        out.append({
            "title": (j.get("title") or "").strip(),
            "url": f"{base}/jobs/{j['id']}",
            "location": ", ".join(x for x in [j.get("site"), j.get("country")] if x),
            "posted_at": _iso(j.get("publishedAt")),
            "hint": " ".join(filter(None, [j.get("employmentType"), j.get("department")])),
        })
    return out


def homerun(company):
    import html as _html
    feed = _request(f"https://feed.homerun.co/{company}", raw=True)
    out = []
    for entry in re.findall(r"(?s)<entry>(.*?)</entry>", feed):
        def tag(name):
            m = re.search(rf"(?s)<{name}[^>]*>(.*?)</{name}>", entry)
            return _html.unescape(re.sub(r"<!\[CDATA\[|\]\]>", "", m.group(1))).strip() if m else ""
        link = re.search(r'<link[^>]*href="([^"]+)"', entry)
        out.append({"title": tag("title"), "url": link.group(1) if link else "", "location": tag("location"),
                    "posted_at": _iso(tag("updated")), "hint": tag("department")})
    return out


def quadeye(_unused=""):
    out = []
    for j in _request("https://www.quadeye.com/api/zoho-recruit/job-openings").get("data") or []:
        title = (j.get("Posting_Title") or "").strip()
        slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
        out.append({"title": title, "url": f"https://www.quadeye.com/jobs/{j['id']}/{slug}",
                    "location": j.get("City") or j.get("Job_Location") or "", "posted_at": None,
                    "hint": ("campus " if j.get("Fresher") else "") + (j.get("Job_Type") or "")})
    return out


def page(url):
    """A careers page that lists its roles as plain links below its own address
    (e.g. /careers/<role>): the link text gives title, place and level."""
    import html as _html
    u = urllib.parse.urlsplit(url)
    text = _request(url, raw=True)
    out, seen = [], set()
    for m in re.finditer(r'(?s)<a[^>]*href="(%s/[^"#?]+)"[^>]*>(.*?)</a>' % re.escape(u.path.rstrip("/")), text):
        parts = [x.strip() for x in _html.unescape(re.sub(r"<[^>]+>", "\n", m.group(2))).split("\n")]
        parts = [x for x in parts if x and x != "·" and "apply" not in x.lower()]
        if len(parts) < 2 or m.group(1) in seen:
            continue
        seen.add(m.group(1))
        tags = [x for x in parts[1:] if x.startswith("[")]
        rest = [x for x in parts[1:] if not x.startswith("[")]
        out.append({"title": " ".join([parts[0], *tags]), "url": f"{u.scheme}://{u.netloc}{m.group(1)}",
                    "location": rest[0] if rest else "", "posted_at": None, "hint": " ".join(rest[1:])})
    return out


def avature(base):
    """Avature career sites (Two Sigma, Bloomberg, EA): HTML list pages. `base`
    is the list or search address without the scheme."""
    import html as _html

    def clean(x):
        return re.sub(r"\s+", " ", _html.unescape(re.sub(r"<[^>]+>", " ", x))).strip()

    out, seen, offset = [], set(), 0
    while offset < 1000:
        text = _request(f"https://{base}?jobRecordsPerPage=10&jobOffset={offset}", raw=True)
        found = 0
        for art in re.findall(r"(?s)<article.*?</article>", text):
            m = re.search(r'(?s)<a[^>]*href="(https://[^"]*/JobDetail/[^"]+/(\d+))"[^>]*>(.*?)</a>', art)
            if not m or m.group(2) in seen:
                continue
            seen.add(m.group(2)); found += 1
            spans = [clean(x) for x in re.findall(r'(?s)<span class="(?:paragraph_inner-span|list-item-[a-zA-Z]+)"[^>]*>(.*?)</span>', art)]
            out.append({"title": clean(m.group(3)), "url": m.group(1), "location": spans[0] if spans else "",
                        "posted_at": None, "hint": " ".join(spans[1:])})
        if not found:
            break
        offset += 10
    return out


def pinpoint(sub):
    out = []
    for j in _request(f"https://{sub}.pinpointhq.com/postings.json").get("data") or []:
        out.append({"title": (j.get("title") or "").strip(), "url": j.get("url"),
                    "location": (j.get("location") or {}).get("name") or "", "posted_at": None,
                    "hint": ((j.get("job") or {}).get("department") or {}).get("name") or ""})
    return out


def paylocity(guid):
    text = _request(f"https://recruiting.paylocity.com/recruiting/jobs/All/{guid}", raw=True)
    m = re.search(r"(?s)window\.pageData\s*=\s*(\{.*?\});\s*</script>", text)
    out = []
    for j in (json.loads(m.group(1)).get("Jobs") or []) if m else []:
        out.append({"title": (j.get("JobTitle") or "").strip(),
                    "url": f"https://recruiting.paylocity.com/Recruiting/Jobs/Details/{j['JobId']}",
                    "location": j.get("LocationName") or "", "posted_at": _iso(j.get("PublishedDate")), "hint": ""})
    return out


def deshaw(_unused=""):
    text = _request("https://www.deshaw.com/careers", raw=True)
    m = re.search(r'(?s)<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', text)
    props = json.loads(m.group(1))["props"]["pageProps"]
    out = []
    for kind in ("internships", "regularJobs"):
        for j in props.get(kind) or []:
            path = ((j.get("data") or {}).get("jobUrl") or "").lower().strip("/")
            out.append({"title": (j.get("displayName") or "").strip(),
                        "url": "https://www.deshaw.com/careers/" + path.removeprefix("careers/"),
                        "location": "; ".join(o.get("name", "") for o in j.get("office") or [] if isinstance(o, dict)),
                        "posted_at": None, "hint": "intern" if kind == "internships" else ""})
    return out


PCSX_SEARCHES = ["intern", "graduate", "university"]


def pcsx(spec):
    """Eightfold's newer search (Microsoft, Qualcomm, Autodesk): ten results a page."""
    host, domain = spec.split("|")
    seen, out = set(), []
    for term in PCSX_SEARCHES:
        start = 0
        while start < 400:
            q = urllib.parse.urlencode({"domain": domain, "query": term, "start": start})
            data = (_request(f"https://{host}/api/pcsx/search?{q}").get("data") or {})
            posts = data.get("positions") or []
            for j in posts:
                if j["id"] in seen:
                    continue
                seen.add(j["id"])
                out.append({"title": (j.get("name") or "").strip(), "url": f"https://{host}{j.get('positionUrl') or ''}",
                            "location": "; ".join(j.get("locations") or []), "posted_at": j.get("postedTs"),
                            "hint": j.get("department") or ""})
            start += 10
            if len(posts) < 10 or start >= (data.get("count") or 0):
                break
            time.sleep(0.4)   # this API throttles quick bursts
    return out


GOOGLE_JOBS = "https://www.google.com/about/careers/applications/jobs/results/"


def google(company=""):
    """Google's careers site embeds its results as JSON in the page. With no
    argument: Google's intern and early-career roles. With 'DeepMind': all of DeepMind's."""
    queries = ["company=DeepMind"] if company else ["employment_type=INTERN", "target_level=INTERN_AND_APPRENTICE", "target_level=EARLY"]
    seen, out = set(), []
    for query in queries:
        for page_no in range(1, 30):
            text = _request(f"{GOOGLE_JOBS}?{query}&page={page_no}", raw=True)
            m = re.search(r"(?s)AF_initDataCallback\(\{key: 'ds:1'.*?data:(.*?), sideChannel:", text)
            rows = (json.loads(m.group(1))[0] or []) if m else []
            for j in rows:
                if j[0] in seen or (j[7] == "DeepMind") != bool(company):
                    continue
                seen.add(j[0])
                out.append({"title": j[1], "url": f"{GOOGLE_JOBS}{j[0]}",
                            "location": "; ".join(x[0] for x in j[9] or [] if x and x[0]),
                            "posted_at": (j[12] or [None])[0], "hint": "" if company else "campus " + query})
            if len(rows) < 20:
                break
    return out


def apple(_unused=""):
    out = []
    for page_no in range(1, 40):
        data = _request("https://jobs.apple.com/api/v1/search", {
            "query": "", "filters": {"teams": [{"team": "teamsAndSubTeams-STDNT", "subTeam": "subTeam-INTRN"}]},
            "page": page_no, "locale": "en-us", "sort": "newest",
            "format": {"longDate": "MMMM D, YYYY", "mediumDate": "MMM D, YYYY"}})
        rows = (data.get("res") or data).get("searchResults") or []
        for j in rows:
            out.append({"title": (j.get("postingTitle") or "").strip(),
                        "url": f"https://jobs.apple.com/en-us/details/{j.get('positionId')}/{j.get('transformedPostingTitle')}",
                        "location": "; ".join(x.get("name", "") for x in j.get("locations") or []),
                        "posted_at": _iso(j.get("postDateInGMT")), "hint": "intern"})
        if len(rows) < 20:
            break
    return out


def tiktok(site):
    """TikTok ('tiktok') and ByteDance ('en') share one careers API. 202 = intern, 201 = graduate."""
    web = "https://lifeattiktok.com/search/" if site == "tiktok" else "https://joinbytedance.com/search/"
    seen, out = set(), []
    for kind, hint in (("202", "intern"), ("201", "new grad")):
        offset = 0
        while offset < 3000:
            data = _request(
                f"https://api.lifeattiktok.com/api/v1/public/supplier/search/job/posts?keyword=&limit=100&offset={offset}",
                {"recruitment_id_list": [kind], "job_category_id_list": [], "subject_id_list": [],
                 "location_code_list": [], "keyword": "", "limit": 100, "offset": offset},
                extra={"website-path": site}).get("data") or {}
            rows = data.get("job_post_list") or []
            for j in rows:
                if j["id"] in seen:
                    continue
                seen.add(j["id"])
                city, places = j.get("city_info") or {}, []
                while city:
                    places.append(city.get("en_name") or ""); city = city.get("parent")
                out.append({"title": (j.get("title") or "").strip(), "url": web + str(j["id"]),
                            "location": ", ".join(x for x in places if x), "posted_at": None, "hint": hint})
            offset += 100
            if len(rows) < 100:
                break
    return out


def oraclehcm(spec):
    """Oracle Recruiting Cloud (Oracle, Uber). Its keyword search is loose, so read everything."""
    host, site = spec.split("|")
    out, offset = [], 0
    while offset < 6000:
        data = _request(
            f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions?onlyData=true"
            f"&expand=requisitionList.secondaryLocations&finder=findReqs;siteNumber={site},limit=200,offset={offset},"
            "sortBy=POSTING_DATES_DESC")
        item = (data.get("items") or [{}])[0]
        rows = item.get("requisitionList") or []
        for j in rows:
            locs = [j.get("PrimaryLocation") or ""] + [x.get("Name", "") for x in j.get("secondaryLocations") or []]
            out.append({"title": (j.get("Title") or "").strip(),
                        "url": f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{j['Id']}",
                        "location": "; ".join(x for x in locs if x), "posted_at": _iso(j.get("PostedDate")),
                        "hint": " ".join(filter(None, [j.get("WorkerType"), j.get("StudyLevel")]))})
        offset += 200
        if not rows or offset >= (item.get("TotalJobsCount") or 0):
            break
    return out


def attrax(host):
    """SmartRecruiters 'Attrax' career sites (ServiceNow): one XML feed with every job."""
    import html as _html
    feed = _request(f"https://{host}/jobs/xml/?rss=true", raw=True)
    out = []
    for job in re.findall(r"(?s)<job>(.*?)</job>", feed):
        def tag(name):
            m = re.search(rf"(?s)<{name}>(.*?)</{name}>", job)
            return _html.unescape(re.sub(r"<!\[CDATA\[|\]\]>", "", m.group(1))).strip() if m else ""
        out.append({"title": tag("title"), "url": tag("url"),
                    "location": ", ".join(x for x in [tag("city"), tag("state"), tag("country")] if x),
                    "posted_at": _iso(tag("date")), "hint": " ".join([tag("jobtype"), tag("category")])})
    return out


def talentbrew(host):
    """Radancy TalentBrew sites (Intuit): search results come back as HTML inside JSON."""
    import html as _html
    seen, out = set(), []
    for term in ["intern", "new grad", "graduate", "university"]:
        for page_no in range(1, 10):
            q = urllib.parse.urlencode({"ActiveFacetID": 0, "CurrentPage": page_no, "RecordsPerPage": 100, "Keywords": term,
                                        "SearchResultsModuleName": "Search Results",
                                        "SearchFiltersModuleName": "Search Filters", "SearchType": 5})
            text = _request(f"https://{host}/search-jobs/results?{q}").get("results") or ""
            rows = re.findall(r'(?s)<a[^>]*href="(/job/[^"]+)"[^>]*>(.*?)</a>', text)
            for href, inner in rows:
                if href in seen:
                    continue
                seen.add(href)
                title = re.search(r"(?s)<h2[^>]*>(.*?)</h2>", inner)
                loc = re.search(r'(?s)class="job-location"[^>]*>(.*?)<', inner)
                out.append({"title": _html.unescape(re.sub(r"<[^>]+>", "", title.group(1) if title else inner)).strip(),
                            "url": f"https://{host}{href}", "location": _html.unescape(loc.group(1)).strip() if loc else "",
                            "posted_at": None, "hint": ""})
            if len(rows) < 100:
                break
    return out


def atlassian(_unused=""):
    text = _request("https://www.atlassian.com/company/careers/all-jobs", raw=True)
    m = re.search(r'"type":"careersGallery","parameters":\{"data":\{"type":"json","value":', text)
    rows = json.JSONDecoder().raw_decode(text[m.end():])[0] if m else []
    out = []
    for j in rows:
        f = j.get("fields") or j
        out.append({"title": (f.get("title") or "").strip(),
                    "url": f"https://www.atlassian.com/company/careers/details/{f.get('id')}",
                    "location": "; ".join(f.get("locations") or []), "posted_at": None, "hint": f.get("category") or ""})
    return out


FETCHERS = {
    "pcsx": pcsx,
    "google": google,
    "apple": apple,
    "tiktok": tiktok,
    "oraclehcm": oraclehcm,
    "attrax": attrax,
    "talentbrew": talentbrew,
    "atlassian": atlassian,
    "avature": avature,
    "pinpoint": pinpoint,
    "paylocity": paylocity,
    "deshaw": deshaw,
    "page": page,
    "comeet": comeet,
    "hibob": hibob,
    "homerun": homerun,
    "quadeye": quadeye,
    "gem": gem,
    "ashbypage": ashbypage,
    "peopleforce": peopleforce,
    "smartrecruiters": smartrecruiters,
    "janestreet": janestreet,
    "amazon": amazon,
    "greenhouse": greenhouse,
    "lever": lever,
    "ashby": ashby,
    "workday": workday,
    "workable": workable,
    "rippling": rippling,
    "eightfold": eightfold,
}


# Boards that share one provider are read a few at a time: Workday and Eightfold
# refuse a client that pages through many of their sites at once.
_NO_LIMIT = threading.BoundedSemaphore(64)
_LIMITS = {"workday": threading.BoundedSemaphore(2), "eightfold": threading.BoundedSemaphore(1),
           "pcsx": threading.BoundedSemaphore(1), "avature": threading.BoundedSemaphore(2)}


def split(src):
    """'greenhouse:radixuniversity!campus' -> ('greenhouse', 'radixuniversity', 'campus')."""
    src, _, flag = src.partition("!")
    kind, _, arg = src.partition(":")
    return kind, arg, flag


def fetch(src):
    """src looks like 'greenhouse:janestreet'. A trailing '!campus' marks a board
    that only lists student and graduate roles, so every posting on it is kept."""
    kind, arg, flag = split(src)
    with _LIMITS.get(kind, _NO_LIMIT):
        out = FETCHERS[kind](arg)
    if flag == "campus":
        for r in out:
            r["hint"] = (r.get("hint") or "") + " campus"
    return out


def _strip_html(html):
    import html as _html
    text = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", html)
    text = re.sub(r"(?i)<(br|/p|/li|/div|/h\d)[^>]*>", "\n", text)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"[ \t]+", " ", _html.unescape(text))


def describe(src, url):
    """Full text of one posting, for reading requirements and eligibility."""
    import html as _html
    kind, arg, _ = split(src)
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
