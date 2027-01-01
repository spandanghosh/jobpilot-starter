# jobpilot

A personal job-search pipeline. Twice a day it pulls fresh postings from company job boards,
drops anything that doesn't fit (seniority, salary floor, visa rules, excluded employers),
scores the rest against a bank of **true** CV bullets, renders a tailored one-page CV for each
match, fills simple application forms, and at night gives you a digest plus cold-email drafts
to review and send yourself.

```
08:30 / 19:30  fetch ─► filter ─► score ─► tailor 1-page CV ─► apply (Tier A) / queue (Tier B)
22:00          digest + outreach drafts ─► you review, click submit, send emails
```

## Start here (about 15 minutes, no coding)

1. Click **Use this template → Create a new repository** (top right of this page). Choose
   **Private**, not public: your CV and contact details will live in it. Don't fork: a fork of a
   public repository is public.
2. In your new repository open **Actions**, enable workflows if asked, then
   **jobpilot-setup → Run workflow**. It creates your `me/` folder.
3. Set it up with Claude, whichever you use:
   - **Claude Code in VS Code (easiest):** clone your repository, open it in VS Code, start Claude
     Code and say **"set me up"**. It asks for your CV and the jobs you want, fills everything in,
     sets your time zone and runs a test.
   - **Claude chat app:** follow [SETUP.md → Using the Claude chat app](SETUP.md#using-the-claude-chat-app).
     Claude turns your CV into the files, and you paste them into GitHub's editor.
4. Test: **Actions → jobpilot-schedule → Run workflow → mode `dry-run`**. Nothing is submitted.
5. Make sure GitHub emails you: **github.com → Settings → Notifications → Issues** on. One email a
   day lists what it applied to (with the CV it used) and what needs you.

It never submits anything until **you** change `auto_submit` to `true` in `me/identity.yaml`.
**Updates arrive by themselves.** Every Monday your copy opens a pull request with the latest
improvements from the template. Read it, then click **Merge**. Your `me/` folder, your job searches
and your settings are never touched. If the pull request lists workflow files, copy those by hand
(GitHub doesn't let a workflow change workflow files). Want it sooner? **Actions → jobpilot-update
→ Run workflow**.

## How it is personalised (V1)

| What | Where | Edit it to |
|---|---|---|
| Your CV facts | `me/bank.yaml` | change what CVs can say (only true bullets) |
| You | `me/identity.yaml` | contact details, form answers, daily cap, auto-submit |
| Each job search | `me/profiles/<name>.md` | titles, cities, countries, salary floor, notes; as many files as you like |
| Your profession | `packs/<name>.yaml` | vocabulary and scoring (`software`, `healthcare`; copy one for others) |
| Job boards | `data/*_companies.yaml` | companies to poll; `data/inbox.jsonl` for jobs found elsewhere |

Profiles run in file order, share one fetch and one daily cap, and never apply to the same job twice.
A job one profile rejects stays open to the others. Encrypted secrets (`JOBPILOT_PROFILE_B64`,
`JOBPILOT_LOCAL_CONFIG_B64`) still work and take priority over `me/` files.

## What it will and won't do

| Will | Won't |
|---|---|
| Read public job-board APIs (Greenhouse, Lever, Ashby) | Log in to or scrape LinkedIn / Naukri |
| Fill Greenhouse / Lever / Ashby forms | Touch Workday or portal "Easy Apply" (queued for you) |
| Submit only if `auto_submit: true` and every required field has a configured answer | Guess answers, solve CAPTCHAs |
| Reorder / reword your own bullets (LLM output is fact-checked: no new numbers or tools) | Invent experience or metrics |
| Draft cold emails as `.eml` files | Send any email |

Tiers: **A** = fillable ATS form, **B** = you submit (portal or unanswered question),
**C** = top fit (90+), prioritised for a referral ask or cold email.

## Setup

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python -m playwright install chromium
python -m jobpilot doctor                               # self-check

cp config.local.example.yaml config.local.yaml          # your identity, answers, exclusions
cp profile/master_profile.example.yaml profile/master_profile.yaml   # your true bullets
python -m jobpilot validate-companies                   # check job-board slugs
python -m jobpilot run --dry-run                        # tailor CVs, don't open forms
```

Both personal files are gitignored. A test (`test_committed_files_have_no_personal_data`)
fails if personal values leak into committed files.

### Optional keys (environment variables, never in files)
- `ANTHROPIC_API_KEY`: reword bullets to mirror each JD's vocabulary, fact-guarded.
- `HUNTER_API_KEY`: find and verify work emails for outreach.

### Visa sponsor registers (optional, recommended)
Drop these CSVs in `data/sponsors/` (gitignored); the bot then skips UK/NL jobs at employers
that can't sponsor:
- UK: *Register of licensed sponsors: workers* (gov.uk) → `uk_register_of_licensed_sponsors.csv`
- Netherlands: IND *Public register regular labour and highly skilled migrants* → `nl_ind_recognised_sponsors.csv`

## Daily use

```bash
python -m jobpilot run                        # scheduled 08:30 and 19:30
python -m jobpilot digest --with-outreach     # scheduled 22:00, opens out/digest-<date>.html
python -m jobpilot review                     # opens queued forms prefilled; you press submit
python -m jobpilot mark <job_id> interview    # update status
python -m jobpilot export                     # out/tracker.csv
```

### Scheduling: hands-off in GitHub Actions (recommended)
`.github/workflows/schedule.yml` runs in GitHub's cloud, so your laptop can be off:
08:37 IST and 19:37 IST apply runs (up to `daily_application_cap`, default 25), 22:07 IST
digest + outreach drafts, posted as a GitHub issue so you get a notification.

1. Keep the repository **private** (the workflow refuses to run on a public repo, because the
   run artifacts contain your CVs and contact details).
2. Fill in real email/phone in `config.local.yaml` (auto-submit stays off while they are placeholders).
3. `gh auth login && ./scripts/set_github_secrets.sh <you>/jobpilot` uploads your two personal files as
   encrypted secrets. Optional secrets: `ANTHROPIC_API_KEY`, `HUNTER_API_KEY`. <!-- pragma: allowlist secret -->
4. Actions tab → jobpilot-schedule → Run workflow → mode `dry-run` to test once.

Tracker state carries between runs via the Actions cache; CVs, screenshots and email drafts
are attached to each run for 14 days.

### Scheduling on your own machine
- **macOS / Linux (cron):** see `scripts/crontab.txt`.
- **Windows:** `scripts/schedule_windows.ps1` registers three Task Scheduler jobs.
- Your machine must be awake at run time. Portal jobs (Indeed, LinkedIn, Naukri) can be added
  by appending JSON lines to `data/inbox.jsonl`; `docs/claude-scheduled-task.md` has a prompt for
  a Claude scheduled task that does this from your browser.

## Markets and visa floors (verify yearly, in `config.yaml`)
Germany (EU Blue Card, IT reduced threshold) → Netherlands (HSM) → Australia (482 Core Skills)
→ UK (Skilled Worker going rate) → Ireland, UAE, Singapore → US only when the JD mentions
sponsorship.

## Architecture

```
jobpilot/
  config.py     load + validate config/profile; defaults for optional keys; ConfigError for real problems
  http.py       get_json with retries (timeouts, resets, 429 + Retry-After, 5xx); fast fail on 4xx / bad JSON
  sources/      Greenhouse, Lever, Ashby, inbox; per-posting isolation; network circuit breaker
  filters.py    market, seniority, exclusions, salary floors, visa signals
  scorer.py     fit score + tier
  tailor.py     bullet selection, fact-guarded LLM rewording, one-page PDF (never saves 2 pages)
  apply/        Greenhouse/Lever/Ashby form filling, captcha / unanswered-question stops
  outreach.py   contacts + .eml drafts
  tracker.py    SQLite; corrupt DB moved aside and recreated; run history
  report.py     per-stage results + error locations -> run_report.json, step summary, nightly issue
  pipeline.py   stages fetch -> select -> tailor -> apply, each isolating its own failures
  cli.py        thin argument parsing
```

### Fallbacks (each has a test in `tests/test_resilience.py`)

| Failure | What happens |
|---|---|
| Board timeout / 429 / 5xx | retried with backoff (honours Retry-After), then reported |
| Board 404 / bad JSON / parser bug | that board skipped and reported; others continue |
| Network down | after 3 consecutive network failures remaining boards are skipped; inbox still processed |
| Malformed posting or inbox line | that item skipped and reported |
| Invalid company entry / unreadable company file | skipped / run continues on inbox |
| Missing optional config | default used, warning logged; invalid config stops with a message naming the key |
| Chromium missing | jobs kept as backlog for the next run |
| Browser crash mid-batch | relaunched once; then the job goes to your review queue |
| CV can't fit one page | job goes to review; a 2-page CV is never saved |
| Placeholder email/phone | auto-submit turned off for that run |
| Daily cap reached | remaining jobs kept as backlog, picked up first next run |
| Corrupt tracker database | moved aside (kept), fresh one created |
| Contact lookup fails | LinkedIn search links instead; API key never logged |
| Scheduled run fails | GitHub issue opened with the run report |

Exit codes: `0` ok, `1` finished with contained errors (shown as a warning), `2` fatal.
`python -m jobpilot doctor` checks config, profile, identity, database, browser and network.

## Development

```bash
pip install pytest ruff bandit pip-audit detect-secrets
pytest -q && ruff check jobpilot tests && bandit -q -r jobpilot && pip-audit -r requirements.txt
```
CI (`.github/workflows/ci.yml`) runs the same checks plus a secret scan on every push.

## Security notes
- Secrets only via environment variables; `.env*` is gitignored.
- SQL uses a fixed whitelist of parameterised queries.
- API keys are never logged (request errors are logged by type only).
- YAML is loaded with `safe_load`; HTML digest output is escaped.


## Optional: recruiter emails

Each night jobpilot can look up a published recruiter or recruiting address for jobs it applied to,
from free sources only (the posting, the company's own site, Wikidata, the company's GitHub page).
For more hits, add any of these free keys (no card) as repository secrets (**Settings → Secrets and
variables → Actions → New repository secret**): `HUNTER_API_KEY` (hunter.io), `SNOV_CLIENT_ID` +
`SNOV_CLIENT_SECRET` (snov.io), `TOMBA_KEY` + `TOMBA_SECRET` (tomba.io), `MAILBOXVALIDATOR_KEY`
(mailboxvalidator.com), `QEV_KEY` (quickemailverification.com). Missing keys are skipped. One free
account per service. Nothing is ever sent for you: drafts only.

## Optional: Claude scheduled tasks

GitHub can start scheduled runs hours late, and Greenhouse sometimes emails a security code that must
be typed into the form. With Claude scheduled tasks and a Gmail connection you can (1) start the runs
on time with a `workflow_dispatch` call and (2) relay the emailed code through the private issue
labelled `jobpilot-code` (the bot waits on the page for it). See `jobpilot/apply/code_relay.py`.
