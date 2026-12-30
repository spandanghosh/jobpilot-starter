"""CAPTCHA detection (visible challenges only), one-time requeue, delay labels, full cold emails."""

import json
from datetime import datetime, timezone

import pytest

from jobpilot import digest, updates
from jobpilot.apply import challenge
from jobpilot.models import Job
from jobpilot.report import RunReport
from jobpilot.tracker import Tracker

INVISIBLE = """<form><input id=first_name></form>
<script src="https://www.google.com/recaptcha/api.js"></script>
<div class="grecaptcha-badge" style="width:256px;height:60px"></div>
<iframe src="https://www.google.com/recaptcha/api2/anchor?k=x&size=invisible" style="width:256px;height:60px"></iframe>
<iframe src="https://www.google.com/recaptcha/api2/bframe?k=x" style="width:0;height:0;visibility:hidden"></iframe>"""
CHECKBOX = """<form></form><iframe src="https://www.google.com/recaptcha/api2/anchor?k=x&size=normal"
 style="width:304px;height:78px"></iframe>"""
PUZZLE = """<form></form><iframe src="https://www.google.com/recaptcha/api2/bframe?k=x" style="width:400px;height:580px"></iframe>"""
EMAIL_CODE = """<p>We sent a code to your email. Enter the code to finish.</p>
<input name="security_code" placeholder="Verification code" style="width:200px;height:30px">"""


@pytest.fixture()
def page():
    pw_mod = pytest.importorskip("playwright.sync_api")
    try:
        pw = pw_mod.sync_playwright().start()
        browser = pw.chromium.launch()
    except Exception as e:  # noqa: BLE001
        pytest.skip(f"chromium unavailable: {e}")
    pg = browser.new_page()
    pg.route("**/*", lambda route: route.abort() if not route.request.url.startswith("data:") else route.continue_())
    yield pg
    browser.close()
    pw.stop()


def test_invisible_recaptcha_does_not_block(page):
    page.set_content(INVISIBLE)
    ch = challenge(page)
    assert "recaptcha" in ch["scripts"] and ch["invisible"] is True
    assert ch["interactive"] == []  # the old check stopped here on every form


@pytest.mark.parametrize(
    "html,kind",
    [
        (CHECKBOX, "recaptcha checkbox"),
        (PUZZLE, "recaptcha picture challenge"),
        (EMAIL_CODE, "email verification code"),
    ],
)
def test_visible_challenges_block(page, html, kind):
    page.set_content(html)
    assert kind in challenge(page)["interactive"]


def test_false_positive_captcha_jobs_are_requeued_once(tmp_path):
    db = str(tmp_path / "t.sqlite")
    t = Tracker(db)
    j = Job(company="Acme", title="AI Engineer", url="https://jobs.lever.co/acme/1")
    t.upsert(j, "queued")
    t.db.execute("DELETE FROM meta")  # simulate a database from before the fix
    t.db.commit()
    t.record_outcome(j.id, "needs_review", "captcha present")
    t.close()
    t2 = Tracker(db)  # opening it applies the one-time fix
    row = t2.db.execute("SELECT status, attempts, note FROM jobs").fetchone()
    assert row["status"] == "new" and row["attempts"] == 0 and "false positive" in row["note"]
    t2.record_outcome(j.id, "needs_review", "captcha challenge shown: recaptcha checkbox")
    t2.close()
    assert Tracker(db).status_of(j.id) == "needs_review"  # real challenges later are not requeued again


def test_run_update_names_the_slot_and_shows_github_delay(tmp_path, monkeypatch):
    monkeypatch.setenv("JOBPILOT_SLOT", "evening")
    t = Tracker(str(tmp_path / "t.sqlite"))
    r = RunReport("run")
    r.started = datetime(2025, 12, 25, 19, 44, tzinfo=timezone.utc).isoformat(timespec="seconds")  # 01:14 IST
    title, md = updates.run_update(t, r, {"daily_application_cap": 25})
    assert "evening run" in title
    assert "scheduled 19:37 IST, started 01:14 IST: GitHub delayed it 5h 37m" in md


def test_nightly_email_contains_full_cold_email_drafts(tmp_path):
    t = Tracker(str(tmp_path / "t.sqlite"))
    drafts = [
        {
            "company": "Acme",
            "job_title": "AI Engineer",
            "email": "",
            "subject": "AI Engineer at Acme",
            "body": "Hi there,\n\nI applied for the AI Engineer role...\n\nThanks",
            "role": "",
            "confidence": "none",
            "draft_path": "x.eml",
            "search_links": [
                {
                    "role": "engineering manager",
                    "linkedin": "https://www.linkedin.com/search/results/people/?keywords=Acme",
                }
            ],
        }
    ]
    digest.write(t, drafts, tmp_path)
    md = (tmp_path / "summary.md").read_text()
    assert "Cold-email drafts" in md and "I applied for the AI Engineer role" in md
    assert "linkedin.com/search" in md and "**Subject:** AI Engineer at Acme" in md
    assert json.dumps(md)
