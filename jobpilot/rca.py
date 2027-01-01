"""Root-cause analysis for every job that was not applied to.

classify(note) turns the raw outcome note into:
  category  short machine name
  cause     what went wrong, in plain words
  fix       what fixes it (and who: automatic retry, a config change, or you)
  retry     whether the next run should try again automatically
Transient problems are retried up to MAX_ATTEMPTS; problems that need a change (a missing
answer, a CAPTCHA) are not retried blindly, so the same failure doesn't repeat every run.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass

MAX_ATTEMPTS = 2  # first try + 1 automatic retry: never more than twice


@dataclass
class RCA:
    category: str
    cause: str
    fix: str
    retry: bool

    def to_dict(self) -> dict:
        return asdict(self)


_RULES: list[tuple[str, str, str, str, bool]] = [
    # (regex on the note, category, cause, fix, retry)
    (
        r"^submitted|submitted\?|confirmation unreadable",
        "unconfirmed_submit",
        "Submit was pressed but success couldn't be confirmed, so it may have gone through.",
        "Check your inbox for the employer's confirmation before applying again. Not retried (no double application).",
        False,
    ),
    (
        r"security code",
        "security_code",
        "The employer emailed a security code after Submit and it didn't reach the bot in time.",
        "Check your inbox for the employer's code email; if the application isn't confirmed, open the link "
        "and submit again. Not retried automatically (the first submit may have gone through).",
        False,
    ),
    (
        r"no application form.*posting closed",
        "posting_gone",
        "The job posting has closed (the page says it was removed).",
        "Nothing to do. Not retried.",
        False,
    ),
    (
        r"no application form",
        "form_missing",
        "The job page showed no application form (it may be hosted elsewhere, or the page didn't load).",
        "Retried once next run; if it repeats, open the link and apply there.",
        True,
    ),
    (
        r"needs your answer: (?P<q>.+)",
        "missing_answer",
        "The form asks something only you can answer: {q}.",
        "Add your answer to me/identity.yaml (under `answers:` or `questions:`; legal questions are answered by country "
        "rules, never from there), or apply yourself. Retried once after your answers change.",
        False,
    ),
    (
        r"form fill incomplete: (?P<q>.+)",
        "form_gap",
        "Some required fields couldn't be filled automatically: {q}.",
        "Apply yourself with the tailored CV, or add the missing facts to your bank. Retried when the filler "
        "learns these fields.",
        False,
    ),
    (
        r"not clickable",
        "form_layout",
        "The submit button was hidden or covered, so it was never clicked (nothing was sent).",
        "Apply yourself with the tailored CV linked in the report. Not retried.",
        False,
    ),
    (
        r"email verification code",
        "email_code",
        "The job board asked to verify the application with a code it emailed to you (its spam check).",
        "Open the link, use the code from your inbox and submit (about 1 minute). Not retried.",
        False,
    ),
    (
        r"captcha",
        "captcha",
        "The form showed an interactive CAPTCHA (a visible checkbox or picture puzzle) that only a person may solve.",
        "Open the link and submit; the tailored CV is in the run files and the answers are pre-decided (about 2 minutes). Not retried.",
        False,
    ),
    (
        r"unanswered required: (?P<q>.+)",
        "missing_answer",
        "The form has required question(s) with no configured answer: {q}.",
        "Add your answer to me/identity.yaml (under `answers:` or `questions:`; legal questions are answered by country "
        "rules, never from there), or apply yourself. Retried once after your answers change.",
        False,
    ),
    (
        r"auto_submit off|dry run",
        "not_submitted_by_design",
        "Form filled but not submitted because auto-submit is off or this was a test run.",
        "Nothing broken. Submit yourself, or set apply.auto_submit: true.",
        False,
    ),
    (
        r"validation errors",
        "form_rejected",
        "The form rejected some answers after submit (a field was invalid or a required choice was missing).",
        "Open the link and complete the highlighted fields; not retried automatically.",
        False,
    ),
    (
        r"allow-list",
        "untrusted_host",
        "The job link is not on a known job-board host, so the bot will not send your details there.",
        "Check the link is genuine and apply yourself.",
        False,
    ),
    (
        r"submit button not found",
        "form_layout",
        "The form's submit button wasn't where expected (page layout differs or loaded slowly).",
        "Retried automatically next run with a fresh page load.",
        True,
    ),
    (
        r"no confirmation",
        "unconfirmed_submit",
        "Submit was clicked but no confirmation page appeared, so success can't be proven.",
        "Check the screenshot in the run files; if not received, apply via the link. Not retried to avoid a "
        "duplicate application.",
        False,
    ),
    (
        r"timeout|timed out|TimeoutError",
        "timeout",
        "The page took too long to load or respond.",
        "Retried automatically next run.",
        True,
    ),
    (
        r"net::|ConnectionError|network|ERR_",
        "network",
        "Network error while loading the application page.",
        "Retried automatically next run.",
        True,
    ),
    (
        r"browser crashed|Target closed|browser unavailable",
        "browser",
        "The automated browser crashed or could not start.",
        "Retried automatically next run.",
        True,
    ),
    (
        r"(workday|linkedin|naukri|indeed|portal|other): submit yourself",
        "portal_manual",
        "This job is on a portal that the bot does not automate (login walls, multi-page accounts).",
        "Apply yourself with the tailored CV linked in the report.",
        False,
    ),
    (
        r"cv: .*one page|CVTooLong|cannot fit",
        "cv_overflow",
        "The tailored CV could not fit on one page for this job.",
        "Shorten the longest bullets in master_profile.yaml; retried after the profile changes.",
        False,
    ),
    (
        r"renderer|chromium",
        "renderer",
        "The PDF renderer (Chromium) was unavailable.",
        "Retried automatically next run.",
        True,
    ),
    (
        r"daily cap",
        "cap_reached",
        "Today's application cap was reached before this job.",
        "Picked up first in the next run.",
        True,
    ),
    (
        r"forms are not automated",
        "unsupported_ats",
        "This job's form type isn't automated.",
        "Apply yourself using the link.",
        False,
    ),
]


def classify(note: str) -> RCA:
    text = (note or "").split(" | answers:")[0]  # your answers are logged after this; never classify them
    for pattern, category, cause, fix, retry in _RULES:
        m = re.search(pattern, text, re.I)
        if m:
            q = m.groupdict().get("q", "")
            return RCA(category, cause.format(q=q.strip()[:200]), fix, retry)
    return RCA(
        "unknown",
        f"Unexpected outcome: {text[:200] or 'no details recorded'}.",
        "Retried automatically next run; if it repeats, the run log shows the stack location.",
        True,
    )


def next_action(rca: RCA, attempts: int) -> tuple[str, str]:
    """(status, note) to store. Retryable and under the limit -> back to backlog for the next run."""
    if rca.retry and attempts < MAX_ATTEMPTS:
        return "new", f"backlog: retry {attempts}/{MAX_ATTEMPTS - 1} after {rca.category}"
    if rca.retry:
        return "needs_review", f"gave up after {attempts} attempts ({rca.category}): apply yourself"
    return "needs_review", rca.category
