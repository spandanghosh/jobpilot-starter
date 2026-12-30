---
name: new-profile
description: Create or edit a jobpilot job-search profile (me/profiles/<name>.md) from a plain request like "find me product manager jobs in Berlin". Use when the user describes jobs they want.
---
# New or changed job-search profile

1. Read `me/bank.yaml` (what the user has done), `me/identity.yaml`, existing `me/profiles/*.md`, and
   `python -m jobpilot profiles`. Pick the pack from `packs/` that matches the profession; if none
   fits, copy the closest pack to `packs/<profession>.yaml` and adapt `synonyms`, `off_profile`,
   `title_boosts`, `angles`, `skill_labels`, `skill_order` from the user's own bank tags.
2. Write `me/profiles/<short-name>.md`:
   - `titles_include`: 4-10 real job-title phrases for the role (lowercase), `titles_exclude`: levels
     or specialisms to avoid.
   - `max_years_required`: the user's years + 2.
   - `home`: country, cities (lowercase, include `remote` if wanted), salary floor if they gave one
     (`min_ctc_lpa` for India, else `min_salary: {currency, annual}`).
   - `markets`: only countries the user asked for; set `only_if_mentions_sponsorship: true` where a visa
     is hard to get.
   - `daily_cap`: small to start (5-10). Leave `auto_submit` out (global setting, default false).
   - Notes section: the request in the user's words.
3. Check the job sources: if `companies` points to a list with few relevant employers, add boards
   (Greenhouse / Lever / Ashby slugs) and run `python -m jobpilot validate-companies`; otherwise tell
   the user these jobs will mostly come through `data/inbox.jsonl`.
4. Validate: `python -m jobpilot profiles` must print the profile with no WARN lines you can fix, then
   `python -m jobpilot run --dry-run --profile <name>` and report how many jobs matched and the top 5.
5. Commit on a branch with a clear message; open a PR or merge per the user's preference.
