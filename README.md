# Job_Aggregator

A local tier list of intern, new grad and program/competition postings for a
hand-picked set of quant, AI and tech companies.

- Pulls postings from each company's job board (Greenhouse, Lever, Ashby,
  Workday, Workable, Rippling, Eightfold, amazon.jobs) and from the community
  intern / new grad lists for companies with custom career sites.
- Sorts companies into S/A/B/C/D tiers from ratings in `companies.toml`
  (earning trajectory, prestige, resume value, pay, transferability, work-life balance).
- A `/rank-roles` Claude Code skill scores each posting for personal fit using
  your resume and `preferences.md`.

No dependencies beyond Python 3.11+.

```
python3 -m jobagg scrape     # fetch postings (about a minute)
python3 -m jobagg serve      # dashboard at http://127.0.0.1:8765
python3 -m jobagg tiers      # print the company tier list
```

## Files

| File | What it is |
| --- | --- |
| `companies.toml` | Companies, their ratings, weights, tier cut-offs and job-board sources. Edit to add, cut or re-rate. |
| `events.toml` | Programs, fellowships and competitions that are not on a job board. |
| `preferences.md` | Your situation and fit scale (not committed; copy `preferences.example.md`). |
| `.claude/skills/rank-roles` | The fit-ranking skill. |
| `jobs.db` | Local SQLite database of postings and your saved/applied/hidden marks (not committed). |
