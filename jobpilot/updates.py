"""Human-readable updates, posted as GitHub issues (which GitHub emails to you).

run_update     right after each apply run: applied in this run (with links), every miss with its
               RCA and whether it will be retried, and today's running total.
status_update  check-in at 09:01 / 20:07 IST: confirms the expected run happened (watchdog) and
               summarises the day so far.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path


def _zone():
    """Your time zone (IANA name in env JOBPILOT_TZ, set at the top of schedule.yml). Default India."""
    from zoneinfo import ZoneInfo

    try:
        return ZoneInfo(os.environ.get("JOBPILOT_TZ") or "Asia/Kolkata")
    except Exception:  # noqa: BLE001 - a typo in the setting must not break the reports
        return ZoneInfo("Asia/Kolkata")


class _LocalZone(tzinfo):
    """Resolves the configured zone at use time, so tests and runs can set JOBPILOT_TZ."""

    def utcoffset(self, dt):
        return _zone().utcoffset(dt.replace(tzinfo=None))

    def dst(self, dt):
        return _zone().dst(dt.replace(tzinfo=None))

    def tzname(self, dt):
        return _zone().tzname(dt.replace(tzinfo=None) if dt else datetime.now())

    def fromutc(self, dt):
        return dt.replace(tzinfo=None).replace(tzinfo=timezone.utc).astimezone(_zone()).replace(tzinfo=self)


IST = _LocalZone()  # name kept for compatibility: it is YOUR time zone, India by default


def _tzlabel(dt: datetime | None = None) -> str:
    return (dt or datetime.now(timezone.utc)).astimezone(_zone()).tzname() or "local"


SLOTS = {"morning": "08:37", "evening": "19:37"}


def _ist_now(now: datetime | None = None) -> datetime:
    return (now or datetime.now(timezone.utc)).astimezone(IST)


def _link(r) -> str:
    return f"[{r['company']}: {r['title']}]({r['url']})"


def _rca_lines(rows) -> list[str]:
    out = []
    for r in rows:
        try:
            rca = json.loads(r["rca"] or "{}")
        except (ValueError, TypeError):
            rca = {}
        retry = "retrying next run" if r["status"] == "new" else "needs you"
        out.append(
            f"- {_link(r)}  \n  **Why:** {rca.get('cause', r['note'] or 'unknown')}  \n"
            f"  **Fix:** {rca.get('fix', '-')}  \n  _attempt {r['attempts'] or 1}, {retry}_"
        )
    return out


def _profile_of(r) -> str:
    return ((r["profile"] if "profile" in r.keys() else "") or "").strip()


def _applied_lines(rows) -> list[str]:
    """Numbered links; grouped under a profile heading when more than one profile is in use."""
    named = sorted({_profile_of(r) for r in rows} - {"", "default"})
    if len(named) <= 1:
        return [f"{i}. {_link(r)} ({r['location'] or r['market']})" for i, r in enumerate(rows, 1)]
    out = []
    for prof in named + [""]:
        group = [r for r in rows if (_profile_of(r) == prof) if prof] or (
            [r for r in rows if _profile_of(r) in ("", "default")] if not prof else []
        )
        if not group:
            continue
        prof = prof or "other"
        out += (
            [f"**{prof}** ({len(group)})", ""]
            + [f"{i}. {_link(r)} ({r['location'] or r['market']})" for i, r in enumerate(group, 1)]
            + [""]
        )
    return out


def run_update(tracker, report, cfg: dict) -> tuple[str, str]:
    since = report.started
    applied = tracker.rows("applied_since", (since,))
    missed = tracker.rows("missed_since", (since,))
    today = _ist_now().date().isoformat()
    total_today = tracker.applied_today()
    cap = cfg["daily_application_cap"]
    import os

    slot = os.environ.get("JOBPILOT_SLOT") or ("morning" if _ist_now().hour < 14 else "evening")
    delay = ""
    if slot in SLOTS:
        hh, mm = map(int, SLOTS[slot].split(":"))
        started = datetime.fromisoformat(report.started).astimezone(IST)
        due = started.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if due > started + timedelta(hours=6):  # slot belongs to the previous day (e.g. evening run after midnight)
            due -= timedelta(days=1)
        late = int((started - due).total_seconds() // 60)
        if late >= 20:
            delay = f"scheduled {SLOTS[slot]} {_tzlabel()}, started {started:%H:%M} {_tzlabel()}: GitHub delayed it {late // 60}h {late % 60}m"
    title = (
        f"jobpilot {today} {slot} run: applied {len(applied)}, {len(missed)} not applied (today {total_today}/{cap})"
    )
    md = [
        f"# {slot.capitalize()} run, {_ist_now():%d %b %Y %H:%M} {_tzlabel()}",
        "",
        f"**Applied this run:** {len(applied)} | **Not applied:** {len(missed)} | "
        f"**Applied today so far:** {total_today} of {cap}",
        "",
    ]
    if delay:
        md.insert(2, f"_{delay}_")
        md.insert(3, "")
    md += ["## Applied", ""] + (_applied_lines(applied) or ["_none this run_"]) + [""]
    if missed:
        retrying = sum(1 for r in missed if r["status"] == "new")
        md += (
            [f"## Not applied: root cause and fix ({retrying} will retry automatically)", ""]
            + _rca_lines(missed)
            + [""]
        )
    errs = [f"- {s.name}: {e['item']}: {e['error']} {e['at']}".rstrip() for s in report.stages for e in s.errors]
    if errs:
        md += ["## Pipeline errors contained (run continued)", ""] + errs[:20] + [""]
    return title, "\n".join(md)


def status_update(tracker, slot: str, cfg: dict, now: datetime | None = None) -> tuple[str, str, bool]:
    """Returns (title, markdown, alert). alert=True if the expected run did not happen."""
    now_ist = _ist_now(now)
    today = now_ist.date().isoformat()
    runs = [r for r in tracker.runs_on(today) if r["mode"] == "run"]
    if not runs:  # runs are stored with UTC timestamps; early IST mornings can still be the previous UTC date
        runs = [
            r
            for r in tracker.runs_on((now_ist - timedelta(hours=6)).astimezone(timezone.utc).date().isoformat())
            if r["mode"] == "run"
        ]
    hh, mm = map(int, SLOTS[slot].split(":"))
    expected = now_ist.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if expected > now_ist:  # GitHub started this check-in after midnight: the slot was yesterday's
        expected -= timedelta(days=1)
        runs += [r for r in tracker.runs_on((expected - timedelta(hours=6)).date().isoformat()) if r["mode"] == "run"]
    happened = [
        r
        for r in runs
        if datetime.fromisoformat(r["started"]).astimezone(IST)
        >= expected - timedelta(minutes=45)  # on-time runs start ~15 min early
    ]
    alert = not happened
    applied_today = tracker.applied_today()
    review = tracker.rows("needs_review")
    retry = tracker.rows("backlog")
    cap = cfg["daily_application_cap"]
    state = "DID NOT RUN" if alert else "ran"
    title = f"jobpilot check-in {now_ist:%d %b %H:%M}: {slot} run {state}, applied today {applied_today}/{cap}"
    md = [f"# Check-in, {now_ist:%d %b %Y %H:%M} {_tzlabel()}", ""]
    if alert:
        md += [
            f"**Alert:** the {slot} run (due {SLOTS[slot]} {_tzlabel()}) has not completed. GitHub sometimes delays or "
            "skips scheduled runs; the next scheduled run continues automatically, and anything missed stays in "
            "the backlog. Run log: Actions tab.",
            "",
        ]
    else:
        last = happened[-1]
        stage = {s["name"]: s for s in last["stages"]}
        md += [
            f"The {slot} run started {datetime.fromisoformat(last['started']).astimezone(IST):%H:%M} {_tzlabel()} and finished.",
            "",
        ]
        applies = [s for n, s in stage.items() if n == "apply" or n.startswith("apply:")]
        if applies:
            md += [
                f"Applied in that run: {sum(s['ok'] for s in applies)}, contained errors: "
                f"{sum(len(s['errors']) for s in last['stages'])}",
                "",
            ]
    md += [
        f"**Applied today:** {applied_today} of {cap}  ",
        f"**Waiting for your click:** {len(review)}  ",
        f"**Queued for automatic retry / next run:** {len(retry)}",
        "",
    ]
    applied_rows = tracker.rows("applied_on", (datetime.now(timezone.utc).date().isoformat(),))
    if applied_rows:
        md += ["## Applied today", ""] + _applied_lines(applied_rows) + [""]
    return title, "\n".join(md), alert


def write(out_dir: str, title: str, md: str, name: str = "update") -> None:
    p = Path(out_dir)
    p.mkdir(parents=True, exist_ok=True)
    (p / f"{name}_title.txt").write_text(title + "\n", encoding="utf-8")
    (p / f"{name}.md").write_text(md + "\n", encoding="utf-8")
