"""Night batch (03:23, quiet) + evening run; pings only while awake."""

from datetime import datetime, timedelta, timezone

from jobpilot import slots, updates
from jobpilot.report import RunReport
from jobpilot.tracker import Tracker
from tests.test_core import job
from tests.test_updates import CFG


def test_india_plan():
    def at(utc_h):
        return slots.pick(datetime(2027, 1, 4, utc_h, 7, tzinfo=timezone.utc), "Asia/Kolkata")

    assert at(0) == ("run", "night")  # 05:37 IST fallback (the 03:23 Claude task normally did it)
    assert at(3) == ("status-night", "")  # 08:37
    assert at(6) == ("status-evening", "")  # 11:37: yesterday's evening run
    assert at(15) == ("run", "evening")  # 20:37 fallback
    assert at(18) == ("digest", "")  # 23:37 fallback
    assert at(21) == ("skip", "")  # 02:37: nothing, the night run starts at 03:23


def test_night_run_at_0323_counts_for_the_0837_check_in(tmp_path):
    t = Tracker(str(tmp_path / "t.sqlite"))
    r = RunReport("run")
    r.started = datetime(2027, 1, 3, 21, 53, tzinfo=timezone.utc).isoformat(timespec="seconds")  # 03:23 IST
    t.add_run(r)
    title, _, alert = updates.status_update(t, "night", CFG, now=datetime(2027, 1, 4, 3, 7, tzinfo=timezone.utc))
    assert not alert and "night run ran" in title


def test_a_missed_code_is_retried_once_and_only_that(tmp_path):
    t = Tracker(str(tmp_path / "t.sqlite"))
    j = job()
    t.upsert(j, "queued")
    t.record_outcome(j.id, "needs_review", "security code emailed; not received in time", clicked=True)
    assert t.db.execute("SELECT status FROM jobs WHERE id=?", (j.id,)).fetchone()["status"] == "new"
    t.record_outcome(j.id, "needs_review", "security code emailed; not received in time", clicked=True)
    assert t.db.execute("SELECT status FROM jobs WHERE id=?", (j.id,)).fetchone()["status"] == "needs_review"
    for note in ("security code entered; no resubmit button", "submitted? security code entered; resubmit unclear"):
        k = job(url=f"https://boards.greenhouse.io/x/jobs/{abs(hash(note))}")
        t.upsert(k, "queued")
        t.record_outcome(k.id, "needs_review", note, clicked=True)
        assert t.db.execute("SELECT status FROM jobs WHERE id=?", (k.id,)).fetchone()["status"] == "needs_review"


def test_night_run_keeps_room_for_the_evening(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from jobpilot import pipeline

    t = Tracker(str(tmp_path / "t.sqlite"))
    ctx = SimpleNamespace(tracker=t, cfg={"daily_application_cap": 25, "evening_reserve": 10}, profile_name="default")
    monkeypatch.setenv("JOBPILOT_SLOT", "night")
    assert pipeline._remaining(ctx) == 15
    monkeypatch.setenv("JOBPILOT_SLOT", "evening")
    assert pipeline._remaining(ctx) == 25


def test_code_requests_at_night_do_not_email_you(monkeypatch):
    from jobpilot.apply import code_relay

    monkeypatch.setenv("JOBPILOT_TZ", "Asia/Kolkata")
    assert not code_relay._awake(datetime(2027, 1, 3, 21, 53, tzinfo=timezone.utc))  # 03:23 IST
    assert code_relay._awake(datetime(2027, 1, 4, 13, 53, tzinfo=timezone.utc))  # 19:23 IST
    assert not code_relay._awake(datetime(2027, 1, 4, 16, 45, tzinfo=timezone.utc))  # 22:15 IST


def test_digest_counts_the_night_run_in_your_local_day(tmp_path, monkeypatch):
    monkeypatch.setenv("JOBPILOT_TZ", "Asia/Kolkata")
    t = Tracker(str(tmp_path / "t.sqlite"))
    r = RunReport("run")
    r.started = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(timespec="seconds")
    r.stage("fetch").error("lever:acme", "HTTP 500")
    t.add_run(r)
    from jobpilot.digest import _report_errors

    assert any("lever:acme" in e for e in _report_errors(None, t))
