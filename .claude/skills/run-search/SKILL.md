---
name: run-search
description: Run or test jobpilot now (dry run or real run) and explain the results. Use when the user says "run it", "test my profile" or asks why few jobs matched.
---
# Run a search now

1. `python -m jobpilot doctor` and `python -m jobpilot profiles`; fix configuration problems first.
2. Locally: `python -m jobpilot run --dry-run [--profile NAME]` (never submits). On GitHub: trigger the
   `jobpilot-schedule` workflow with mode `dry-run` (or `run` only if the user asks for a real run).
3. Read `out/run_report.json` / the run log: matches per profile, picked jobs with scores, and every
   error with its file:line. Explain in plain words: what matched, what was filtered and why (the
   `note` column in `out/tracker.csv`), and any root causes from the run update.
4. If too few matches: widen `titles_include`, raise `max_years_required`, add cities or markets, or add
   job boards; if too many weak ones: raise `min_score`. Propose the change, apply it on a branch.
