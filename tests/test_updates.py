"""RCA classification, retry policy, run updates and check-ins (watchdog)."""

import json
from datetime import datetime, timedelta, timezone

import pytest

from jobpilot import rca, updates
from jobpilot.models import Job
from jobpilot.report import RunReport
from jobpilot.tracker import Tracker

CFG = {"daily_application_cap": 25}


@pytest.mark.parametrize(
    "note,category,retry",
    [
        ("captcha present", "captcha", False),
        ("unanswered required: Are you legally authorized? | Salary?", "missing_answer", False),
        ("filled, waiting for your submit (auto_submit off)", "not_submitted_by_design", False),
        ("submit button not found", "form_layout", True),
        ("submitted but no confirmation seen, check screenshot", "unconfirmed_submit", False),
        ("TimeoutError: page.goto: Timeout 45000ms exceeded", "timeout", True),
        ("Error: net::ERR_CONNECTION_RESET", "network", True),
        ("browser crashed: submit yourself", "browser", True),
        ("workday: submit yourself with the tailored CV", "portal_manual", False),
        ("cv: cannot fit on one page", "cv_overflow", False),
        ("something nobody expected", "unknown", True),
    ],
)
def test_classify(note, category, retry):
    r = rca.classify(note)
    assert (r.category, r.retry) == (category, retry)
    assert r.cause and r.fix


def test_missing_answer_names_the_questions():
    r = rca.classify("unanswered required: Do you need sponsorship?")
    assert "Do you need sponsorship?" in r.cause and "answers:" in r.fix


def _tracker_with_job(tmp_path, **kw):
    t = Tracker(str(tmp_path / "t.sqlite"))
    j = Job(company="Acme", title="AI Engineer", url="https://jobs.lever.co/acme/1", location="Bengaluru", **kw)
    t.upsert(j, "queued")
    return t, j


def test_transient_failure_retries_twice_then_hands_over(tmp_path):
    t, j = _tracker_with_job(tmp_path)
    for expected_status in ["new", "needs_review"]:  # never more than two tries
        out = t.record_outcome(j.id, "failed", "TimeoutError: page load")
        assert out["status"] == expected_status
    row = t.rows("needs_review")[0]
    assert row["attempts"] == 2 and "gave up after 2" in row["note"]


def test_non_retryable_goes_straight_to_review(tmp_path):
    t, j = _tracker_with_job(tmp_path)
    out = t.record_outcome(j.id, "needs_review", "captcha present")
    assert out["status"] == "needs_review" and out["category"] == "captcha"


def test_applied_clears_rca(tmp_path):
    t, j = _tracker_with_job(tmp_path)
    t.record_outcome(j.id, "failed", "TimeoutError")
    assert t.record_outcome(j.id, "applied", "submitted") is None
    assert (
        t.applied_today() == 1
        and t.rows("applied_on", (datetime.now(timezone.utc).date().isoformat(),))[0]["rca"] == ""
    )


def test_run_update_lists_applied_links_and_rca(tmp_path):
    t = Tracker(str(tmp_path / "t.sqlite"))
    report = RunReport("run")
    a = Job(company="Acme", title="AI Engineer", url="https://jobs.lever.co/acme/1", location="Bengaluru")
    b = Job(company="Beta", title="SDE2", url="https://jobs.ashbyhq.com/beta/2", location="Berlin")
    c = Job(company="Gamma", title="Backend", url="https://boards.greenhouse.io/g/3", location="Pune")
    for j in (a, b, c):
        t.upsert(j, "queued")
    t.record_outcome(a.id, "applied", "submitted")
    t.record_outcome(b.id, "needs_review", "unanswered required: Visa status?")
    t.record_outcome(c.id, "failed", "TimeoutError")
    title, md = updates.run_update(t, report, CFG)
    assert "applied 1, 2 not applied" in title and "today 1/25" in title
    assert "https://jobs.lever.co/acme/1" in md
    assert "Visa status?" in md and "answers:" in md
    assert "retrying next run" in md and "needs you" in md
    assert "1 will retry automatically" in md


def test_check_in_confirms_a_run_that_happened(tmp_path):
    t = Tracker(str(tmp_path / "t.sqlite"))
    now = datetime(2026, 12, 26, 3, 31, tzinfo=timezone.utc)  # 09:01 IST
    r = RunReport("run")
    r.started = datetime(2026, 12, 26, 3, 8, tzinfo=timezone.utc).isoformat(timespec="seconds")
    r.stage("apply").ok = 9
    t.add_run(r)
    title, md, alert = updates.status_update(t, "morning", CFG, now=now)
    assert not alert and "morning run ran" in title and "Applied in that run: 9" in md


def test_check_in_alerts_when_the_run_did_not_happen(tmp_path):
    t = Tracker(str(tmp_path / "t.sqlite"))
    now = datetime(2026, 12, 26, 3, 31, tzinfo=timezone.utc)
    yesterday = RunReport("run")
    yesterday.started = (now - timedelta(hours=13)).isoformat(timespec="seconds")
    t.add_run(yesterday)
    title, md, alert = updates.status_update(t, "morning", CFG, now=now)
    assert alert and "DID NOT RUN" in title and "Alert" in md


def test_check_in_ignores_test_runs(tmp_path):
    t = Tracker(str(tmp_path / "t.sqlite"))
    now = datetime(2026, 12, 26, 14, 37, tzinfo=timezone.utc)  # 20:07 IST
    dry = RunReport("dry-run")
    dry.started = datetime(2026, 12, 26, 14, 8, tzinfo=timezone.utc).isoformat(timespec="seconds")
    t.add_run(dry)
    assert updates.status_update(t, "evening", CFG, now=now)[2] is True


def test_write_creates_title_and_body(tmp_path):
    updates.write(str(tmp_path), "T", "M", name="status")
    assert (tmp_path / "status_title.txt").read_text() == "T\n"
    assert json.dumps((tmp_path / "status.md").read_text())


def test_report_times_follow_your_time_zone(monkeypatch):
    from datetime import datetime, timezone

    from jobpilot import updates

    monkeypatch.setenv("JOBPILOT_TZ", "Europe/Berlin")
    t = datetime(2027, 1, 15, 12, 0, tzinfo=timezone.utc)
    assert updates._ist_now(t).hour == 13 and updates._tzlabel(t) == "CET"
    monkeypatch.setenv("JOBPILOT_TZ", "Not/AZone")
    assert updates._ist_now(t).hour == 17  # bad setting falls back to India, never crashes
