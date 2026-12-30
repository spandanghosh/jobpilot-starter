---
name: import-cv
description: Build or update the jobpilot knowledge bank (me/bank.yaml) from the user's CV without inventing anything. Use when the user uploads or pastes a CV or asks to update their bank.
---
# Import a CV into the knowledge bank

The bank is the only source of CV content, so it must be true.

1. Get the CV text (read the PDF/DOCX, or the pasted text). Save it to `me/cv.txt` only if the user
   agrees; it is personal data. Otherwise use a temporary file outside the repository.
2. Write `me/bank.yaml` in the shape of `examples/me/bank.yaml`:
   - one `experience` entry per role, `projects`, `education` (omit graduation dates if the user
     prefers), `skills` grouped with keys that the chosen pack's `skill_order` uses.
   - Each bullet: rephrase lightly at most; every number, tool, employer and title must appear in the
     CV. Add `tags` from the pack's synonym tags (these drive matching) and a `weight` 1-10.
   - `headline_by_track` / `summary_by_track`: one entry per pack angle plus the default angle,
     built only from CV facts.
3. If updating an existing bank, keep the user's edits, ids and weights; show what changed.
4. Verify: `python -m jobpilot bank-check --cv <cv text file>` must report no problems. Fix or drop
   any bullet it flags; never "fix" by adding the claim to the CV text.
5. Show the user the bullets and ask them to confirm anything you reworded. Then commit.
