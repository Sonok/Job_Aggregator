# Job_Aggregator

A local tier list of intern, new grad and program/competition postings for a
hand-picked set of quant, AI and tech companies.

- Pulls postings from each company's own job board (Greenhouse, Lever, Ashby,
  Workday, Workable, Rippling, Eightfold, SmartRecruiters, Avature, Oracle,
  Gem and others, plus readers for Google, Apple, Amazon, TikTok, Jane Street,
  D. E. Shaw and Atlassian) and from the community intern / new grad lists for
  companies whose careers site cannot be read directly.
- The dashboard's Companies view lists every tracked company, including those
  with nothing open, with how it is covered and a link to its careers page.
- Sorts companies into S/A/B/C/D tiers from ratings in `companies.toml`
  (prestige, growth / upside, resume value, pay, transferability, work-life balance).
- A `/rank-roles` Claude Code skill scores each posting for personal fit using
  your resume and `preferences.md`.

No dependencies beyond Python 3.11+.

```
python3 -m jobagg scrape     # fetch postings (about ten minutes)
python3 -m jobagg coverage   # how each company is covered, and which need a check by hand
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
