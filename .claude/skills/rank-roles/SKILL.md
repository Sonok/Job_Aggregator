---
name: rank-roles
description: Score open job postings in this aggregator for personal fit (0-10 with a one-line reason) using the user's resume and preferences.md, and save the scores so the dashboard orders roles by tier and fit. Use when the user asks to rank, re-rank, score, or prioritise postings, asks "what should I apply to", or after a scrape brings in new postings. Optional arguments: tiers to limit to (e.g. "S,A") and/or a maximum number of postings.
---

# Rank roles for fit

The dashboard already sorts postings into S/A/B/C/D tiers from company ratings in
`companies.toml`. This skill adds the second half: how well each individual
posting fits the user. Company quality is not your job here; do not raise a fit
score because the company is prestigious.

## Steps

1. Read `preferences.md` in the project root. It holds the user's situation,
   priorities and the fit scale. It is the source of truth; if it conflicts with
   anything below, follow it.
2. Read the resume PDF in the project root (the newest `*Resume*.pdf`) for
   details preferences.md does not cover. If there is none, rely on
   preferences.md and say so in your summary.
3. Read the postings first. Never score from a title alone.

   ```
   python3 -m jobagg enrich
   ```

   This opens every posting that has not been read yet and stores the lines
   about graduation dates, class standing, degree level, experience, work
   authorization and deadlines. It also marks postings whose stated graduation
   window or class year excludes the user (`CLOSED TO USER` in the listing
   below); those need no fit score.
4. List postings that have no fit score yet:

   ```
   python3 -m jobagg unranked 150 S,A
   ```

   The number is the batch size and the tier list is optional (omit it for every
   tier). Rows come back best-company-first as
   `id | tier | company | type | field | title | location`, each followed by
   the requirement lines read from the posting (`>` lines). Base the score on
   those lines. If a row says its description has not been read, run
   `python3 -m jobagg describe <id>` and read it before scoring.
   If the user passed arguments, use them. Otherwise work down the tiers: S and A
   first, then B, then C and D.
5. Score every row 0-10 using the scale in preferences.md. Judge from the title,
   type, field and location. Things to read out of a title:
   - season or year ("Summer 2027", "Fall 2026", "2026 start"),
   - degree level ("PhD", "MBA", "MS/PhD", "undergraduate"),
   - the actual work (C++ / low latency / infrastructure / frontend / research),
   - whether it is a real opening or a talent-community / interest form.
   When a title is ambiguous and the role is at an S or A tier company, you may
   open the posting URL to check requirements; look the URL up with
   `sqlite3 jobs.db "select url from jobs where rowid=<id>"`. Do not do this for
   every row.
6. **Check eligibility before scoring programs.** Titles do not say who may
   apply. For every posting of type `program` (list them with
   `python3 -m jobagg programs`), and for any posting whose title names a class
   year or cohort, read the real requirements:

   ```
   python3 -m jobagg describe <id> [<id> ...]
   ```

   It prints the lines of the posting that mention graduation dates, class
   standing, degree level, work authorization and deadlines. Compare them with
   the "Eligibility facts" in preferences.md. If the user cannot apply, give fit
   `0` and start the reason with `Not eligible:` followed by the rule, for
   example `Not eligible: requires graduation Dec 2028 to June 2029`. If they
   can, say so and put any deadline in the reason, for example
   `Eligible. Project due Jan 22 2027, event Feb 18-19 Chicago`. Competitions,
   datathons and trading challenges that are open to the user and lead to
   interviews are high value: score them 8-10.
7. Write the scores to a file in the session scratchpad, one per line:

   ```
   <id>|<fit>|<reason, 12 words or fewer>
   ```

   **Long shots.** When a role is aimed at a different profile than the user's
   (PhD-targeted research, hardware / FPGA, anything preferences.md lists as a
   long shot), start the reason with `Long shot:`. The dashboard shows those in
   their own section. Score them by how attractive the role would be if it
   worked out, not by the odds.

   The reason says what drove the score in plain words, for example
   `Summer 2027 C++ low-latency intern, matches systems background` or
   `PhD-only research role`. Then save them:

   ```
   python3 -m jobagg setfit <path to the file>
   ```

8. Repeat steps 4-7 until the requested tiers have no unranked postings, or
   the user's limit is reached. `setfit` prints how many remain.
9. Finish with a short summary: how many were scored, the ten best fits (company,
   title, fit, reason), and anything surprising, such as a top-tier company with
   only PhD roles open. Remind the user that the dashboard picks the scores up on
   reload.

## Updating the profile

If the user asks to be quizzed, or their answers to "what should I apply to"
show the profile is stale, ask a few multiple-choice questions about which role
types they want most, what work they enjoy, employer type, and long shots, then
rewrite the "Role profile" section of preferences.md with the answers and the
date. Offer a full re-rank afterwards.

## Rules

- Hide only what is clearly closed. If eligibility is uncertain (conflicting
  sources, a graduation window that nearly fits, rules that could not be read),
  keep the posting visible: give it a normal fit score and say what to check in
  the reason. Use `Not eligible:` and scores of 0-1 only when the posting's own
  text plainly excludes the user. The user makes the call on unclear ones.

- Never change a posting's `status`; saved / applied / hidden belong to the user.
- Never edit `companies.toml` ratings as part of ranking. If a company's tier
  looks wrong to you, say so in the summary and let the user decide.
- Score every row you were given, including bad fits. A low score with a reason
  is what lets the dashboard hide it.
- To re-score postings that already have a score (for example after
  preferences.md changes), clear them first with
  `sqlite3 jobs.db "update jobs set fit=null, fit_note=null"` only when the user
  asks for a full re-rank.
