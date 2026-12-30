---
name: setup
description: First-time setup of a new jobpilot copy for its owner, start to finish. Use when the user says "set me up", "set up jobpilot", "get started" or has just created their repository from the template.
---
# Set me up

Goal: from a fresh copy of the template to a passing dry run, explained in plain words. The user is
probably not technical: one step at a time, say what you are doing and why, and ask only for things
only they know. Follow CLAUDE.md (truth rule, privacy, legal answers, auto_submit stays false).

1. **Private first.** Run `git remote get-url origin`, then ask the user to confirm the repository is
   Private on GitHub (Settings > General > Danger Zone shows "Change to public" when it is private).
   Do not continue on a public repository: their CV and contact details will live in it.
2. **Can I run things here?** Check `python3 --version` (3.11+). If Python is available, run
   `pip install -r requirements.txt` and `python -m playwright install chromium` (tell them this takes
   a few minutes). If Python is missing or installs fail, say so in one line and continue in
   **GitHub-only mode**: you still edit the files here and commit/push them, and every test runs on
   GitHub (Actions > jobpilot-schedule > Run workflow > mode dry-run).
3. **Folders.** If `me/` does not exist, copy `examples/me/` to `me/` (or tell them to run
   Actions > jobpilot-setup once). Never overwrite files that already exist.
4. **Their CV.** Ask them to attach or paste their CV. Run the `import-cv` skill. Show the bullets
   and get their OK on anything reworded.
5. **Contact details and answers.** Fill `me/identity.yaml`: name, email, phone, LinkedIn, GitHub,
   location, notice period, years of experience, expected salary in their currency, willing to
   relocate. Ask for each missing item in one short list. Never add sponsorship, work authorisation,
   citizenship, criminal record or equal-opportunity answers (CLAUDE.md rule 3). Leave
   `apply.auto_submit: false`; explain that the bot fills applications and they turn submitting on
   later, themselves, once they trust it.
6. **The jobs they want.** Ask "What jobs, where, and what is your minimum pay?" and run the
   `new-profile` skill. Delete the example profiles they don't want (keep at least one).
7. **Time zone.** Ask their city. Set `JOBPILOT_TZ` at the top of `.github/workflows/schedule.yml`
   to its IANA name (e.g. Europe/Berlin). The crons in that file are UTC and were written for India
   (08:37 and 19:37 runs, 22:07 digest, Sunday 21:07 weekly, check-ins 24 min after each run). Rewrite
   every cron so the same local times happen in their zone, and update the matching `case` lines in
   the "Decide what to run" step (they compare the exact cron strings) and the `SCHEDULE` checks in
   the "Install Chromium" step. Avoid minute 0 and 30. Show them the new local times.
8. **Notifications.** Ask them to open github.com > Settings > Notifications and make sure
   "Issues" email notifications are on for repositories they own: that is how the reports reach them.
9. **Commit and push** on a branch, open a pull request if `main` is protected, otherwise push to
   `main` (it is their own repository). If Python works locally, first run `python -m jobpilot profiles`
   and `python -m pytest -q`.
10. **Dry run.** Locally: `python -m jobpilot run --dry-run`, then explain the results in plain words
    (how many jobs matched and why others didn't). In GitHub-only mode: ask them to run
    Actions > jobpilot-schedule > Run workflow > mode dry-run and paste or describe the result.
11. **What's next**, in 3 lines: the bot runs twice a day by itself; one email a day lists what it
    applied to (with the CV used) and what needs them; to let it submit on its own, they change
    `auto_submit` to true in `me/identity.yaml` when they are ready.

Optional extras (only if they ask): free recruiter-lookup keys (see README "Optional: recruiter
emails"), the security-code relay and on-time starts (README "Optional: Claude scheduled tasks").
