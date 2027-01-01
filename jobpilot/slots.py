"""Which job a scheduled tick should do, in YOUR local time (no workflow file editing needed).

The workflow wakes every 3 hours (at :07 UTC). Each 3-hour window of your day gets exactly one tick,
so the plan below works in any time zone:

    05-08  night run (fallback)      08-11  night check-in       11-14  evening check-in
    14-17  weekly report (Sundays)   20-23  evening run          23-02  daily email (fallback)
    other windows: nothing (the runner stops after a few seconds). The night run itself is started
    at 03:23 by a Claude scheduled task that also relays security codes; the fallback only runs if
    that didn't happen.

Your time zone is `timezone:` in me/identity.yaml (the setup form writes it from your city), else the
workflow's JOBPILOT_TZ, else India time. Standard library only: this runs before anything is installed.

    python jobpilot/slots.py            -> prints  mode=<...> slot=<...> tz=<...>
"""

from __future__ import annotations

import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_TZ = "Asia/Kolkata"

# (first local hour of the window, mode, slot); windows are 3 hours long
PLAN = [
    (5, "run", "night"),  # fallback only: a Claude scheduled task starts the night run at 03:23 with the relay
    (8, "status-night", ""),
    (11, "status-evening", ""),  # yesterday's evening run
    (14, "weekly", ""),  # Sundays only
    (20, "run", "evening"),
    (23, "digest", ""),  # fallback only: the evening task sends the daily email ~20:45
]


def local_zone(root: Path = Path("."), env: dict | None = None) -> str:
    env = os.environ if env is None else env
    ident = root / "me" / "identity.yaml"
    if ident.exists():
        m = re.search(
            r"^timezone:\s*['\"]?([A-Za-z_]+(?:/[A-Za-z_+\-]+){0,2})['\"]?\s*$", ident.read_text(encoding="utf-8"), re.M
        )
        if m and _valid(m.group(1)):
            return m.group(1)
    tz = (env.get("JOBPILOT_TZ") or "").strip()
    return tz if _valid(tz) else DEFAULT_TZ


def _valid(name: str) -> bool:
    try:
        ZoneInfo(name)
        return bool(name)
    except (ZoneInfoNotFoundError, ValueError):
        return False


def pick(now_utc: datetime, tz: str) -> tuple[str, str]:
    """(mode, slot) for a scheduled tick at now_utc; mode 'skip' when this window has nothing to do."""
    local = now_utc.astimezone(ZoneInfo(tz))
    for start, mode, slot in PLAN:
        if (local.hour - start) % 24 < 3:
            if mode == "weekly" and local.weekday() != 6:
                return "skip", ""
            return mode, slot
    return "skip", ""


def tick_time(now_utc: datetime) -> datetime:
    """The scheduled tick this run belongs to (ticks at hh:07 UTC, hh = 0, 3, 6 ... 21). GitHub often
    starts runs late; a late start still does the job of the tick that started it (delays under 3h)."""
    t = (now_utc - timedelta(minutes=7)).replace(minute=7, second=0, microsecond=0)
    return t - timedelta(hours=t.hour % 3)


def main() -> int:
    tz = local_zone()
    mode, slot = pick(tick_time(datetime.now(timezone.utc)), tz)
    print(f"mode={mode}\nslot={slot or 'manual'}\ntz={tz}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
