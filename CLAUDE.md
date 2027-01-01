# jobpilot: instructions for Claude

jobpilot finds jobs on public company job boards, scores them against a bank of the user's TRUE CV
bullets, renders a tailored one-page CV per job, optionally fills simple application forms, and
emails reports via GitHub issues. It runs on GitHub Actions in the user's private repository.

## Where things live
- `me/bank.yaml`: the knowledge bank (CV facts). The only source of CV content. Never invent.
- `me/identity.yaml`: contact details, form answers, global exclusions, daily cap, auto_submit.
- `me/profiles/<name>.md`: one job search per file (YAML header + plain-language notes).
- `packs/<name>.yaml`: profession vocabulary and scoring rules (software, healthcare, ...).
- `data/*_companies.yaml`: job boards to poll; `data/inbox.jsonl`: jobs added by hand.
- Engine code: `jobpilot/`. Tests: `tests/`. Do not put personal data in engine code or tests.

## Rules
1. Truth: bank bullets must come from the user's CV or the user's own words. Never add numbers,
   tools, employers or titles that aren't in the source. Run `python -m jobpilot bank-check --cv <cv.txt>`.
2. Privacy: the repository must stay private. Never print phone numbers or emails in chat summaries.
3. Legal answers (sponsorship, work authorisation, citizenship, criminal record, EEO) are never
   added to `answers:`; the engine handles them by country or leaves them to the user.
4. Before committing: `pytest -q`, `ruff check jobpilot tests`, `bandit -q -r jobpilot`. Use a branch
   and keep `main` green.
5. auto_submit starts false. Only the user turns it on.

## Common requests -> skills
- "find me <role> jobs in <place>" / "add a profile" -> `.claude/skills/new-profile`
- "import my CV" / "update my bank from this CV" -> `.claude/skills/import-cv`
- "run it now" / "test my profile" -> `.claude/skills/run-search`
- "how did this week go" -> `.claude/skills/weekly-review`
- "answer the questions" / "answer everything" -> `.claude/skills/answer-questions`

## Useful commands
`python -m jobpilot profiles` (validate profiles) · `python -m jobpilot run --dry-run [--profile NAME]`
· `python -m jobpilot weekly` · `python -m jobpilot doctor` · `python -m jobpilot validate-companies`
