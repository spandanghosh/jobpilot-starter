"""Job-by-job run trace: masking, the JSONL writer, the run-summary Markdown and pipeline wiring."""

import json
import logging
from datetime import datetime, timezone

from jobpilot import pipeline, trace
from jobpilot.models import Job

FAKE_IDENTITY = {"first_name": "Sam", "last_name": "Lee", "email": "sam.lee@example.com", "phone": "+91 99999 00000"}


def _job(company="Acme", title="AI Engineer", n=1):
    j = Job(company=company, title=title, url=f"https://boards.greenhouse.io/acme/jobs/{n}", ats="greenhouse")
    j.score, j.tier, j.market = 77.4, "A", "india"
    return j


# ------------------------------------------------------------------ masking
def test_mask_hides_phone_email_and_8_digit_code():
    out = trace.mask("call +91 98765 43210 or mail someone.else@corp.example.org, code 12345678; again 87654321")
    assert "98765" not in out and "43210" not in out and "[number]" in out
    assert "someone.else" not in out and "[email]" in out
    assert "12345678" not in out and "87654321" not in out


def test_mask_keeps_dates_scores_and_short_numbers():
    out = trace.mask("start 2027-02-01, score 77.4, timeout 30000ms, 30 days, 14/14 answered")
    assert out == "start 2027-02-01, score 77.4, timeout 30000ms, 30 days, 14/14 answered"


def test_mask_keeps_hex_ids():
    assert trace.mask("job 488f1234567c8626") == "job 488f1234567c8626"


def test_mask_hides_contact_values_as_whole_words_only():
    secrets = trace.contact_values(FAKE_IDENTITY)
    out = trace.mask("Sam Lee applied to Initech; phone 919999900000", secrets)
    assert "Sam " not in out and "Lee" not in out and "Initech" in out and "9999" not in out


def test_mask_hides_short_code_after_the_word_code():
    assert "4821" not in trace.mask("security code: 4821 entered")
    assert trace.mask("security code entered") == "security code entered"


def test_after_submit_report_uses_central_masking(monkeypatch):
    from jobpilot import apply as apply_mod
    from jobpilot.apply import schema

    class Page:
        def evaluate(self, js):
            return {"url": "https://x.example/jobs/1", "errors": [], "text": "sent to a.b@example.com, code 12345678"}

    monkeypatch.setattr(apply_mod, "challenge", lambda page: {})
    out = schema.after_submit_report(Page())
    assert "a.b@example.com" not in out and "12345678" not in out and "[email]" in out


# ------------------------------------------------------------------ writer
def test_tracer_writes_one_masked_json_object_per_event(tmp_path):
    t = trace.start(tmp_path, trace.contact_values(FAKE_IDENTITY))
    j = _job()
    trace.event(j, "picked", "ok", "score 77.4, tier A, india", score=77.4)
    t.secret("55667788")
    trace.event(j, "code", "received", "got 55667788 for sam.lee@example.com", extra={"phone": "+91 99999 00000"})
    lines = (tmp_path / "trace.jsonl").read_text().splitlines()
    assert len(lines) == 2
    evs = [json.loads(x) for x in lines]
    assert evs[0]["step"] == "picked" and evs[0]["score"] == 77.4 and evs[0]["company"] == "Acme"
    raw = "\n".join(lines)
    for leaked in ("55667788", "sam.lee", "99999"):
        assert leaked not in raw
    trace.start(None)


def test_start_truncates_previous_trace(tmp_path):
    trace.start(tmp_path)
    trace.event(_job(), "picked", "ok")
    trace.start(tmp_path)
    assert (tmp_path / "trace.jsonl").read_text() == ""
    trace.start(None)


def test_log_lines_get_job_prefix_and_masking():
    trace.start(None, {"Sam"})
    rec = logging.LogRecord(
        "jobpilot.apply.schema", logging.INFO, "f", 1, "filled for %s at %s", ("Sam", "a@b.io"), None
    )
    with trace.working_on(_job("Celonis", "Software Engineer")):
        trace.JobLogFilter().filter(rec)
    assert rec.getMessage() == "[Celonis | Software Engineer] filled for [contact] at [email]"
    other = logging.LogRecord("urllib3", logging.INFO, "f", 1, "GET /x", None, None)
    trace.JobLogFilter().filter(other)
    assert other.getMessage() == "GET /x"
    trace.start(None)


def test_short_error_drops_playwright_call_log():
    e = TimeoutError("ElementHandle.click: Timeout 30000ms exceeded.\nCall log:\n  - attempting click action")
    assert trace.short_error(e) == "TimeoutError: ElementHandle.click: Timeout 30000ms exceeded."


# ------------------------------------------------------------------ summary
def _events():
    t = trace.Tracer()
    ok, bad, review = _job("Acme", "AI Engineer", 1), _job("Globex", "Backend Engineer", 2), _job("Initech", "SDE", 3)
    t.event(ok, "picked", "ok", "score 77.4, tier A, india, greenhouse")
    t.event(ok, "cv", "ok", "lint: clean")
    t.event(ok, "form", "read", "greenhouse, 14 questions (9 required), 14 answered from country rules 4, your CV 3")
    t.event(ok, "fill", "ok", "14/14")
    t.event(ok, "submit", "clicked")
    t.event(ok, "code", "requested")
    t.event(ok, "code", "received")
    t.event(ok, "code", "entered")
    note = "security code entered | confirmation: 'thank you for applying' | answers: Visa? = No [country rules]"
    t.event(ok, "outcome", "applied", note)
    t.event(bad, "picked", "ok", "score 70.5, tier A, india, ashby")
    t.event(bad, "cv", "ok")
    t.event(bad, "outcome", "failed", trace.short_error(TimeoutError("click: Timeout 30000ms exceeded.\nCall log:")))
    t.event(review, "picked", "ok", "score 60.0, tier A, india, lever")
    return t.events


def test_render_summary_header_has_mode_slot_schedule_and_totals():
    md = trace.render_summary(
        _events(), "run", "2026-12-29T21:09:59+00:00", slot="evening", schedule="7 14 * * *", totals={"fetched": 8614}
    )
    assert md.startswith("## jobpilot run · evening")
    assert "| Scheduled | 2026-12-29 14:07 UTC" in md
    assert "| Started | 2026-12-29 21:09 UTC (7 h 02 min after the schedule) |" in md
    assert "fetched 8614 · picked 3 · CVs 2 · applied 1 · failed 1 · unfinished 1" in md


def test_render_summary_timeline_per_job():
    md = trace.render_summary(_events(), "run", "2026-12-29T21:09:59+00:00")
    acme = next(ln for ln in md.splitlines() if ln.strip().startswith("picked (score 77.4"))
    assert "→ CV made → form read (greenhouse, 14 questions" in acme
    assert (
        "→ filled 14/14 → submitted → security code requested → security code received → security code entered" in acme
    )
    assert acme.endswith("**applied**: security code entered \\| confirmation: 'thank you for applying'")
    assert "<details><summary>answers</summary>Visa? = No [country rules]</details>" in md
    assert "**Globex \\| Backend Engineer**" in md


def test_render_summary_failure_shows_stage_and_error_not_stack():
    md = trace.render_summary(_events(), "run", "2026-12-29T21:09:59+00:00")
    assert "**failed** at apply: TimeoutError: click: Timeout 30000ms exceeded." in md
    assert "Call log" not in md and "Traceback" not in md
    assert "**unfinished** at CV: no outcome recorded" in md


def test_render_summary_manual_run_and_no_jobs():
    md = trace.render_summary([], "dry-run", "2026-12-30T05:01:11+00:00")
    assert "(manual)" in md and "_No job was picked in this run._" in md


def test_scheduled_time_rolls_back_a_day():
    st = datetime(2026, 12, 30, 1, 0, tzinfo=timezone.utc)
    assert trace.scheduled_time("7 14 * * *", st) == datetime(2026, 12, 29, 14, 7, tzinfo=timezone.utc)
    assert trace.scheduled_time("", st) is None


def test_write_summary_appends_to_step_summary(tmp_path):
    f = tmp_path / "summary.md"
    assert trace.write_summary("## hi", env={"GITHUB_STEP_SUMMARY": str(f)})
    assert f.read_text() == "## hi\n"
    assert not trace.write_summary("x", env={})


# ------------------------------------------------------------------ pipeline wiring
def test_stage_apply_dry_run_traces_outcome(sandbox):
    from .test_resilience import _ctx

    trace.start(sandbox / "out")
    ctx = _ctx(sandbox, dry_run=True)
    j = _job()
    ctx.tracker.upsert(j, "queued")
    pipeline.stage_apply(ctx, [(j, {"path": "cv.pdf"})])
    evs = [json.loads(x) for x in (sandbox / "out" / "trace.jsonl").read_text().splitlines()]
    assert evs[-1]["step"] == "outcome" and evs[-1]["status"] == "needs_review" and evs[-1]["stage"] == "apply"
    assert "dry run" in evs[-1]["detail"]
    trace.start(None)
