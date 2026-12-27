"""Local dashboard: serves web/index.html and a small JSON API on 127.0.0.1."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import scrape
from .config import ROOT, Config

STATUSES = {"", "saved", "applied", "hidden"}
_refresh = {"running": False, "log": []}
_lock = threading.Lock()


def _sync_events(db, cfg):
    """Mirror events.toml into the jobs table as curated 'program' rows."""
    now = int(time.time())
    keys = []
    for e in cfg.events:
        key = "curated:" + scrape.url_key(e["url"]) + "|" + e["name"]
        keys.append(key)
        db.execute(
            "INSERT INTO jobs (key, company, title, url, location, level, role, source, first_seen, last_seen,"
            " fit, fit_note, elig)"
            " VALUES (?,?,?,?,?,'program',?,'curated',?,?,?,'',?)"
            " ON CONFLICT(key) DO UPDATE SET company=excluded.company, title=excluded.title, url=excluded.url,"
            " location=excluded.location, role=excluded.role, last_seen=excluded.last_seen, active=1,"
            " fit=excluded.fit, fit_note='', elig=excluded.elig",
            (key, e["host"], e["name"], e["url"], e.get("when", ""), e.get("role", "quant"), now, now,
             e.get("fit"), e.get("closed", "")),
        )
    marks = ",".join("?" * len(keys)) or "''"
    db.execute(f"UPDATE jobs SET active=0 WHERE source='curated' AND key NOT IN ({marks})", keys)
    db.commit()


def payload():
    cfg = Config()
    db = scrape.connect()
    _sync_events(db, cfg)
    event_ratings = {e["host"]: e for e in cfg.events}
    event_notes = {e["name"]: e.get("note", "") for e in cfg.events}
    since = db.execute("SELECT v FROM meta WHERE k='since'").fetchone()
    since = int(since["v"]) if since else None
    jobs = []
    for row in db.execute("SELECT * FROM jobs WHERE active=1"):
        j = dict(row)
        # When the posting went up, as well as it is known. A board's own date wins unless the posting was
        # seen before it (the board bumped the date). With no date from the board, the day it first appeared
        # counts, except for postings already there when tracking began: their age is unknown (None).
        if j["source"] == "curated":
            j["dated"] = None
        elif j["posted_at"]:
            j["dated"] = min(j["posted_at"], j["first_seen"])
        else:
            j["dated"] = j["first_seen"] if since and j["first_seen"] > since + 86400 else None
        company = cfg.companies.get(j["company"])
        ratings = company or event_ratings.get(j["company"])
        j["region"] = cfg.region(j["location"]) if j["source"] != "curated" else "us"
        j["score"], j["tier"] = cfg.score(ratings, j["region"])
        j["sector"] = (company or {}).get("sector", "quant" if j["source"] == "curated" else "")
        j["swe"] = (company or {}).get("swe")
        j["ratings"] = {k: ratings.get(k) for k in ("e", "p", "r", "pay", "t", "w")} if ratings and "p" in ratings else None
        if j["source"] == "curated":
            j["note"] = event_notes.get(j["title"], "")
        jobs.append(j)
    last = db.execute("SELECT v FROM meta WHERE k='last_run'").fetchone()
    db.close()
    covered = {name: bool(c.get("src")) for name, c in cfg.companies.items()}
    # Every tracked company, with or without an open posting, for the Companies view.
    company_list = [{
        "name": name, "tier": cfg.tier(c), "swe": c.get("swe"), "sector": c.get("sector", ""),
        "how": "board" if c.get("src") else "none" if c.get("hiring") == "none" else "lists",
        "url": c.get("url", ""),
    } for name, c in cfg.companies.items()]
    tier_of = {name: cfg.tier(c) for name, c in cfg.companies.items()}
    return {
        "jobs": jobs,
        "last_run": json.loads(last["v"]) if last else None,
        "since": since,
        "weights": cfg.weights,
        "companies": covered,
        "companyList": company_list,
        "tierOf": tier_of,
        "refreshing": _refresh["running"],
    }


def export():
    """Write the public snapshot the static site reads (no personal marks)."""
    data = payload()
    for j in data["jobs"]:
        j["status"] = ""
    data["refreshing"] = False
    out = ROOT / "docs" / "jobs.json"
    out.write_text(json.dumps(data, separators=(",", ":")))
    print(f"Wrote {out} ({len(data['jobs'])} postings)")


def _run_refresh():
    try:
        _refresh["log"] = []
        scrape.run(log=_refresh["log"].append)
    except Exception as e:
        _refresh["log"].append(f"Refresh failed: {e}")
    finally:
        _refresh["running"] = False


class Handler(BaseHTTPRequestHandler):
    def _json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/":
            body = (ROOT / "docs" / "index.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif path == "/api/jobs":
            self._json(payload())
        elif path == "/api/refresh":
            self._json({"running": _refresh["running"], "log": _refresh["log"][-8:]})
        else:
            self._json({"error": "not found"}, 404)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        try:
            data = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            return self._json({"error": "bad json"}, 400)
        if self.path == "/api/status":
            if data.get("status") not in STATUSES or not data.get("key"):
                return self._json({"error": "bad status"}, 400)
            db = scrape.connect()
            db.execute("UPDATE jobs SET status=? WHERE key=?", (data["status"], data["key"]))
            db.commit()
            db.close()
            self._json({"ok": True})
        elif self.path == "/api/refresh":
            with _lock:
                if not _refresh["running"]:
                    _refresh["running"] = True
                    threading.Thread(target=_run_refresh, daemon=True).start()
            self._json({"running": True})
        else:
            self._json({"error": "not found"}, 404)

    def log_message(self, *args):
        pass


def serve(port=8765):
    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"Job aggregator running at http://127.0.0.1:{port}  (Ctrl+C to stop)")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
