"""Job-by-job trace of a run: what happened to every job, in order, so a run can be debugged from
the GitHub Actions page.

  trace.start(out_dir, secrets)  -> new tracer; out/trace.jsonl is rewritten (one JSON object per event)
  trace.event(job, step, status, detail, **fields)
                                 -> one event, written at once (a crash still leaves the trace) and
                                    logged as "[Company | Title] step status: detail"
  trace.render_summary(...)      -> Markdown for $GITHUB_STEP_SUMMARY: header + one timeline per job

Privacy: every string that enters the trace or a jobpilot log line passes through mask(): email
addresses, phone numbers, security codes and the user's contact values never leave the process.
"""

from __future__ import annotations

import json
import logging
import os
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

log = logging.getLogger("jobpilot.trace")

# ------------------------------------------------------------------------------------------ masking
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_NUMBERISH = re.compile(r"(?<!\w)\+?\d[\d\s().-]{5,}\d(?!\w)")  # phone numbers, long ids, codes (dates handled below)
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}|\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}")
_CODE = re.compile(
    r"(?i)(\b(?:security|verification)?\s*code\b(?:\W+[A-Za-z]{1,4}(?=\W)){0,3}\W{0,3})([A-Za-z0-9]{4,10})\b"
)
CONTACT_KEYS = (
    "email",
    "phone",
    "first_name",
    "last_name",
    "full_name",
    "name",
    "linkedin",
    "website",
    "github",
    "address",
    "city",
    "postal_code",
    "location",
)


def _number(m: re.Match) -> str:
    t = m.group(0)
    if _DATE.fullmatch(t.strip()):
        return t
    return "[number]" if sum(c.isdigit() for c in t) >= 7 else t


def mask(text, secrets=()) -> str:
    """Hide emails, phone numbers / long digit runs (8-digit codes included), anything after the word
    'code', and every exact secret value (contact details, a received code)."""
    t = "" if text is None else str(text)
    for s in sorted({str(s) for s in secrets if s and len(str(s)) >= 3}, key=len, reverse=True):
        t = re.sub(rf"(?<!\w){re.escape(s)}(?!\w)", "[contact]", t, flags=re.I)  # 'Sam', not 'Initech'
    t = _EMAIL.sub("[email]", t)
    t = _CODE.sub(lambda m: m.group(1) + ("[code]" if any(c.isdigit() for c in m.group(2)) else m.group(2)), t)
    return _NUMBERISH.sub(_number, t)


def contact_values(*dicts) -> set[str]:
    out: set[str] = set()
    for d in dicts:
        for k in CONTACT_KEYS:
            v = (d or {}).get(k)
            if isinstance(v, str) and len(v.strip()) >= 3:
                out.add(v.strip())
                if k == "phone":
                    out.add(re.sub(r"\D", "", v))  # the same number written without spaces or +
    return out


def short_error(e) -> str:
    """'TimeoutError: ElementHandle.click: Timeout 30000ms exceeded.' instead of Playwright's call log."""
    msg = f"{type(e).__name__}: {e}" if isinstance(e, BaseException) else str(e)
    first = next((ln.strip() for ln in msg.splitlines() if ln.strip()), "")
    return first[:220]


# ------------------------------------------------------------------------------------------ tracer
def job_label(job) -> str:
    return f"{getattr(job, 'company', '') or '?'} | {(getattr(job, 'title', '') or '?')[:70]}"


class Tracer:
    def __init__(self, path: str | Path | None = None, secrets=()):
        self.path = Path(path) if path else None
        self.secrets: set[str] = {str(s) for s in secrets if s}
        self.events: list[dict] = []
        self.current: str = ""  # label of the job being worked on (prefix for library log lines)
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text("", encoding="utf-8")

    def secret(self, value) -> None:
        if value and len(str(value)) >= 3:
            self.secrets.add(str(value))

    def mask(self, text) -> str:
        return mask(text, self.secrets)

    def _clean(self, v):
        if isinstance(v, str):
            return self.mask(v)
        if isinstance(v, dict):
            return {self.mask(k): self._clean(x) for k, x in v.items()}
        if isinstance(v, (list, tuple)):
            return [self._clean(x) for x in v]
        return v

    def event(self, job, step: str, status: str, detail: str = "", **fields) -> dict:
        ev = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "job": getattr(job, "id", "") or "",
            "company": getattr(job, "company", "") or "",
            "title": getattr(job, "title", "") or "",
            "profile": getattr(job, "profile", "") or "",
            "step": step,
            "status": status,
            "detail": detail,
            **fields,
        }
        ev = {k: (v if k in ("ts", "job") else self._clean(v)) for k, v in ev.items()}  # ids stay as they are
        self.events.append(ev)
        if self.path:
            try:
                with self.path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(ev, ensure_ascii=False, default=str) + "\n")
            except OSError as e:
                log.debug("trace not written: %s", e)
        line = f"{step} {status}" + (f": {ev['detail'][:300]}" if ev["detail"] else "")
        log.info(line, extra={"job_label": job_label(job)})
        return ev


_CURRENT = Tracer()


def start(out_dir: str | Path | None, secrets=()) -> Tracer:
    global _CURRENT
    _CURRENT = Tracer(Path(out_dir) / "trace.jsonl" if out_dir else None, secrets)
    return _CURRENT


def current() -> Tracer:
    return _CURRENT


def event(job, step: str, status: str, detail: str = "", **fields) -> dict:
    return _CURRENT.event(job, step, status, detail, **fields)


class working_on:  # noqa: N801 - used as `with trace.working_on(job):`
    """Library log lines inside the block get the job's prefix."""

    def __init__(self, job):
        self.label = job_label(job)

    def __enter__(self):
        self.prev, _CURRENT.current = _CURRENT.current, self.label
        return self

    def __exit__(self, *exc):
        _CURRENT.current = self.prev


class JobLogFilter(logging.Filter):
    """Masks every jobpilot log line and prefixes it with the job it belongs to."""

    def filter(self, record: logging.LogRecord) -> bool:
        if not record.name.startswith("jobpilot"):
            return True
        try:
            msg = record.getMessage()
        except Exception:  # noqa: BLE001
            return True
        label = getattr(record, "job_label", "") or _CURRENT.current
        record.msg, record.args = (f"[{label}] " if label else "") + _CURRENT.mask(msg), None
        return True


def setup_logging() -> None:
    """Short console lines; library chatter (HTTP clients, asyncio) only from WARNING up."""
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname).1s %(message)s", "%H:%M:%S"))
    handler.addFilter(JobLogFilter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(logging.INFO)
    for noisy in (
        "urllib3",
        "requests",
        "httpx",
        "httpcore",
        "asyncio",
        "playwright",
        "PIL",
        "fontTools",
        "weasyprint",
    ):
        logging.getLogger(noisy).setLevel(logging.WARNING)


# ------------------------------------------------------------------------------------------ summary
ICON = {"applied": "✅", "needs_review": "🟡", "failed": "❌", "skipped": "⏭️", "new": "↩️"}
STEP_TEXT = {
    "picked": "picked",
    "cv": "CV",
    "form": "form",
    "fill": "filled",
    "submit": "submitted",
    "code": "security code",
}


def scheduled_time(cron: str, started: datetime) -> datetime | None:
    """The cron slot this run belongs to: the latest 'M H * * *' time at or before the start."""
    parts = (cron or "").split()
    if len(parts) != 5 or not (parts[0].isdigit() and parts[1].isdigit()):
        return None
    t = started.replace(hour=int(parts[1]), minute=int(parts[0]), second=0, microsecond=0)
    return t if t <= started else t - timedelta(days=1)


def _hm(td: timedelta) -> str:
    mins = int(td.total_seconds() // 60)
    return f"{mins // 60} h {mins % 60:02d} min" if mins >= 60 else f"{mins} min"


def _md(t) -> str:
    return str(t).replace("<", "&lt;").replace(">", "&gt;").replace("\n", " ").replace("|", "\\|")


def _by_job(events: list[dict]) -> list[list[dict]]:
    order: dict[str, list[dict]] = {}
    for ev in events:
        order.setdefault(ev.get("job") or f"{ev.get('company')}|{ev.get('title')}", []).append(ev)
    return list(order.values())


def _step_text(ev: dict) -> str:
    step, status, d = ev["step"], ev["status"], ev.get("detail", "")
    if step == "picked":
        return f"picked ({d})" if d else "picked"
    if step == "cv":
        return "CV made" if status == "ok" else f"CV {status}" + (f" ({d})" if d else "")
    if step == "form" and status == "read":
        return f"form read ({d})"
    if step == "fill":
        return f"filled {d}" if d else "filled"
    if step == "submit":
        return "submitted"
    if step == "code":
        return f"security code {status}" + (f" ({d})" if d else "")
    return f"{STEP_TEXT.get(step, step)} {status}" + (f" ({d})" if d else "")


# the stage a job was in when it stopped, from the last step it completed
_NEXT = {"picked": "cv", "cv": "apply", "form": "apply", "fill": "apply", "submit": "apply", "code": "apply"}
STEP_TEXT["apply"] = "apply"


def _job_md(n: int, evs: list[dict], multi_profile: bool) -> str:
    first = evs[0]
    outcome = next((e for e in reversed(evs) if e["step"] == "outcome"), None)
    steps = [e for e in evs if e["step"] != "outcome"]
    status = outcome["status"] if outcome else "unfinished"
    head = f"{n}. {ICON.get(status, '⚪')} **{_md(first['company'])} \\| {_md(first['title'])}**"
    if multi_profile and first.get("profile"):
        head += f" · _{_md(first['profile'])}_"
    reason = (outcome or {}).get("detail", "") or "no outcome recorded (the run stopped while on this job)"
    reason, _, answers = reason.partition(" | answers: ")
    where = (outcome or {}).get("stage") or _NEXT.get(steps[-1]["step"] if steps else "", "")
    verdict = f"**{status}**"
    if status in ("failed", "needs_review", "unfinished") and where:
        verdict += f" at {STEP_TEXT.get(where, where)}"
    timeline = " → ".join([_md(_step_text(e)) for e in steps] + [f"{verdict}: {_md(reason)}"])
    out = f"{head}  \n   {timeline}\n"
    if answers:
        out += f"   <details><summary>answers</summary>{_md(answers)}</details>\n"
    return out


def render_summary(
    events: list[dict], mode: str, started: str, slot: str = "", schedule: str = "", totals: dict | None = None
) -> str:
    try:
        st = datetime.fromisoformat(started)
    except (TypeError, ValueError):
        st = datetime.now(timezone.utc)
    sched = scheduled_time(schedule, st)
    jobs = _by_job(events)
    outcomes = Counter(next((e["status"] for e in reversed(j) if e["step"] == "outcome"), "unfinished") for j in jobs)
    cvs = sum(1 for e in events if e["step"] == "cv" and e["status"] == "ok")
    lines = [f"## jobpilot {mode}" + (f" · {slot}" if slot else ""), "", "| | |", "|---|---|"]
    lines.append(f"| Mode | {_md(mode)} |")
    if slot:
        lines.append(f"| Slot | {_md(slot)} |")
    if sched:
        late = st - sched
        lines.append(f"| Scheduled | {sched:%Y-%m-%d %H:%M} UTC (`{_md(schedule)}`) |")
        lines.append(f"| Started | {st:%Y-%m-%d %H:%M} UTC ({_hm(late)} after the schedule) |")
    else:
        lines.append(f"| Started | {st:%Y-%m-%d %H:%M} UTC ({'manual' if not schedule else _md(schedule)}) |")
    tot = dict(totals or {})
    tot.update(picked=len(jobs), **{"CVs": cvs})
    for k in ("applied", "needs_review", "failed", "skipped", "new", "unfinished"):
        if outcomes.get(k):
            tot[{"new": "back to backlog", "needs_review": "needs review"}.get(k, k)] = outcomes[k]
    lines.append("| Totals | " + " · ".join(f"{k} {v}" for k, v in tot.items()) + " |")
    lines += ["", f"### Jobs ({len(jobs)})", ""]
    if not jobs:
        lines.append("_No job was picked in this run._")
    multi = len({j[0].get("profile") for j in jobs}) > 1
    lines += [_job_md(i, j, multi) for i, j in enumerate(jobs, 1)]
    return "\n".join(lines) + "\n"


def write_summary(md: str, env=None) -> bool:
    step = (env if env is not None else os.environ).get("GITHUB_STEP_SUMMARY")
    if not step:
        return False
    with open(step, "a", encoding="utf-8") as f:
        f.write(md + "\n")
    return True
