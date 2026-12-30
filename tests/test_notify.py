"""Daily email: content, sending, and every failure path (no real network)."""

import smtplib

from jobpilot import notify, pipeline
from jobpilot.config import load_config, load_profile
from jobpilot.models import Job
from jobpilot.report import RunReport
from jobpilot.tracker import Tracker

ENV = {
    "SMTP_USER": "me@gmail.com",
    "SMTP_PASSWORD": "app-pass",  # pragma: allowlist secret (fake test value)
    "NOTIFY_TO": "a@x.com, b@y.com",
}


class FakeSMTP:
    sent, logins = [], []

    def __init__(self, fail=None):
        self.fail = fail

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def login(self, u, p):
        if self.fail == "auth":
            raise smtplib.SMTPAuthenticationError(535, b"bad credentials")
        FakeSMTP.logins.append(u)

    def send_message(self, msg):
        if self.fail == "down":
            raise smtplib.SMTPServerDisconnected("gone")
        FakeSMTP.sent.append(msg)


def _tracker(tmp_path):
    t = Tracker(str(tmp_path / "t.sqlite"))
    a = Job(company="Acme", title="AI Engineer", url="https://jobs.lever.co/acme/1", location="Bengaluru")
    b = Job(company="Beta", title="SDE2", url="https://beta.wd1.myworkdayjobs.com/x", location="Berlin")
    t.upsert(a, "queued")
    t.set_status(a.id, "applied", "submitted")
    t.upsert(b, "needs_review", "workday: submit yourself")
    return t


def test_email_lists_applied_jobs_with_links(tmp_path):
    subject, text, body = notify.build_daily_email(_tracker(tmp_path), run_errors=["fetch: X: HTTP 500"])
    assert "applied to 1" in subject and "1 waiting" in subject
    assert "https://jobs.lever.co/acme/1" in text and "https://jobs.lever.co/acme/1" in body
    assert "workday: submit yourself" in text and "HTTP 500" in body


def test_email_with_nothing_applied_still_sends_a_clear_report(tmp_path):
    subject, text, _ = notify.build_daily_email(Tracker(str(tmp_path / "e.sqlite")))
    assert "applied to 0" in subject and "(none today)" in text


def test_send_email_success_two_recipients():
    FakeSMTP.sent.clear()
    ok, why = notify.send_email("s", "t", "<p>h</p>", env=ENV, smtp_factory=FakeSMTP)
    assert ok and "2 recipient" in why
    assert FakeSMTP.sent[0]["To"] == "a@x.com, b@y.com"


def test_send_email_missing_config_is_not_an_error():
    ok, why = notify.send_email("s", "t", "h", env={"SMTP_USER": "me@gmail.com"})
    assert not ok and "SMTP_PASSWORD" in why


def test_recipient_defaults_to_sender():
    settings, _ = notify.smtp_settings({"SMTP_USER": "me@gmail.com", "SMTP_PASSWORD": "x"})  # pragma: allowlist secret
    assert settings["to"] == ["me@gmail.com"]


def test_send_email_bad_password_message_never_echoes_secret():
    ok, why = notify.send_email("s", "t", "h", env=ENV, smtp_factory=lambda: FakeSMTP("auth"))
    assert not ok and "app password" in why and "app-pass" not in why


def test_send_email_server_down_retries_then_reports():
    calls = []

    def factory():
        calls.append(1)
        return FakeSMTP("down")

    ok, why = notify.send_email("s", "t", "h", env=ENV, smtp_factory=factory)
    assert not ok and len(calls) == 2 and "SMTPServerDisconnected" in why


def test_invalid_recipient_is_reported():
    assert notify.smtp_settings({**ENV, "NOTIFY_TO": "not-an-address"})[0] is None


def test_nightly_records_email_outcome(sandbox):
    cfg = load_config(sandbox)
    ctx = pipeline.Ctx(
        cfg=cfg, profile=load_profile(sandbox), tracker=Tracker(cfg["paths"]["db"]), report=RunReport("digest")
    )
    FakeSMTP.sent.clear()
    pipeline.send_daily_email(ctx, env=ENV, smtp_factory=FakeSMTP)
    assert ctx.report.stages[-1].ok == 1 and FakeSMTP.sent
    assert (sandbox / "out" / "email_subject.txt").read_text().startswith("jobpilot ")
    ctx2 = pipeline.Ctx(cfg=cfg, profile=load_profile(sandbox), tracker=ctx.tracker, report=RunReport("digest"))
    pipeline.send_daily_email(ctx2, env={}, smtp_factory=FakeSMTP)
    st = ctx2.report.stages[-1]
    assert not st.errors and "fallback" in st.notes[0]
