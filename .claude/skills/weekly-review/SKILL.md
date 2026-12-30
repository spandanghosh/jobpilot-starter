---
name: weekly-review
description: Review the jobpilot weekly pilot report (applications, CVs sent, outcomes) and recommend changes. Use when the user asks how the week went or shares the weekly CSV.
---
# Weekly pilot review

1. Run `python -m jobpilot weekly` (or read the latest weekly issue / `out/weekly/applications.csv`).
2. Summarise: applications per profile and country, CV angles used, jobs not applied by root cause,
   change vs the previous week. If the user filled the `outcome` column, compute response rate per
   profile, angle and country.
3. Recommend at most three concrete changes (e.g. raise min_score for a profile with no responses,
   reweight bullets that appear in CVs that got interviews, add answers for frequent missing-answer
   causes). Apply them on a branch only after the user agrees.
