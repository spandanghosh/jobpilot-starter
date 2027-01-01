---
name: answer-questions
description: Answer the application questions a jobpilot run left for the user ("needs your answer") and save them to me/identity.yaml so the bot fills them next time. Use when the user says "answer the questions", "answer everything" or "answer them yourself" after a run report.
---
# Answer the open application questions

The user has asked Claude to answer these itself instead of asking them one by one. Answer every
question that the user's own facts can answer truthfully. Save each answer as a rule the bot uses
on its next run.

## 1. Collect the questions
- Find the newest finished run: `gh api "repos/<owner>/<repo>/actions/workflows/schedule.yml/runs?per_page=5"` (owner and repo from `git remote get-url origin`).
- Download its log (`.../actions/runs/<id>/logs`, unzip into a new empty folder) and
  `grep -rh "outcome needs_review: needs your answer:"`. Split each line on ` | ` and drop the prefixes
  `no rule for:`, `only you can answer:`, `salary: only you can answer:`, `no CV bullet about <x>:`.
- Log lines are cut off at about 400 characters. Match on the part you can see and never guess the rest.

## 2. Check what is already answered
- `git fetch origin main` and branch from `FETCH_HEAD`. Forms save answers to main all day, so a
  stale checkout hides answers the user has already given.
- Test each question against `questions:` in `me/identity.yaml` (the test in step 4). Skip the ones
  that already match.

## 3. Answer from the user's own facts only
Sources, in this order: the user's saved answers in `me/identity.yaml`, the notes in
`me/profiles/*.md`, `me/bank.yaml` if present (it is often in the `JOBPILOT_PROFILE_B64` secret and
can't be read here), and what the user says in this chat.
- **Facts** (pay, years, stack, location): reuse the user's exact figures and wording. If two sources
  disagree, use the user's most recent form answer and mention the difference.
- **Willingness yes/no** (pace, time-zone overlap, on-call): answer `Yes` when the profile supports it.
  Work out the overlap from the user's home time zone. For a city other than home, follow the
  user's wording: "I'm based in <home city> and open to discussing relocation for the right role."
- **Consents** (share my CV with partners, data processing): answer `Yes`. The user said to answer
  everything. For checkboxes give a list: `['Yes', 'I agree', 'Agree', 'I consent', 'Accept']`.
- **Essays**: build them only from the facts above and keep them short. When the user lacks what is
  asked (for example "a tool you built in Go or Ruby" with no Go or Ruby in the CV), say so honestly
  and name what they have. Never invent a project, number, tool, employer or title (CLAUDE.md rule 1).

## Never answer (tell the user why in one line)
- Sponsorship, right to work, work-permit status, citizenship, criminal record, EEO (CLAUDE.md rule 3).
- An attestation the bot would break by applying. Twilio's Candidate AI Responsible Use Policy bans
  "third-party agents" and pasting AI-generated answers, so ticking its box would be false. Apply there
  by hand. Read any new policy before ticking an "I affirm" box.
- A choice question whose options you can't see (`no matching option`, "tick all that apply" on
  location). ATS pages and APIs are blocked from the cloud, so these stay with the user.

## 4. Save and test
The user often answers the same questions through the form while you work, and the first matching
rule wins. Fetch main again right before committing. If a form answer (`from: form`) covers a
question, delete your rule for it so the user's own answer is used.
Append rules to `questions:` in `me/identity.yaml` under a dated comment:
```yaml
# Added by Claude on <date> at your request, from your own saved answers and profile notes.
- match: <case-insensitive regex on the question text, specific enough to hit only this question>
  answer: <text, 'Yes', or a list for checkboxes>
```
The first matching rule wins and beats every built-in rule, so keep patterns narrow. Leave out
`from: form`, which marks answers the user saved through the form. Test before committing:
```bash
python3 - <<'EOF'
import yaml, re
qs = yaml.safe_load(open('me/identity.yaml'))['questions']
for label in ["<exact question text from the log>", "Will you now or in the future require visa sponsorship?"]:
    hit = next((q for q in qs if re.search(q['match'], label, re.I)), None)
    print(bool(hit), label[:60], '->', hit and str(hit['answer'])[:60])
EOF
```
Every question you answered must match, and the sponsorship line must not.

## 5. Commit
`pytest -q`, `ruff check jobpilot tests` and `bandit -q -r jobpilot`. Commit on a branch, merge
`--no-ff` into main and push. Report which questions you answered, which you left and why. Never put
phone numbers, emails or security codes in the chat.
