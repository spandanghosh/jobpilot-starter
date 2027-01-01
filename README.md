# jobpilot

A personal job-search pipeline. Twice a day it pulls fresh postings from company job boards,
drops anything that doesn't fit (seniority, salary floor, visa rules, excluded employers),
scores the rest against a bank of **true** CV bullets, renders a tailored one-page CV for each
match, fills simple application forms, and at night gives you a digest plus cold-email drafts
to review and send yourself.

## Start here (about 10 minutes, no coding, nothing to install)

1. **Make your own private copy.** Click **Use this template → Create a new repository** (top right),
   choose **Private**, then **Create repository**. Don't fork: a fork of a public repository is public.
2. **Two settings, one time.** In your copy: **Settings → Actions → General → Workflow permissions**,
   tick **Allow GitHub Actions to create and approve pull requests**, **Save** (so updates can reach
   you). Then github.com → your photo → **Settings → Notifications**: tick **Email** for
   *Participating, @mentions and custom*.
3. **Fill in one form, in your copy.** In your new repository open **Issues → New issue → 1. Set me
   up**. Paste your CV, pick your city and the jobs you want, and click **Create**. jobpilot saves it
   to your private files, removes it from the page, replies with what it did, and starts a test run.
   (Never fill the form on the public template page itself: only in your private copy.)
   About 10 minutes later you get the first email with the jobs it found. No email after 30
   minutes? Check spam for mail from GitHub notifications, or open your copy's **Issues** tab.

That's it. Every day an email lists what it found and what needs you, each job with its link and
your tailored CV. It only **prepares** applications: you press Submit yourself, until you choose
**Issues → New issue → 5. Let the bot submit**.

**Everything else is a form too** (Issues → New issue): *Answer a question* (the email links to it
with the question filled in), *Change my job search*, *Pause or resume*, *Let the bot submit*,
*Add a job I found*.
Legal questions (visa, sponsorship, work permission, citizenship) are never saved: jobpilot
answers those by country rules, or you do on the employer's form.

**Security codes.** Some employers email a code after you apply. jobpilot @mentions you: reply to
that GitHub email with just the code, within 10 minutes.

**Updates arrive by themselves.** Every Monday your copy opens a pull request with the latest
improvements. Read it, then click **Merge**. Your files in `me/` are never touched. If it lists
workflow files, copy those by hand (GitHub doesn't let a workflow change workflow files).

Your copy must be under your own GitHub account (not an organisation): jobpilot only reads forms and
security codes from the repository's owner.

**Using Claude?** You can skip the form: open your copy in VS Code with Claude Code and say
**"set me up"**, or follow [SETUP.md → Using the Claude chat app](SETUP.md#using-the-claude-chat-app).

<details><summary>For developers</summary>

```
morning and evening  fetch ─► filter ─► score ─► tailor 1-page CV ─► apply (Tier A) / queue (Tier B)
late evening         daily email + outreach drafts ─► you review, click submit, send emails
```

</details>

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
a morning run (08-11 your time) and an evening run (20-23), then the daily email (23-02) with
outreach drafts, posted as a GitHub issue so you get a notification. Your time zone comes from the
city in the setup form (`timezone:` in `me/identity.yaml`); no workflow editing.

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
