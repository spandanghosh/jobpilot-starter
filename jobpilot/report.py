"""Run report: every stage records what it did and every error it contained, so a failed
run says exactly where it broke (out/run_report.json, GitHub step summary, nightly issue)."""

from __future__ import annotations

import json
import os
import traceback
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path


@dataclass
class StageResult:
    name: str
    ok: int = 0
    skipped: int = 0
    errors: list[dict] = field(default_factory=list)
    fatal: str = ""
    notes: list[str] = field(default_factory=list)

    def error(self, item: str, exc: BaseException | str) -> None:
        if isinstance(exc, BaseException):
            msg = f"{type(exc).__name__}: {str(exc)[:200]}"
            where = traceback.extract_tb(exc.__traceback__)[-1] if exc.__traceback__ else None
            loc = f"{Path(where.filename).name}:{where.lineno}" if where else ""
        else:
            msg, loc = str(exc), ""
        self.errors.append({"item": item[:120], "error": msg, "at": loc})


@dataclass
class RunReport:
    mode: str
    started: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds"))
    stages: list[StageResult] = field(default_factory=list)

    def stage(self, name: str) -> StageResult:
        s = StageResult(name)
        self.stages.append(s)
        return s

    @property
    def fatal(self) -> bool:
        return any(s.fatal for s in self.stages)

    def summary_line(self) -> str:
        parts = [
            f"{s.name}: {s.ok} ok"
            + (f", {len(s.errors)} errors" if s.errors else "")
            + (f" [FATAL: {s.fatal}]" if s.fatal else "")
            for s in self.stages
        ]
        return f"jobpilot {self.mode} | " + " | ".join(parts)

    def write(self, out_dir: str) -> str:
        Path(out_dir).mkdir(parents=True, exist_ok=True)
        path = Path(out_dir) / "run_report.json"
        path.write_text(
            json.dumps(
                {
                    "mode": self.mode,
                    "started": self.started,
                    "fatal": self.fatal,
                    "stages": [s.__dict__ for s in self.stages],
                },
                indent=1,
            )
        )
        step = os.environ.get("GITHUB_STEP_SUMMARY")
        if step:
            from .trace import current

            mask = current().mask
            errors = [(s, e) for s in self.stages for e in s.errors[:20]]
            with open(step, "a", encoding="utf-8") as f:
                f.write(f"### Stages\n\n`{mask(self.summary_line())}`\n\n")
                for s, e in errors:  # errors stay visible; the long note lists fold away
                    first = next((ln for ln in str(e["error"]).splitlines() if ln.strip()), "")
                    f.write(f"- **{s.name} error** `{e['at']}` {mask(e['item'])}: {mask(first)}\n")
                notes = [(s.name, n) for s in self.stages for n in s.notes]
                if notes:
                    f.write(f"\n<details><summary>Stage notes ({len(notes)})</summary>\n\n")
                    for name, n in notes:
                        f.write(f"- {name}: {mask(n)}\n")
                    f.write("\n</details>\n")
        return str(path)
