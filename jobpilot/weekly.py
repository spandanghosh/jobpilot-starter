"""Weekly pilot report: every application of the last 7 days with the exact CV that was sent.

Produces (in out/weekly/):
  weekly_title.txt / weekly.md   the summary posted as a GitHub issue (emailed to you)
  applications.csv               one row per application, with an empty `outcome` column to fill in
  cvs/<date>_<company>_<role>.pdf  the exact CV sent to each job, rebuilt from the stored HTML

Statistics: applications per day / profile / country / tier, CV angles used, jobs not applied
(by root cause), and the change against the previous week.
"""

from __future__ import annotations

import csv
import json
import logging
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import providers

log = logging.getLogger(__name__)
IST = timezone(timedelta(hours=5, minutes=30))


def _safe(s: str, n: int = 40) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", s or "").strip("_")[:n] or "x"


def _bullets(r) -> list[str]:
    try:
        return json.loads(r["cv_bullets"] or "[]")
    except (ValueError, TypeError, KeyError, IndexError):
        return []


def _col(r, key: str, default=""):
    return r[key] if key in r.keys() and r[key] is not None else default


def build(tracker, now: datetime | None = None, days: int = 7) -> dict:
    end = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    start = end - timedelta(days=days)
    prev_start = start - timedelta(days=days)
    fmt = lambda d: d.isoformat(timespec="seconds")  # noqa: E731
    apps = tracker.applications_between(fmt(start), fmt(end))
    prev = tracker.applications_between(fmt(prev_start), fmt(start))
    missed = tracker.attempts_between(fmt(start), fmt(end))
    review = [r for r in missed if r["status"] == "needs_review"]
    by_day = Counter(datetime.fromisoformat(r["applied_at"]).astimezone(IST).strftime("%a %d %b") for r in apps)
    by_profile = Counter(_col(r, "profile") or "default" for r in apps)
    by_market = Counter(r["market"] or "?" for r in apps)
    by_angle = Counter(_col(r, "cv_angle") or "?" for r in apps)
    by_tier = Counter(r["tier"] or "?" for r in apps)
    causes = Counter()
    for r in missed:
        try:
            causes[json.loads(_col(r, "rca") or "{}").get("category", "unknown")] += 1
        except ValueError:
            causes["unknown"] += 1
    return {
        "start": start,
        "end": end,
        "apps": apps,
        "prev_count": len(prev),
        "missed": missed,
        "review": review,
        "by_day": by_day,
        "by_profile": by_profile,
        "by_market": by_market,
        "by_angle": by_angle,
        "by_tier": by_tier,
        "causes": causes,
        "providers": providers.status_lines(tracker, end),
    }


def _table(counter: Counter) -> list[str]:
    return [f"| {k} | {v} |" for k, v in counter.most_common()] or ["| - | 0 |"]


def render_markdown(w: dict, cv_files: dict[str, str] | None = None) -> tuple[str, str]:
    cv_files = cv_files or {}
    s, e = w["start"].astimezone(IST), w["end"].astimezone(IST)
    n, p = len(w["apps"]), w["prev_count"]
    delta = f"{n - p:+d} vs previous week ({p})"
    title = f"jobpilot weekly {s:%d %b}-{e:%d %b}: {n} applications ({delta})"
    md = [
        f"# Weekly pilot report, {s:%d %b} to {e:%d %b %Y}",
        "",
        f"**Applications sent:** {n} ({delta})  ",
        f"**Not applied (with root cause):** {len(w['missed'])}, of which **{len(w['review'])} need you**",
        "",
    ]
    if w.get("providers"):
        md += ["**Providers:** " + "; ".join(w["providers"]), ""]
    for name, key in (
        ("By day", "by_day"),
        ("By profile", "by_profile"),
        ("By country", "by_market"),
        ("CV angle used", "by_angle"),
    ):
        md += [f"### {name}", "", "| | count |", "|---|---|"] + _table(w[key]) + [""]
    if w["causes"]:
        md += ["### Why jobs were not applied", "", "| root cause | count |", "|---|---|"] + _table(w["causes"]) + [""]
    md += ["## Every application and the CV sent", ""]
    if not w["apps"]:
        md += ["_No applications this week._", ""]
    for i, r in enumerate(w["apps"], 1):
        when = datetime.fromisoformat(r["applied_at"]).astimezone(IST).strftime("%a %d %b %H:%M")
        bl = _bullets(r)
        lead = "; ".join(b[:70] + ("…" if len(b) > 70 else "") for b in bl[:3]) or "CV details not recorded"
        md += [
            f"{i}. **[{r['company']}: {r['title']}]({r['url']})**  ",
            f"   {when} IST | {r['market'] or '?'} | profile {_col(r, 'profile') or 'default'} | score {r['score']} | "
            f"CV angle **{_col(r, 'cv_angle') or '?'}**, {len(bl)} bullets"
            + (f" | file `{cv_files[r['id']]}`" if r["id"] in cv_files else ""),
            f"   _Leads with:_ {lead}",
            "",
        ]
    md += [
        "Files: `applications.csv` (fill the `outcome` column: interview / rejected / no reply) and every CV "
        "PDF are attached to this run for 90 days.",
        "",
    ]
    return title, "\n".join(md)


def write_csv(w: dict, path: Path, cv_files: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        wr = csv.writer(f)
        wr.writerow(
            [
                "applied_at_ist",
                "company",
                "title",
                "url",
                "market",
                "profile",
                "score",
                "tier",
                "cv_angle",
                "cv_file",
                "cv_bullets",
                "outcome",
                "notes",
            ]
        )
        for r in w["apps"]:
            wr.writerow(
                [
                    datetime.fromisoformat(r["applied_at"]).astimezone(IST).strftime("%Y-%m-%d %H:%M"),
                    r["company"],
                    r["title"],
                    r["url"],
                    r["market"],
                    _col(r, "profile") or "default",
                    r["score"],
                    r["tier"],
                    _col(r, "cv_angle"),
                    cv_files.get(r["id"], ""),
                    " || ".join(_bullets(r)),
                    "",
                    "",
                ]
            )


def render_cvs(w: dict, out_dir: Path) -> tuple[dict[str, str], list[str]]:
    """Rebuild the exact PDFs from stored HTML. Fallback: if Chromium is missing, save the HTML."""
    out_dir.mkdir(parents=True, exist_ok=True)
    files, problems = {}, []
    jobs = [r for r in w["apps"] if _col(r, "cv_html")]
    if not jobs:
        return files, problems
    renderer = None
    try:
        from .tailor import Renderer

        renderer = Renderer().__enter__()
    except Exception as e:  # noqa: BLE001
        problems.append(f"PDF renderer unavailable ({type(e).__name__}); saved HTML instead")
    try:
        for r in jobs:
            day = (r["applied_at"] or "")[:10]
            stem = f"{day}_{_safe(r['company'], 24)}_{_safe(r['title'])}"
            try:
                if renderer:
                    (out_dir / f"{stem}.pdf").write_bytes(renderer.pdf(r["cv_html"]))
                    files[r["id"]] = f"{stem}.pdf"
                else:
                    (out_dir / f"{stem}.html").write_text(r["cv_html"], encoding="utf-8")
                    files[r["id"]] = f"{stem}.html"
            except Exception as e:  # noqa: BLE001
                problems.append(f"{r['company']}: {type(e).__name__}")
    finally:
        if renderer:
            renderer.__exit__(None, None, None)
    return files, problems


def run(tracker, out_root: str, now: datetime | None = None) -> tuple[str, str]:
    out = Path(out_root) / "weekly"
    w = build(tracker, now)
    files, problems = render_cvs(w, out / "cvs")
    write_csv(w, out / "applications.csv", files)
    title, md = render_markdown(w, files)
    if problems:
        md += "\n### Notes\n\n" + "\n".join(f"- {p}" for p in problems) + "\n"
    (Path(out_root) / "weekly_title.txt").write_text(title + "\n", encoding="utf-8")
    (Path(out_root) / "weekly.md").write_text(md + "\n", encoding="utf-8")
    return title, md
