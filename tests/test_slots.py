"""Every-3-hours wake-up -> the right job in the user's local time, in any time zone."""

from datetime import datetime, timedelta, timezone

import pytest

from jobpilot import slots


def day_plan(tz: str, day: datetime) -> dict:
    """What each of the 8 ticks (at :07 UTC) does on that UTC day."""
    out = {}
    for h in range(0, 24, 3):
        t = day.replace(hour=h, minute=7, tzinfo=timezone.utc)
        mode, slot = slots.pick(t, tz)
        if mode != "skip":
            out[f"{mode}:{slot}" if slot else mode] = t.astimezone(slots.ZoneInfo(tz)).strftime("%H:%M")
    return out


@pytest.mark.parametrize(
    "tz", ["Asia/Kolkata", "Europe/Berlin", "America/New_York", "Australia/Sydney", "Asia/Kathmandu"]
)
def test_each_job_happens_exactly_once_a_day_in_local_time(tz):
    monday = datetime(2027, 1, 4)
    # a run can land just after UTC midnight; look at two UTC days and count per local date
    seen: dict = {}
    for d in (monday, monday + timedelta(days=1)):
        for h in range(0, 24, 3):
            t = d.replace(hour=h, minute=7, tzinfo=timezone.utc)
            mode, slot = slots.pick(t, tz)
            local = t.astimezone(slots.ZoneInfo(tz))
            if mode in ("run",):
                seen.setdefault((local.date(), slot), []).append(local.hour)
    per_day = {}
    for (date, slot), hours in seen.items():
        assert len(hours) == 1, (tz, date, slot, hours)
        per_day.setdefault(date, set()).add(slot)
    assert any(v == {"night", "evening"} for v in per_day.values())
    for (_date, slot), (hour,) in seen.items():
        assert (5 <= hour < 8) if slot == "night" else (20 <= hour < 23)


def test_india_times_are_close_to_the_old_ones():
    plan = day_plan("Asia/Kolkata", datetime(2027, 1, 3))  # a Sunday
    assert plan["run:night"] == "05:37" and plan["run:evening"] == "20:37"  # fallbacks for the Claude tasks
    assert plan["status-night"] == "08:37" and plan["digest"] == "23:37" and plan["weekly"] == "14:37"


def test_weekly_only_on_sunday_and_daylight_saving_keeps_the_runs():
    assert "weekly" not in day_plan("Asia/Kolkata", datetime(2027, 1, 4))
    for day in (datetime(2027, 3, 28), datetime(2027, 10, 31)):  # Europe's clock changes
        plan = day_plan("Europe/Berlin", day)
        assert "run:night" in plan and "run:evening" in plan


def test_time_zone_comes_from_the_setup_form_then_the_workflow(tmp_path):
    assert slots.local_zone(tmp_path, {}) == "Asia/Kolkata"
    assert slots.local_zone(tmp_path, {"JOBPILOT_TZ": "Europe/Dublin"}) == "Europe/Dublin"
    assert slots.local_zone(tmp_path, {"JOBPILOT_TZ": "Mars/Base"}) == "Asia/Kolkata"
    (tmp_path / "me").mkdir()
    (tmp_path / "me" / "identity.yaml").write_text("identity: {}\ntimezone: America/New_York\n")
    assert slots.local_zone(tmp_path, {"JOBPILOT_TZ": "Europe/Dublin"}) == "America/New_York"
    (tmp_path / "me" / "identity.yaml").write_text("timezone: $(rm -rf /)\n")
    assert slots.local_zone(tmp_path, {}) == "Asia/Kolkata"


@pytest.mark.parametrize("late_min", [0, 1, 60, 150, 172])
def test_a_late_start_still_does_the_job_of_its_own_tick(late_min):
    tick = datetime(2027, 1, 4, 18, 7, tzinfo=timezone.utc)  # 23:37 IST: the daily email
    started = tick + timedelta(minutes=late_min)
    assert slots.tick_time(started) == tick
    assert slots.pick(slots.tick_time(started), "Asia/Kolkata") == ("digest", "")


def test_tick_time_just_before_the_next_tick():
    assert slots.tick_time(datetime(2027, 1, 4, 3, 6, tzinfo=timezone.utc)).hour == 0
    assert slots.tick_time(datetime(2027, 1, 4, 3, 7, tzinfo=timezone.utc)).hour == 3
