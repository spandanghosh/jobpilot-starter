"""A download link for the exact CV made for each job.

Every CV that matters to you (jobs applied to, and jobs that need you to finish them) is rendered to PDF
from the HTML stored when it was tailored, and uploaded once to a single release, "cv-library", in your
private repository. The daily email links each job to its PDF. Only people with access to the private
repository can download it.

The release description is rewritten after every nightly run as one table of every CV uploaded so far
(newest first), so the release page is the single place to find them all. CVs of jobs the bot applied
to are uploaded the moment they are applied (`publish_now`), not only at night.
"""

from __future__ import annotations

import logging
import os
import re

import requests

log = logging.getLogger(__name__)
API = "https://api.github.com"
UPLOADS = "https://uploads.github.com"
TAG = "cv-library"
BODY_LIMIT = 125_000  # GitHub rejects a release body longer than this (characters)
INTRO = "Every tailored CV jobpilot made, newest first. Private to this repository; rewritten after each nightly run."


def _headers(extra: dict | None = None) -> dict:
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if not token:
        raise RuntimeError("no GITHUB_TOKEN")
    return {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json", **(extra or {})}


def available() -> bool:
    return bool((os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")) and os.environ.get("GITHUB_REPOSITORY"))


def asset_name(company: str, title: str, job_id: str) -> str:
    def safe(t: str, n: int) -> str:
        return re.sub(r"[^A-Za-z0-9]+", "_", t or "").strip("_")[:n]

    return f"CV_{safe(company, 20)}_{safe(title, 40)}_{job_id[:8]}.pdf"


def _release(repo: str, http=requests) -> dict:
    r = http.get(f"{API}/repos/{repo}/releases/tags/{TAG}", headers=_headers(), timeout=20)
    if r.status_code == 200:
        return r.json()
    r = http.post(
        f"{API}/repos/{repo}/releases",
        headers=_headers(),
        json={
            "tag_name": TAG,
            "name": "CV library (private)",
            "prerelease": True,
            "body": "The tailored CV jobpilot made for each job. Private to this repository.",
        },
        timeout=20,
    )
    r.raise_for_status()
    return r.json()


def publish(rows: list, render, http=requests, rel: dict | None = None) -> dict[str, str]:
    """{job_id: download url} for each row with stored CV HTML. `render(html) -> pdf bytes`."""
    repo = os.environ["GITHUB_REPOSITORY"]
    rel = rel or _release(repo, http)
    have = {a["name"]: a["browser_download_url"] for a in rel.get("assets") or []}
    out: dict[str, str] = {}
    for r in rows:
        if not r["cv_html"]:
            continue
        name = asset_name(r["company"], r["title"], r["id"])
        if name in have:
            out[r["id"]] = have[name]
            continue
        try:
            pdf = render(r["cv_html"])
            up = http.post(
                f"{UPLOADS}/repos/{repo}/releases/{rel['id']}/assets",
                params={"name": name},
                headers=_headers({"Content-Type": "application/pdf"}),
                data=pdf,
                timeout=60,
            )
            up.raise_for_status()
            out[r["id"]] = up.json()["browser_download_url"]
        except Exception as e:  # noqa: BLE001 - one CV failing must not stop the email
            log.info("CV upload failed for %s: %s", r["company"], e)
    return out


def publish_now(job, pdf_path: str, http=requests) -> str:
    """Upload one job's CV right after it was applied to; returns its download url ("" on failure).
    Uses the same asset name as the nightly upload, so the night run reuses it instead of re-uploading."""
    from pathlib import Path

    row = {"id": job.id, "company": job.company, "title": job.title, "cv_html": "pdf on disk"}
    links = publish([row], lambda _html: Path(pdf_path).read_bytes(), http)
    return links.get(job.id, "")


# ------------------------------------------------------------------ the release page index
def status_text(row) -> str:
    """Applied / Needs you: <short action> / Not a fit."""
    from .digest import action_for

    status = row["status"] or ""
    if status in ("applied", "interview", "offer", "rejected"):
        return "Applied" if status == "applied" else f"Applied ({status})"
    if status in ("skipped", "filtered"):
        return "Not a fit"
    if status == "needs_review":
        action = action_for(row["note"] or "")
        return "Needs you: " + (action if len(action) <= 90 else action[:89].rstrip() + "\u2026")
    if status in ("new", "queued"):
        return "Queued: the bot will try again"
    return "Needs you: apply yourself"  # failed, or anything unexpected


def _cell(text) -> str:
    """Safe inside a markdown table cell (and inside link text)."""
    t = re.sub(r"\s+", " ", str(text or "")).strip()
    return t.replace("\\", "\\\\").replace("|", "\\|").replace("[", "\\[").replace("]", "\\]")


def _url(u) -> str:
    return str(u or "").strip().replace(" ", "%20").replace("(", "%28").replace(")", "%29").replace("|", "%7C")


def _when(row) -> str:
    keys = row.keys()
    applied = row["applied_at"] if "applied_at" in keys else ""
    return str((applied if row["status"] == "applied" and applied else "") or row["updated"] or "")


def index_body(rows: list, limit: int = BODY_LIMIT) -> str:
    """Release description: one table row per uploaded CV, newest first. Oldest rows are dropped
    (with a note saying how many) so the body stays under GitHub's limit."""
    rows = sorted((r for r in rows if r["cv_url"]), key=_when, reverse=True)
    head = [INTRO, "", f"**{len(rows)} CVs**", "", "| Date | Company | Role | Status | CV |", "|---|---|---|---|---|"]
    lines = [
        f"| {_when(r)[:10]} | {_cell(r['company'])} | [{_cell(r['title'])}]({_url(r['url'])}) "
        f"| {_cell(status_text(r))} | [PDF]({_url(r['cv_url'])}) |"
        for r in rows
    ]
    if not rows:
        return "\n".join(head[:1] + ["", "No CVs uploaded yet."])

    def note(n: int) -> str:
        return f"\n\n_{n} older CVs not listed: GitHub limits a release description to {BODY_LIMIT:,} characters. They are still attached below._"

    body, kept = "\n".join(head), 0
    for line in lines:
        dropped = len(lines) - kept - 1
        if len(body) + 1 + len(line) + (len(note(dropped)) if dropped else 0) > limit:
            break
        body += "\n" + line
        kept += 1
    if kept < len(lines):
        body += note(len(lines) - kept)
    return body


def update_index(rows: list, http=requests) -> str:
    """Rewrite the cv-library release description as the table above; returns the release page url."""
    repo = os.environ["GITHUB_REPOSITORY"]
    rel = _release(repo, http)
    body = index_body(rows)
    if rel.get("body") != body:
        r = http.patch(f"{API}/repos/{repo}/releases/{rel['id']}", headers=_headers(), json={"body": body}, timeout=20)
        r.raise_for_status()
    return rel.get("html_url") or f"https://github.com/{repo}/releases/tag/{TAG}"


def put_file(name: str, data: bytes, content_type: str = "application/json", http=requests) -> str:
    """Replace one file in the private release (e.g. outreach-latest.json for the 10:00 drafts session)."""
    repo = os.environ["GITHUB_REPOSITORY"]
    rel = _release(repo, http)
    for a in rel.get("assets") or []:
        if a.get("name") == name:
            http.delete(f"{API}/repos/{repo}/releases/assets/{a['id']}", headers=_headers(), timeout=20)
    up = http.post(
        f"{UPLOADS}/repos/{repo}/releases/{rel['id']}/assets",
        params={"name": name},
        headers=_headers({"Content-Type": content_type}),
        data=data,
        timeout=60,
    )
    up.raise_for_status()
    return up.json()["browser_download_url"]
