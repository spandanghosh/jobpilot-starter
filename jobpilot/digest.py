"""Nightly HTML digest: what was applied, what needs your click, outreach drafts to review."""

from __future__ import annotations

import html
import re
from pathlib import Path


def _report_errors(report, tracker=None) -> list[str]:
    """Errors from today's earlier runs (stored in the tracker) plus this process's report."""
    out = []
    if tracker is not None:
        from datetime import timezone as _tz

        from .updates import _ist_now

        local = _ist_now()
        since = local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(_tz.utc).isoformat()
        for run in tracker.runs_since(since):  # your local day, so a 03:23 night run is included
            for s in run["stages"]:
                out += [
                    f"[{run['mode']} {run['started'][11:16]}Z] {s['name']}: {e['item']}: {e['error']} {e['at']}".strip()
                    for e in s["errors"]
                ]
    for s in list(report.stages) if report else []:
        out += [f"[now] {s.name}: {e['item']}: {e['error']} {e['at']}".strip() for e in s.errors]
    return out[:60]


def _row(cells):
    return "<tr>" + "".join(f"<td>{c}</td>" for c in cells) + "</tr>"


def _link(url, text):
    return f'<a href="{html.escape(url)}" target="_blank" rel="noopener">{html.escape(text)}</a>'


def write(
    tracker, drafts: list[dict], out_dir: Path, report=None, cv_links: dict | None = None, cv_index_url: str = ""
) -> str:
    from datetime import timezone as _tz

    from .updates import _ist_now  # your local time (JOBPILOT_TZ), despite the old name

    local = _ist_now()
    today = local.date().isoformat()
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(_tz.utc).isoformat()
    applied = tracker.rows("applied_since", (midnight,))  # your local day, not the server's UTC day
    review = tracker.rows("needs_review")
    failed = tracker.rows("failed_since", (midnight,))
    parts = [
        f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>jobpilot {today}</title>
<style>body{{font:14px/1.45 system-ui,sans-serif;max-width:1000px;margin:24px auto;padding:0 16px;color:#1b1b1b}}
h1{{font-size:22px}}h2{{font-size:16px;margin-top:28px}}table{{border-collapse:collapse;width:100%}}
td,th{{border-bottom:1px solid #e3e3e3;padding:6px 8px;text-align:left;vertical-align:top}}
.pill{{display:inline-block;padding:1px 8px;border-radius:10px;background:#eef3f8;margin-right:6px}}
pre{{white-space:pre-wrap;background:#f7f7f7;padding:10px;border-radius:6px}}</style></head><body>
<h1>jobpilot, {today}</h1>
<p><span class="pill">Applied today: {len(applied)}</span><span class="pill">Waiting for your click: {len(review)}</span>
<span class="pill">Failed: {len(failed)}</span><span class="pill">Outreach drafts: {len(drafts)}</span></p>"""
    ]
    parts.append(
        "<h2>Waiting for your click (open, check, submit)</h2><table><tr><th>Score</th><th>Job</th><th>Why waiting</th><th>CV</th></tr>"
    )
    for r in review[:60]:
        parts.append(
            _row(
                [
                    r["score"],
                    _link(r["url"], f"{r['company']}: {r['title']}")
                    + f"<br><small>{html.escape(r['location'] or '')}</small>",
                    html.escape(r["note"] or ""),
                    _link("file://" + str(Path(r["cv_path"]).resolve()), "PDF") if r["cv_path"] else "",
                ]
            )
        )
    parts.append("</table><h2>Applied today</h2><table><tr><th>Score</th><th>Job</th><th>Market</th></tr>")
    for r in applied:
        parts.append(
            _row(
                [
                    r["score"],
                    _link(r["url"], f"{r['company']}: {r['title']}"),
                    r["market"],
                ]
            )
        )
    parts.append("</table><h2>Cold email drafts (review, then send yourself)</h2>")
    for d in drafts:
        links = " ".join(_link(s["linkedin"], f"LinkedIn: {s['role']}") for s in d["search_links"])
        parts.append(
            f"<h3>{html.escape(d['company'])}: {html.escape(d['job_title'])}</h3>"
            f"<p>To: {html.escape(d.get('email') or 'find a name with the links below')} "
            f"({html.escape(d.get('role') or '')}, confidence {html.escape(d.get('confidence') or 'n/a')})<br>{links}<br>"
            f"Draft file: {html.escape(d['draft_path'])}</p><p><b>{html.escape(d['subject'])}</b></p><pre>{html.escape(d['body'])}</pre>"
        )
    errs = _report_errors(report, tracker)
    if errs:
        parts.append("<h2>Errors contained during today's runs</h2><ul>")
        parts += [f"<li>{html.escape(e)}</li>" for e in errs]
        parts.append("</ul>")
    parts.append("</body></html>")
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"digest-{today}.html"
    path.write_text("\n".join(parts), encoding="utf-8")
    md, subject = daily_markdown(tracker, applied, review, drafts, errs, cv_links or {}, today, cv_index_url)
    (out_dir / "digest_title.txt").write_text(subject + "\n", encoding="utf-8")
    (out_dir / "summary.md").write_text("\n".join(md), encoding="utf-8")
    return str(path)


# ------------------------------------------------------------------ the one daily email
_REASONS = [
    (r"captcha", "The site's anti-bot check stopped the bot. Apply yourself (2 min)."),
    (r"not clickable", "Bot couldn't press this form's Submit button. Apply yourself with the CV (2 min)."),
    (r"no application form", "No form on the job page. Open it: if the job is still open, apply there."),
    (r"untrusted_host|not an automated form host|allow-list", "Form is on the company's own site. Apply there."),
    (r"submitted\?|unconfirmed|no confirmation", "Bot pressed Submit, no confirmation seen. Check your inbox first."),
    (r"not received in time|relay unavailable", "Greenhouse code not entered in time. Apply yourself."),
]


def action_for(note: str) -> str:
    """One line: what YOU need to do for a held job."""
    import re

    n = (note or "").lower()
    for pat, text in _REASONS:
        if re.search(pat, n):
            return text
    m = re.search(r"needs your answer: (.*)", note or "", re.I)
    if m:
        qs = [
            re.sub(
                r"^(no rule for|only you can answer|work-authorisation status: only you can answer):\s*",
                "",
                q,
                flags=re.I,
            ).strip()
            for q in m.group(1).split(" | ")
        ]
        from .intake import is_legal_question

        shown = [
            q[:110] + (" (answer this one yourself on the employer's form)" if is_legal_question(q) else "")
            for q in qs[:3]
            if q
        ]
        return "Answer: " + " / ".join(shown)
    m = re.search(r"form fill incomplete: (.*)", note or "", re.I)
    if m:
        return "Bot couldn't fill: " + m.group(1)[:120] + ". Apply yourself."
    return (note or "Apply yourself.")[:140]


def _repo_url() -> str:
    import os

    repo = os.environ.get("GITHUB_REPOSITORY", "")
    return f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/{repo}" if repo else ""


def answer_link(r) -> str:
    """' · [Answer this](...)': opens the 'Answer a question' form with the question and job filled in."""
    from urllib.parse import quote

    base = _repo_url()
    m = re.search(r"needs your answer: (.*)", str(r["note"] or ""), re.I)
    if not base or not m:
        return ""
    from .intake import is_legal_question

    qs = [
        re.sub(r"^(no rule for|only you can answer|[a-z -]+: only you can answer):\s*", "", x, flags=re.I).strip()
        for x in m.group(1).split(" | ")
    ]
    q = next((x for x in qs if x and not is_legal_question(x)), "")[:200]  # legal ones: on the employer's form
    if not q:
        return ""
    return f" · [Answer this]({base}/issues/new?template=2-answer.yml&question={quote(q)}&job={quote(str(r['id']))})"


def daily_markdown(tracker, applied, review, drafts, errs, cv_links, today, cv_index_url="") -> tuple[list[str], str]:
    from datetime import date as _date
    from datetime import timedelta

    def cv(r):
        url = cv_links.get(r["id"]) or (r["cv_url"] if "cv_url" in r.keys() else "")
        return f" · [CV (PDF)]({url})" if url else " · CV: in the run files (Actions tab) until it's uploaded"

    since = (_date.fromisoformat(today) - timedelta(days=1)).isoformat()
    # a closed posting needs nothing from you: leave it out of "needs you"
    real = [
        r
        for r in review
        if not str(r["note"] or "").startswith("backlog") and "posting closed" not in str(r["note"] or "")
    ]
    new = [r for r in real if str(r["updated"] or "") >= since]
    old = [r for r in real if r not in new]
    subject = f"jobpilot {today}: {len(applied)} applied, {len(new)} new need you"
    md = [f"**{len(applied)} applied today · {len(new)} new jobs need you · {len(old)} still waiting**", ""]
    if cv_index_url:
        md += [f"All CVs: {cv_index_url}", ""]
    if applied:
        md += ["## Applied today", ""]
        md += [f"- **{r['company']}**: [{r['title']}]({r['url']}){cv(r)}" for r in applied] + [""]
    if new:
        md += ["## Needs you (open the job, attach the CV, answer what's listed)", ""]
        for r in new[:15]:
            md += [
                f"- **{r['company']}**: [{r['title']}]({r['url']}){cv(r)}{answer_link(r)}  ",
                f"  {action_for(r['note'])}",
            ]
        if len(new) > 15:  # the rest, one line each, so nothing that needs you is hidden
            md += ["", f"<details><summary>{len(new) - 15} more new</summary>", ""]
            md += [f"- {r['company']}: [{r['title']}]({r['url']}){cv(r)} · {action_for(r['note'])}" for r in new[15:]]
            md += ["", "</details>"]
        md += [""]
    if old:
        md += ["<details><summary>Still waiting from earlier days (" + str(len(old)) + ")</summary>", ""]
        md += [f"- {r['company']}: [{r['title']}]({r['url']}){cv(r)} · {action_for(r['note'])}" for r in old[:100]]
        if len(old) > 100:
            md += [f"- … and {len(old) - 100} more (all of them: tracker.csv in the run files)"]
        md += ["", "</details>", ""]
    if drafts:
        md += ["<details><summary>Cold-email drafts (" + str(min(len(drafts), 3)) + ")</summary>", ""]
        for d in drafts[:3]:
            links = " · ".join(f"[{x['role']}]({x['linkedin']})" for x in d.get("search_links", [])[:2])
            md += [
                f"**{d['company']}: {d['job_title']}**  ",
                (
                    f"**To:** {d['role'] or 'contact'} address, confidence {d.get('confidence') or 'n/a'}  "
                    if d.get("email")
                    else f"**Find them:** {links}  "
                ),
                f"**Subject:** {d['subject']}",
                "",
                "```",
                d["body"].strip(),
                "```",
                "",
            ]
        md += ["</details>", ""]
    if errs:
        md += ["<details><summary>Problems the bot handled today</summary>", ""] + [f"- {e}" for e in errs[:10]]
        md += ["", "</details>"]
    if not (applied or new):
        md += ["Nothing new needs you today."]
    if _repo_url():
        md += [
            "",
            "---",
            f"Change things without editing files: [answer a question]({_repo_url()}/issues/new?template=2-answer.yml) · "
            f"[change my job search]({_repo_url()}/issues/new?template=3-search.yml) · "
            f"[pause or resume]({_repo_url()}/issues/new?template=4-pause.yml) · "
            f"[let the bot submit]({_repo_url()}/issues/new?template=5-submit.yml)",
        ]
    return md, subject
