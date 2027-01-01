"""Security-code relay: finish Greenhouse's "we emailed you a code" step without giving the bot your mailbox.

When Greenhouse asks for the security code it just emailed you, the bot keeps the form open and posts
`WAITING <job> <company> <unix time>` in the private relay issue (label `jobpilot-code`). A Claude session
that already has your Gmail connection reads only Greenhouse's "Security code for your application to
<company>" email received after that time and replies `CODE <job> <digits>`. The bot types the code,
resubmits, and deletes both comments. The code works once, for that one application; no password,
token or mail access is ever given to the bot.
"""

from __future__ import annotations

import logging
import os
import re
import time

import requests

log = logging.getLogger(__name__)
API = "https://api.github.com"
LABEL = "jobpilot-code"

CODE_FIELD_JS = r"""
() => {  // inputs for the emailed security code (one box, or one box per digit)
  const vis = (e) => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
  const hit = [...document.querySelectorAll('input')].filter((e) => vis(e) && (
    /security|verification|one-time|otp|code/i.test([e.id, e.name, e.getAttribute('aria-label'),
      e.getAttribute('placeholder'), e.getAttribute('autocomplete')].join(' '))));
  return hit.map((e) => e.id || e.name || '');
}
"""


def _gh(method: str, path: str, body: dict | None = None):
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if not token:
        raise RuntimeError("no GITHUB_TOKEN for the code relay")
    r = requests.request(
        method,
        API + path,
        json=body,
        timeout=20,
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
    )
    r.raise_for_status()
    return r.json() if r.content else None


def _created(c: dict) -> float:
    from datetime import datetime

    try:
        return datetime.fromisoformat(str(c.get("created_at", "")).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def _awake(now=None) -> bool:
    """08:30-22:00 your time (JOBPILOT_TZ): only then does a code request @mention (email) you."""
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo

    try:
        tz = ZoneInfo(os.environ.get("JOBPILOT_TZ") or "Asia/Kolkata")
    except Exception:  # noqa: BLE001
        tz = ZoneInfo("Asia/Kolkata")
    t = (now or datetime.now(timezone.utc)).astimezone(tz)
    return (t.hour, t.minute) >= (8, 30) and t.hour < 22


def _allowed_authors() -> list[str]:
    """Who may send a code: the repository owner (your own account, which a Claude relay also uses).
    JOBPILOT_CODE_FROM (comma-separated logins) can add others."""
    extra = [x.strip().lower() for x in os.environ.get("JOBPILOT_CODE_FROM", "").split(",") if x.strip()]
    owner = os.environ.get("GITHUB_REPOSITORY_OWNER") or os.environ.get("GITHUB_REPOSITORY", "/").split("/")[0]
    return [x for x in [owner.lower(), *extra] if x]


def _first_line(body: str) -> str:
    """The first real line of a reply: skips blank lines, stops at quoted mail ('>' or 'On ... wrote:')."""
    for line in body.replace("\r\n", "\n").split("\n"):
        t = line.strip()
        if not t:
            continue
        if t.startswith(">") or re.match(r"^on .+ wrote:$", t, re.I):
            return ""
        return t
    return ""


def available() -> bool:
    return bool((os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")) and os.environ.get("GITHUB_REPOSITORY"))


def _relay_issue(repo: str) -> int:
    issues = _gh("GET", f"/repos/{repo}/issues?state=open&labels={LABEL}&per_page=5") or []
    if issues:
        return int(issues[0]["number"])
    made = _gh(
        "POST",
        f"/repos/{repo}/issues",
        {
            "title": "jobpilot security-code relay (do not close)",
            "body": "Single-use Greenhouse codes pass through here.",
            "labels": [LABEL],
        },
    )
    return int(made["number"])


def request_code(job_id: str, company: str, timeout_s: int = 600, poll_s: int = 10, gh=_gh) -> str | None:
    """Post WAITING, wait for the matching CODE reply, delete both, return the digits (never logged)."""
    repo = os.environ["GITHUB_REPOSITORY"]
    num = _relay_issue(repo) if gh is _gh else 1
    since = int(time.time())
    allowed = _allowed_authors()
    mention = f"@{allowed[0]} " if allowed and _awake() else ""  # no GitHub email to your phone at night
    body = (
        f"WAITING {job_id} {company} {since}\n\n"
        f"{mention}{company} just emailed you a security code. **Reply to this email with only the code** "
        f"(or comment it here) within {timeout_s // 60} minutes. If you miss it, the job stays in your daily email "
        "to apply yourself."
    )
    waiting = gh("POST", f"/repos/{repo}/issues/{num}/comments", {"body": body})
    deadline = time.time() + timeout_s
    pat = re.compile(rf"^CODE\s+{re.escape(job_id)}\s+(\d{{4,10}})\s*$")
    bare = re.compile(r"^(?:code[:\s]*)?(\d{4,10})[.!]?$", re.I)  # an email reply with just the code
    try:
        while time.time() < deadline:
            for c in gh("GET", f"/repos/{repo}/issues/{num}/comments?per_page=100") or []:
                if _created(c) < since - 5:  # only a reply to THIS request (old codes are spent)
                    continue
                author = ((c.get("user") or {}).get("login") or "").lower()
                if allowed and author not in allowed:  # only you (or your own Claude relay) can send a code
                    continue
                first = _first_line(c.get("body") or "")  # tools and mail apps add footers and quotes
                m = pat.match(first) or bare.match(first)
                if m:
                    gh("DELETE", f"/repos/{repo}/issues/comments/{c['id']}")
                    log.info("security code for %s received through the relay", company)
                    return m.group(1)
            time.sleep(poll_s)
        log.info("no security code for %s within %ss", company, timeout_s)
        return None
    finally:
        try:
            gh("DELETE", f"/repos/{repo}/issues/comments/{waiting['id']}")
        except Exception as e:  # noqa: BLE001
            log.debug("could not delete WAITING comment: %s", e)


def enter_code(page, code: str) -> bool:
    ids = [i for i in (page.evaluate(CODE_FIELD_JS) or []) if i]
    if not ids:
        return False
    boxes = [page.query_selector(f'[id="{i}"]') or page.query_selector(f'[name="{i}"]') for i in ids]
    boxes = [b for b in boxes if b]
    if len(boxes) >= len(code):  # one box per digit
        for b, ch in zip(boxes[: len(code)], code, strict=True):
            b.fill(ch)
    else:
        boxes[0].fill(code)
    return True


def code_requested(page) -> bool:
    try:
        text = page.evaluate("() => (document.body.innerText || '').toLowerCase()")
    except Exception:  # noqa: BLE001
        return False
    return "security code" in text and bool(page.evaluate(CODE_FIELD_JS))
