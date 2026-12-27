"""Fetch every source, keep early-career postings, and store them in SQLite."""
import json
import re
import sqlite3
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

from . import classify, sources
from .config import DB_FILE, FIT_FILE, ROOT, Config

SNAPSHOT = ROOT / "docs" / "jobs.json"

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    key TEXT PRIMARY KEY,
    company TEXT NOT NULL,
    title TEXT NOT NULL,
    url TEXT NOT NULL,
    location TEXT NOT NULL DEFAULT '',
    level TEXT NOT NULL,          -- intern | new_grad | program
    role TEXT NOT NULL,           -- quant | ml | swe | hardware | other
    source TEXT NOT NULL,
    posted_at INTEGER,
    first_seen INTEGER NOT NULL,
    last_seen INTEGER NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT ''   -- '' | saved | applied | hidden
);
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
"""

DROP_PARAMS = re.compile(r"^(utm_|ref$|source$|src$|gh_src$|lever-source|trk)", re.IGNORECASE)


def connect():
    db = sqlite3.connect(DB_FILE)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    have = {r["name"] for r in db.execute("PRAGMA table_info(jobs)")}
    if "fit" not in have:  # personal fit 0-10 and a one-line reason, written by the rank-roles skill
        db.execute("ALTER TABLE jobs ADD COLUMN fit REAL")
        db.execute("ALTER TABLE jobs ADD COLUMN fit_note TEXT")
    if "req" not in have:  # requirement lines read from the posting, and why it is closed to the user (if it is)
        db.execute("ALTER TABLE jobs ADD COLUMN req TEXT")
        db.execute("ALTER TABLE jobs ADD COLUMN elig TEXT")
    return db


def url_key(url):
    u = urllib.parse.urlsplit(url.strip())
    query = [(k, v) for k, v in urllib.parse.parse_qsl(u.query) if not DROP_PARAMS.match(k)]
    host = u.netloc.lower().removeprefix("www.")
    return f"{host}{u.path.rstrip('/')}" + ("?" + urllib.parse.urlencode(sorted(query)) if query else "")


def _title_key(company, title):
    return company + "|" + re.sub(r"[^a-z0-9]+", "", title.lower())


def _fetch_company(item):
    name, src = item
    try:
        return name, src, sources.fetch(src), None
    except Exception as e:  # one broken board must not stop the run
        return name, src, [], f"{type(e).__name__}: {e}"


def _fetch_community(level):
    try:
        return level, sources.community(level), None
    except Exception as e:
        return level, [], f"{type(e).__name__}: {e}"


def collect(cfg, log=print):
    """Return (jobs, ok_sources, errors). jobs is a dict keyed by url_key."""
    jobs, ok, errors = {}, set(), {}
    titles = set()

    targets = [(n, src) for n, c in cfg.companies.items() for src in cfg.sources(c)]
    with ThreadPoolExecutor(12) as pool:
        company_results = list(pool.map(_fetch_company, targets))
        community_results = list(pool.map(_fetch_community, sources.COMMUNITY_LISTS))

    for name, src, raw, err in company_results:
        if err:
            errors[f"{name} ({src})"] = err
            continue
        ok.add(src)
        kept = 0
        for r in raw:
            if not r.get("url") or not r.get("title"):
                continue
            level = classify.level_of(r["title"], r.get("hint", ""))
            if not level:
                continue
            key = url_key(r["url"])
            if key in jobs and jobs[key]["company"] != name:
                continue  # two companies share a board; the first one listed keeps the posting
            jobs[key] = {
                "key": key, "company": name, "title": r["title"], "url": r["url"],
                "location": r["location"], "level": level, "role": classify.role_of(r["title"]),
                "source": src, "posted_at": r.get("posted_at"),
            }
            titles.add(_title_key(name, r["title"]))
            kept += 1
        log(f"  {name:32s} {src:48s} {len(raw):5d} postings, {kept:3d} early-career")

    for level, raw, err in community_results:
        src = f"community:{level}"
        if err:
            errors[src] = err
            continue
        ok.add(src)
        kept = 0
        for r in raw:
            name = cfg.match_company(r["company_name"])
            if not name or not r["url"]:
                continue
            key = url_key(r["url"])
            if key in jobs or _title_key(name, r["title"]) in titles:
                continue  # already have it straight from the company's board
            lvl = "program" if classify.level_of(r["title"]) == "program" else level
            jobs[key] = {
                "key": key, "company": name, "title": r["title"], "url": r["url"],
                "location": r["location"], "level": lvl,
                "role": classify.role_of(r["title"], fallback=r["role_hint"]),
                "source": src, "posted_at": r.get("posted_at"),
            }
            titles.add(_title_key(name, r["title"]))
            kept += 1
        log(f"  community {level:10s} list: {len(raw)} active entries, {kept} new for your companies")

    return jobs, ok, errors


def _snapshot():
    """The last published snapshot: (dates by posting key, when tracking began).

    The database is not kept in git, so the daily refresh starts from an empty one. Without this,
    every posting would look first seen today on every run.
    """
    try:
        data = json.loads(SNAPSHOT.read_text())
    except (OSError, ValueError):
        return {}, None
    dates = {j["key"]: (j.get("first_seen"), j.get("posted_at")) for j in data.get("jobs", [])
             if j.get("source") != "curated"}
    return dates, data.get("since")


def _earliest(*times):
    """Boards that report 'last updated' or '30+ days ago' drift forward; the earliest date seen is kept."""
    times = [t for t in times if t]
    return min(times) if times else None


def store(db, jobs, ok_sources, errors, cfg):
    now = int(time.time())
    known = {row["key"]: row["posted_at"] for row in db.execute("SELECT key, posted_at FROM jobs")}
    before, since = _snapshot()
    if not db.execute("SELECT 1 FROM meta WHERE k='since'").fetchone():
        # Postings first seen on the day tracking began were not new that day; they were just all there.
        firsts = [r[0] for r in db.execute("SELECT first_seen FROM jobs WHERE source!='curated'")]
        firsts += [f for f, _ in before.values() if f]
        db.execute("INSERT INTO meta VALUES ('since', ?)", (str(since or min(firsts, default=now)),))
    new = 0
    for j in jobs.values():
        if j["key"] in known:
            db.execute(
                "UPDATE jobs SET company=?, title=?, url=?, location=?, level=?, role=?, source=?,"
                " posted_at=?, last_seen=?, active=1 WHERE key=?",
                (j["company"], j["title"], j["url"], j["location"], j["level"], j["role"], j["source"],
                 _earliest(j["posted_at"], known[j["key"]]), now, j["key"]),
            )
        else:
            first, posted = before.get(j["key"], (None, None))
            new += not first
            db.execute(
                "INSERT INTO jobs (key, company, title, url, location, level, role, source, posted_at,"
                " first_seen, last_seen) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (j["key"], j["company"], j["title"], j["url"], j["location"], j["level"], j["role"],
                 j["source"], _earliest(j["posted_at"], posted), first or now, now),
            )
    # A posting has closed if its source answered this run but no longer lists it.
    closed = 0
    if ok_sources:
        marks = ",".join("?" * len(ok_sources))
        cur = db.execute(
            f"UPDATE jobs SET active=0 WHERE active=1 AND last_seen<? AND source IN ({marks})",
            (now, *ok_sources),
        )
        closed = cur.rowcount
    # Postings for companies removed from companies.toml go away too.
    names = list(cfg.companies)
    db.execute(
        f"UPDATE jobs SET active=0 WHERE source!='curated' AND company NOT IN ({','.join('?' * len(names))})", names
    )
    db.execute("INSERT OR REPLACE INTO meta VALUES ('last_run', ?)", (json.dumps(
        {"at": now, "found": len(jobs), "new": new, "closed": closed, "errors": errors}),))
    db.commit()
    return new, closed


def save_fits(db):
    rows = db.execute("SELECT key, fit, fit_note, req, elig FROM jobs"
                      " WHERE fit IS NOT NULL OR req IS NOT NULL ORDER BY key")
    FIT_FILE.write_text(json.dumps(
        {r["key"]: [r["fit"], r["fit_note"] or "", r["req"], r["elig"] or ""] for r in rows}, indent=0))


def load_fits(db):
    """Apply saved fit scores to postings that have none (e.g. a new database)."""
    if not FIT_FILE.exists():
        return
    for key, vals in json.loads(FIT_FILE.read_text()).items():
        fit, note, req, elig = (list(vals) + [None, ""])[:4]
        if fit is not None:
            db.execute("UPDATE jobs SET fit=?, fit_note=? WHERE key=? AND fit IS NULL", (fit, note, key))
        if req is not None:
            db.execute("UPDATE jobs SET req=?, elig=? WHERE key=? AND req IS NULL", (req, elig, key))
    db.commit()


def run(log=print):
    cfg = Config()
    log(f"Fetching {sum(len(cfg.sources(c)) for c in cfg.companies.values())} company boards + community lists…")
    jobs, ok, errors = collect(cfg, log)
    db = connect()
    new, closed = store(db, jobs, ok, errors, cfg)
    load_fits(db)
    db.close()
    log(f"\n{len(jobs)} early-career postings found: {new} new, {closed} closed since last run.")
    for src, err in errors.items():
        log(f"  FAILED {src}: {err}")
    return {"found": len(jobs), "new": new, "closed": closed, "errors": errors}
