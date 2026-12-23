"""Read each posting's own description and pull out who may apply.

Stores, per posting:
  req   the lines of the description about graduation dates, class standing,
        degree level, work authorization and deadlines
  elig  '' if nothing rules the user out; the reason they cannot apply; or, when
        it is a judgement call, a note starting with "Check:" (shown, never hidden)
"""
import re
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

from . import scrape, sources
from .config import Config

REQ_LINE = re.compile(
    r"graduat|class of|freshm|sophomore|first[- ]year|second[- ]year|\bjunior\b|\bsenior\b|penultimate|final[- ]year"
    r"|20(26|27|28|29|30)|ph\.?d|master|undergrad|bachelor|eligib|enrolled|pursuing|high school"
    r"|authoriz|sponsor|deadline|apply by|applications (close|open)|years? of (professional |relevant |industry )?experience",
    re.I)
NOISE = re.compile(
    r"equal opportunity|veteran|disabilit|insurance|benefits|401|accommodat|privacy|e-verify|criminal|gender|race,"
    r"|we do sponsor visas|aren't able to successfully sponsor|campaign badge|pay range|salary|compensation", re.I)
MONTHS = {m: i + 1 for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}
SEASONS = {"winter": 12, "spring": 5, "summer": 8, "fall": 12, "autumn": 12}
DATE = re.compile(
    r"(?:(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?|(winter|spring|summer|fall|autumn))?\s*(?:of\s+)?(20[2-3]\d)", re.I)


def _api_source(src, url):
    """Postings found through community lists often live on a board we can read directly."""
    u = urllib.parse.urlsplit(url)
    host, parts = u.netloc.lower(), [p for p in u.path.split("/") if p]
    if "greenhouse.io" in host and len(parts) >= 3 and parts[1] == "jobs":
        return f"greenhouse:{parts[0]}"
    if host == "jobs.lever.co" and parts:
        return f"lever:{parts[0]}"
    if host == "jobs.ashbyhq.com" and parts:
        return f"ashby:{parts[0]}"
    if host.endswith("myworkdayjobs.com"):
        return "workdayurl:"
    return src


def req_lines(text, limit=6):
    text = re.sub(r"(20[2-3])\s(\d)", r"\1\2", text)      # boards sometimes split "202 8"
    text = re.sub(r"(\w)\s([a-z])\b(?=\s|[.,])", r"\1\2", text) if False else text
    out, seen = [], set()
    for s in re.split(r"(?<=[.!?;])\s+|\n+|\s[•·]\s", text):
        s = re.sub(r"\s+", " ", s).strip(" -•·*")
        if not (25 < len(s) < 320) or not REQ_LINE.search(s) or NOISE.search(s):
            continue
        key = s.lower()[:60]
        if key in seen:
            continue
        seen.add(key)
        out.append(s)
        if len(out) >= limit:
            break
    return out


def _dates(sentence):
    found = []
    for mon, season, year in DATE.findall(sentence):
        month = MONTHS.get(mon.lower()[:3]) if mon else SEASONS.get(season.lower()) if season else None
        found.append((int(year), month))
    return found


def check(lines, title, grad):
    """Return '' or the reason the posting is closed to someone graduating at `grad` (year, month)."""
    gy, gm = grad
    me = gy * 12 + gm
    everything = " ".join(lines).lower()
    for s in [title, *lines]:
        low = s.lower()
        if "$" in s or "/hour" in low or "per hour" in low:
            continue                                   # pay bands by class year, not a restriction
        if re.search(r"\b(junior|senior|master|graduate student|all (class )?years)", everything) and "graduat" not in low:
            continue                                   # the posting welcomes later years too
        if re.search(r"class of\s+20(29|3\d)|\b(freshm[ae]n|sophomores?)\b(?!.*\b(junior|senior|master|graduate students))", low) \
                and not re.search(r"junior|senior|all (class )?years|any year", low):
            return "For first-years, sophomores or a later class. Posting says: " + s[:180]
        if "second year of study" in low or "second-year students" in low:
            return "For second-year students. Posting says: " + s[:180]
        if not re.search(r"graduat", low):
            continue
        dates = _dates(s)
        if not dates:
            continue
        if re.search(r"\b(by|before|no later than|prior to)\b[^.]{0,25}(20[2-3]\d|jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec|winter|spring|summer|fall)", low) \
                and len(dates) == 1:
            continue                                   # an upper bound only
        lo_y, lo_m = min(dates, key=lambda d: (d[0], d[1] or 1))
        hi_y, hi_m = max(dates, key=lambda d: (d[0], d[1] or 12))
        lo = lo_y * 12 + (lo_m or 1)
        hi = hi_y * 12 + (hi_m or 12)
        # A December graduate is routinely counted with the following spring's class.
        if lo > me + 6 or (lo_m and lo > me):
            return "Wants a later graduating class than Dec 2027. Posting says: " + s[:200]
        if len(dates) >= 2 and hi < me:
            # A judgement call (a December graduate is sometimes accepted): flag it, do not hide it.
            return "Check: graduation window may end before yours. Posting says: " + s[:200]
    return ""


def _describe(row, ashby_cache):
    src = _api_source(row["source"], row["url"])
    kind, arg, _ = sources.split(src)
    if kind == "ashby":
        if arg not in ashby_cache:
            data = sources._request(f"https://api.ashbyhq.com/posting-api/job-board/{arg}")
            ashby_cache[arg] = {j.get("jobUrl"): j.get("descriptionPlain") or "" for j in data.get("jobs", [])}
        return ashby_cache[arg].get(row["url"].split("?")[0], "")
    if kind in ("workday", "workdayurl"):
        u = urllib.parse.urlsplit(row["url"])
        tenant = u.netloc.split(".")[0]
        parts = [p for p in u.path.split("/") if p]
        if parts and re.fullmatch(r"[a-z]{2}-[A-Z]{2}", parts[0]):
            parts = parts[1:]
        site, rest = parts[0], "/".join(parts[1:])
        data = sources._request(f"https://{u.netloc}/wday/cxs/{tenant}/{site}/{rest}")
        info = data.get("jobPostingInfo") or {}
        return sources._strip_html(info.get("jobDescription") or "")
    return sources.describe(src, row["url"])


def run(limit=None, log=print, everything=False):
    cfg = Config()
    grad = cfg.graduation
    db = scrape.connect()
    rows = []
    for r in db.execute("SELECT rowid, * FROM jobs WHERE active=1 AND source!='curated'" +
                        ("" if everything else " AND req IS NULL")):
        if cfg.region(r["location"]) == "intl":
            continue
        if r["level"] != "program" and r["role"] not in ("quant", "swe", "ml"):
            continue
        rows.append(r)
    rows = rows[:limit] if limit else rows
    log(f"Reading {len(rows)} postings…")
    ashby_cache = {}
    # Warm the Ashby cache serially so threads do not fetch the same board twice.
    for r in rows:
        if _api_source(r["source"], r["url"]).startswith("ashby:"):
            try:
                _describe(r, ashby_cache)
            except Exception:
                pass

    def work(r):
        try:
            return r, _describe(r, ashby_cache), None
        except Exception as e:
            return r, "", f"{type(e).__name__}"

    read = failed = closed = 0
    with ThreadPoolExecutor(8) as pool:
        for r, text, err in pool.map(work, rows):
            lines = req_lines(text) if text else []
            if err or not text:
                failed += 1
            else:
                read += 1
            reason = check(lines, r["title"], grad) if grad else ""
            closed += bool(reason)
            db.execute("UPDATE jobs SET req=?, elig=? WHERE rowid=?", ("\n".join(lines), reason, r["rowid"]))
    db.commit()
    scrape.save_fits(db)
    db.close()
    log(f"Read {read} descriptions ({failed} could not be read). {closed} are closed to you.")
