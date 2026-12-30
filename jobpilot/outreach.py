"""Nightly cold-email plan: for jobs you applied to, a real address (see contacts.py) and a short,
true email, written to out/outreach.json for a Claude session with Gmail to turn into drafts.

Nothing here sends anything. Rules:
- at most `outreach.per_night_max` emails a night (never more than 5), one per company
- never the same company twice within 30 days
- never a company listed in `outreach.no_email_companies`, or whose posting says not to email
- each email passes outreach_check (ready / blockers / needs_human)
- the body uses only bank facts (titles, employers, bullets), under 120 words, ends with name + LinkedIn
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

from . import contacts, cvlinks, lint, outreach_check
from .models import Job

log = logging.getLogger(__name__)
HARD_CAP = 5
REPEAT_DAYS = 30
MAX_WORDS = 119
LOOKBACK_DAYS = 3  # applications from the last few nights that have no outreach yet


def _words(text: str) -> int:
    return len(text.split())


def _first_person(bullet: str) -> str:
    """'Built X.' -> 'built X' (keeps acronyms such as 'LLM' as written)."""
    b = " ".join(bullet.split()).rstrip(".")
    if len(b) > 1 and b[0].isupper() and b[1].islower():
        b = b[0].lower() + b[1:]
    return b


def _ranked_bullets(profile: dict, job: Job) -> list[tuple[dict, dict]]:
    """(experience entry, bullet) pairs, most relevant to this job first. Bank text only."""
    try:
        from .packs import load_pack
        from .scorer import jd_tags

        want = jd_tags(job.title + "\n" + (job.description or ""), load_pack())
    except Exception:  # noqa: BLE001  scoring vocabulary unavailable: fall back to bank weights
        want = {}
    pairs = []
    for rank, item in enumerate(profile.get("experience") or []):
        for b in item.get("bullets") or []:
            score = b.get("weight", 5) + 4 * sum(min(want.get(t, 0), 3) for t in b.get("tags") or [])
            pairs.append((-score, rank, item, b))
    pairs.sort(key=lambda x: (x[0], x[1]))
    return [(item, b) for _, _, item, b in pairs]


def compose(job: Job, profile: dict, contact: dict) -> tuple[str, str]:
    """Subject and body (< 120 words) built from bank facts only."""
    name = profile.get("name", "").strip()
    linkedin = (profile.get("contact") or {}).get("linkedin", "").strip()
    exp = profile.get("experience") or []
    first = (contact.get("name") or "").split()
    hello = f"Hi {first[0]}," if first else f"Hello {job.company} team,"
    current = exp[0] if exp else {}
    who = f"I'm a {current.get('title')} at {current.get('company')}." if current else ""
    head = f"{hello}\n\nI applied for the {job.title} role at {job.company} ({job.url}) and wanted to introduce myself."
    ask = "My CV for this role is attached. If it's still open, could we have a short chat, or could you point me to the right person?"
    sign = f"Thanks,\n{name}\n{linkedin}".rstrip()

    def body_with(picked: list[tuple[int, str]]) -> str:
        mid = " ".join([who] + [line for _, line in sorted(picked)]).strip()  # current role first
        return "\n\n".join(p for p in (head, mid, ask, sign) if p)

    rank = {id(item): i for i, item in enumerate(exp)}
    chosen: list[tuple[int, str]] = []
    for item, b in _ranked_bullets(profile, job):
        if len(chosen) == 2 or any(r == rank[id(item)] for r, _ in chosen):
            continue
        line = _first_person(str(b.get("text", "")))
        if item is current:
            sentence = f"There, I {line}."
        else:
            sentence = f"Before that, at {item.get('company')}, I {line}."
        if _words(body_with(chosen + [(rank[id(item)], sentence)])) <= MAX_WORDS:
            chosen.append((rank[id(item)], sentence))
    subject = f"{job.title} at {job.company}: application from {name}" if name else f"{job.title} at {job.company}"
    return lint.clean(subject), lint.clean(body_with(chosen))


def _contacted_since(tracker, company: str, days: int) -> bool:
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    row = tracker.db.execute(
        "SELECT 1 FROM outreach o JOIN jobs j ON j.id = o.job_id "
        "WHERE lower(j.company) = ? AND o.email != '' AND o.created >= ? LIMIT 1",
        (company.strip().lower(), since),
    ).fetchone()
    return row is not None


def _candidate_rows(tracker) -> list:
    since = (datetime.now(timezone.utc) - timedelta(days=LOOKBACK_DAYS)).isoformat()
    rows = tracker.rows("applied_since", (since,))
    done = {r["job_id"] for r in tracker.db.execute("SELECT job_id FROM outreach WHERE email != ''")}
    rows = [r for r in rows if r["id"] not in done]
    return sorted(rows, key=lambda r: r["applied_at"] or "", reverse=True)


def plan(tracker, profile: dict, cfg: dict, *, http=requests, env=None, notes: list | None = None) -> list[dict]:
    """The night's outreach list (written by the nightly run, picked up at 10:00 IST by a Claude session
    that makes Gmail drafts). Each planned email is recorded in the tracker, which holds the company
    for 30 days even if the email is not ready, so a held company is never written to twice."""
    from .pipeline import job_from_row

    notes = notes if notes is not None else []
    oc = cfg.get("outreach") or {}
    cap = max(0, min(int(oc.get("per_night_max", HARD_CAP)), HARD_CAP))
    blocked = {str(c).strip().lower() for c in oc.get("no_email_companies") or []}
    tonight: set[str] = set()
    out: list[dict] = []
    for r in _candidate_rows(tracker):
        if len(out) >= cap:
            break
        j = job_from_row(r)
        co = j.company.strip().lower()
        if co in blocked or any(re.search(rf"(?<![a-z0-9]){re.escape(b)}(?![a-z0-9])", co) for b in blocked if b):
            notes.append(f"{j.company}: no email (company asks for portal applications only)")
            continue
        if co in tonight or _contacted_since(tracker, j.company, REPEAT_DAYS):
            continue
        if contacts.portal_only(j.description):
            notes.append(f"{j.company}: posting says not to email; skipped")
            continue
        try:
            found = contacts.find_contacts(j, j.description, cfg=cfg, tracker=tracker, http=http, env=env)
        except Exception as e:  # noqa: BLE001  one company's lookup must not stop the night
            notes.append(f"{j.company}: contact lookup failed ({type(e).__name__})")
            continue
        if not found:
            notes.append(f"{j.company}: no published address found")
            continue
        best = found[0]
        subject, body = compose(j, profile, best)
        keys = r.keys()
        item = {
            "job_id": j.id,
            "company": j.company,
            "title": j.title,
            "job_url": j.url,
            "to": best["email"],
            "to_source": best["source"],
            "to_needs_human": bool(best.get("needs_human")),  # finder address no verifier confirmed
            "confidence": best["confidence"],
            "subject": subject,
            "body": body,
            "cv_asset_name": cvlinks.asset_name(j.company, j.title, j.id),
            "cv_url": (r["cv_url"] if "cv_url" in keys else "") or "",
        }
        outreach_check.check(item, profile)  # adds ready / blockers / needs_human
        out.append(item)
        tonight.add(co)
        tracker.add_outreach(
            j.id,
            best.get("name", ""),
            best.get("role", ""),
            best["email"],
            str(best["confidence"]),
            "out/outreach.json",
        )
    return out


def write(items: list[dict], out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "outreach.json"
    path.write_text(json.dumps(items, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def as_digest_drafts(items: list[dict]) -> list[dict]:
    """The shape digest.write expects."""
    return [
        {
            "company": i["company"],
            "job_title": i["title"],
            "email": i["to"],
            "role": i["to_source"],
            "confidence": str(i["confidence"]),
            "subject": i["subject"],
            "body": i["body"],
            "draft_path": "out/outreach.json",
            "search_links": [],
        }
        for i in items
    ]
