"""Usage:
  python3 -m jobagg scrape                 fetch postings from every source
  python3 -m jobagg serve [port]           open the dashboard (default port 8765)
  python3 -m jobagg tiers                  print the company tier list
  python3 -m jobagg coverage               show how each company is covered, and which are not
  python3 -m jobagg unranked [N] [TIERS]   list up to N postings with no fit score, e.g. unranked 150 S,A
  python3 -m jobagg setfit FILE            save fit scores; one "id|fit 0-10|short reason" per line
  python3 -m jobagg enrich [N]             read posting descriptions: requirement lines + who is ruled out
  python3 -m jobagg export                 write docs/jobs.json for the public site
  python3 -m jobagg describe ID [ID...]    print the eligibility / requirement lines of postings
  python3 -m jobagg programs               list open program postings with their ids
"""
import sys

from . import enrich, scrape, server
from .config import Config


def tiers():
    cfg = Config()
    rows = []
    for name, c in cfg.companies.items():
        rows.append((cfg.tier(c), cfg.score(c, "us")[0] or 0, name, c.get("swe"),
                     "from swetierlist" if "p" not in c else "pinned" if c.get("tier") else ""))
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
        if r["elig"]:
            print(f"      CLOSED TO USER: {r['elig'][:160]}")
        for line in (r["req"] or "").split("\n")[:4]:
            if line:
                print(f"      > {line[:200]}")
        if r["req"] is None:
            print("      (description not read yet: run `python3 -m jobagg enrich` or `describe` on this id)")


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


ELIG = None


def describe(ids):
    """Print the sentences of each posting that talk about who can apply."""
    import re
    from . import sources
    rx = re.compile(
        r"graduat|class of|freshm|sophomore|first[- ]year|second[- ]year|\bjunior\b|\bsenior\b|penultimate|final[- ]year"
        r"|20(26|27|28|29|30)|ph\.?d|master|undergrad|bachelor|eligib|enrolled|pursuing|degree|high school"
        r"|authoriz|sponsor|deadline|apply by|applications (close|open)", re.I)
    db = scrape.connect()
    for i in ids:
        r = db.execute("SELECT rowid, * FROM jobs WHERE rowid=?", (i,)).fetchone()
        if not r:
            print(f"## {i}: no such posting"); continue
        print(f"## {r['rowid']} | {r['company']} | {r['title']} | {r['location'][:50]}")
        try:
            text = sources.describe(r["source"], r["url"])
        except Exception as e:
            print(f"   (could not fetch description: {type(e).__name__}: {e})"); continue
        seen, shown = set(), 0
        for s in re.split(r"(?<=[.!?])\s+|\n+", text):
            s = s.strip()
            if 20 < len(s) < 400 and rx.search(s) and s not in seen:
                seen.add(s); shown += 1
                print("   -", s[:300])
                if shown >= 9: break
        if not shown:
            print("   (no eligibility wording found; description length", len(text), ")")


def programs():
    db = scrape.connect()
    for r in db.execute("SELECT rowid, * FROM jobs WHERE active=1 AND level='program' AND source!='curated' ORDER BY company"):
        print(f"{r['rowid']} | {r['company']} | {r['title']} | {r['location'][:40]} | fit={r['fit']}")


def coverage():
    """How each company's postings are obtained, and how many are open."""
    cfg = Config()
    db = scrape.connect()
    counts, via_list = {}, {}
    for r in db.execute("SELECT company, source, COUNT(*) n FROM jobs WHERE active=1 AND source!='curated' GROUP BY 1,2"):
        counts[r["company"]] = counts.get(r["company"], 0) + r["n"]
        if r["source"].startswith("community"):
            via_list[r["company"]] = via_list.get(r["company"], 0) + r["n"]
    last = db.execute("SELECT v FROM meta WHERE k='last_run'").fetchone()
    failed = set()
    if last:
        import json
        failed = {k.split(" (")[0] for k in json.loads(last["v"]).get("errors", {})}
    groups = {"board": [], "board_failed": [], "lists": [], "closed": [], "none": []}
    for name, c in cfg.companies.items():
        if name in failed:
            groups["board_failed"].append(name)
        elif c.get("src"):
            groups["board"].append(name)
        elif c.get("hiring") == "none":
            groups["closed"].append(name)
        elif via_list.get(name):
            groups["lists"].append(name)
        else:
            groups["none"].append(name)
    total = len(cfg.companies)
    order = {t: i for i, (t, _) in enumerate(cfg.tiers)}

    def show(names):
        for name in sorted(names, key=lambda n: (order.get(cfg.tier(cfg.companies[n]), 9), cfg.companies[n].get("swe") or 9999)):
            c = cfg.companies[name]
            print(f"      {cfg.tier(c)}  #{c.get('swe') or '-':<5} {name:30s} {c.get('url', '')}")

    print(f"{total} companies tracked; {sum(1 for n in cfg.companies if counts.get(n))} have an open early-career posting.")
    print(f"  {len(groups['board'])} read directly from their own job board")
    print(f"  {len(groups['board_failed'])} have a board that failed on the last run: {', '.join(groups['board_failed']) or '-'}")
    print(f"  {len(groups['lists'])} have a careers site that cannot be read directly; found through the community lists")
    print(f"  {len(groups['none'])} have a careers site that cannot be read directly and nothing on the lists right now (check by hand):")
    show(groups["none"])
    print(f"  {len(groups['closed'])} have no public listings at all (applications by email, or no careers page):")
    show(groups["closed"])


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
    elif cmd == "describe":
        describe([int(a) for a in sys.argv[2:] if a.isdigit()])
    elif cmd == "programs":
        programs()
    elif cmd == "coverage":
        coverage()
    elif cmd == "enrich":
        enrich.run(int(sys.argv[2]) if len(sys.argv) > 2 and sys.argv[2].isdigit() else None)
    elif cmd == "export":
        server.export()
    elif cmd == "setfit" and len(sys.argv) > 2:
        setfit(sys.argv[2])
    else:
        print(__doc__)


main()
