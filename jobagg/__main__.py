"""Usage:
  python3 -m jobagg scrape                 fetch postings from every source
  python3 -m jobagg serve [port]           open the dashboard (default port 8765)
  python3 -m jobagg tiers                  print the company tier list
  python3 -m jobagg unranked [N] [TIERS]   list up to N postings with no fit score, e.g. unranked 150 S,A
  python3 -m jobagg setfit FILE            save fit scores; one "id|fit 0-10|short reason" per line
  python3 -m jobagg export                 write docs/jobs.json for the public site
"""
import sys

from . import scrape, server
from .config import Config


def tiers():
    cfg = Config()
    rows = []
    for name, c in cfg.companies.items():
        rows.append((cfg.tier(c), cfg.company_score(c), name, c.get("swe"), "pinned" if c.get("tier") else ""))
    for tier, score, name, swe, pinned in sorted(rows, key=lambda r: (r[0], -r[1])):
        print(f"{tier}  {score:5.1f}  {name:34s} swetierlist #{swe or '—':<5} {pinned}")


def unranked(limit=150, tiers_wanted=None):
    cfg = Config()
    db = scrape.connect()
    order = {t: i for i, (t, _) in enumerate(cfg.tiers)}
    rows = []
    for r in db.execute("SELECT rowid, * FROM jobs WHERE active=1 AND fit IS NULL AND status!='hidden' AND source!='curated'"):
        c = cfg.companies.get(r["company"])
        tier = cfg.tier(c)
        region = cfg.region(r["location"])
        if not c or region == "intl" or (tiers_wanted and tier not in tiers_wanted):
            continue
        rows.append((order[tier], -cfg.score(c, region)[0], r, tier))
    rows.sort(key=lambda x: x[:2])
    print(f"# {len(rows)} postings without a fit score; showing {min(limit, len(rows))}")
    print("# id | tier | company | type | field | title | location")
    for _, _, r, tier in rows[:limit]:
        print(f"{r['rowid']} | {tier} | {r['company']} | {r['level']} | {r['role']} | {r['title']} | {r['location'][:60]}")


def setfit(path):
    db = scrape.connect()
    saved = skipped = 0
    for line in open(path, encoding="utf-8"):
        parts = [p.strip() for p in line.split("|", 2)]
        if len(parts) < 2 or not parts[0].isdigit():
            continue
        try:
            fit = max(0.0, min(10.0, float(parts[1])))
        except ValueError:
            skipped += 1
            continue
        cur = db.execute("UPDATE jobs SET fit=?, fit_note=? WHERE rowid=?",
                         (fit, parts[2] if len(parts) > 2 else "", int(parts[0])))
        saved += cur.rowcount
        skipped += 1 - cur.rowcount
    db.commit()
    scrape.save_fits(db)
    left = db.execute("SELECT COUNT(*) FROM jobs WHERE active=1 AND fit IS NULL AND source!='curated'").fetchone()[0]
    print(f"Saved {saved} fit scores, skipped {skipped}. {left} open postings still have no fit score.")


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "serve"
    if cmd == "scrape":
        scrape.run()
    elif cmd == "serve":
        server.serve(int(sys.argv[2]) if len(sys.argv) > 2 else 8765)
    elif cmd == "tiers":
        tiers()
    elif cmd == "unranked":
        args = sys.argv[2:]
        limit = int(args[0]) if args and args[0].isdigit() else 150
        wanted = next((a.upper().split(",") for a in args if not a.isdigit()), None)
        unranked(limit, wanted)
    elif cmd == "export":
        server.export()
    elif cmd == "setfit" and len(sys.argv) > 2:
        setfit(sys.argv[2])
    else:
        print(__doc__)


main()
