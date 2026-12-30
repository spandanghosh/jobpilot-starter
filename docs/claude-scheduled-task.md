# Claude scheduled task: portal jobs into the inbox

Job portals (Indeed, LinkedIn, Naukri, Instahyre) have no public API, so jobpilot doesn't
touch them. A Claude scheduled task can read them on your behalf (Indeed connector, or your
own Chrome, read-only) and append matches to `data/inbox.jsonl`; the next `jobpilot run`
picks them up and tailors CVs. Applying to these stays manual (Tier B).

Suggested schedule: 08:15 and 19:15 IST, just before the jobpilot runs.

Prompt (fill in from your profiles in me/profiles/):

> Search for jobs posted in the last 24 hours matching the titles, cities and countries in my
> jobpilot profiles (me/profiles/*.md, active ones only). Skip titles listed under titles_exclude,
> postings asking for more than max_years_required, and companies under exclusions. Use the Indeed
> connector first; read LinkedIn in my browser only if it is open, read-only, never clicking Apply.
> For each match write one JSON line with company, title, url, location, description (full text)
> and source, append the lines to data/inbox.jsonl in my jobpilot repository, and report how many
> you added.
