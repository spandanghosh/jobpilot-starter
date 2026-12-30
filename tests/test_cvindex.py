"""The cv-library release page: one table of every uploaded CV (fake HTTP client, no network)."""

from jobpilot import cvlinks, pipeline
from jobpilot.models import Job
from jobpilot.tracker import Tracker


class Resp:
    def __init__(self, code, data):
        self.status_code, self._d = code, data

    def json(self):
        return self._d

    def raise_for_status(self):
        pass


def _tracker(tmp_path):
    tr = Tracker(str(tmp_path / "t.db"))
    jobs = [
        ("a1", "Celonis", "Backend Engineer", "applied", "submitted", "2026-12-20T10:00:00+00:00"),
        (
            "r1",
            "Twilio",
            "SE2 | Platform",
            "needs_review",
            "captcha | captcha challenge shown",
            "2026-12-28T10:00:00+00:00",
        ),
        ("s1", "Acme", "Staff Engineer", "skipped", "form asks 10 years", "2026-12-25T10:00:00+00:00"),
        ("x1", "NoCV", "Engineer", "applied", "submitted", "2026-12-29T10:00:00+00:00"),
    ]
    for jid, company, title, status, note, when in jobs:
        j = Job(company=company, title=title, url=f"https://jobs.example/{jid}", ats="greenhouse")
        tr.upsert(j, "queued")
        tr.set_status(j.id, status, note)
        tr.db.execute("UPDATE jobs SET updated=?, applied_at=? WHERE id=?", (when, when, j.id))
        if jid != "x1":
            tr.set_cv_url(j.id, f"https://dl/{jid}.pdf")
    tr.db.commit()
    return tr


def test_index_body_table_newest_first_with_links_and_status(tmp_path):
    tr = _tracker(tmp_path)
    body = cvlinks.index_body(tr.cv_rows())
    lines = body.splitlines()
    assert "| Date | Company | Role | Status | CV |" in lines and "**3 CVs**" in body
    rows = [ln for ln in lines if ln.startswith("| 2026")]
    assert [r.split(" | ")[1] for r in rows] == ["Twilio", "Acme", "Celonis"]  # newest first; no-CV job left out
    assert rows[0] == (
        "| 2026-12-28 | Twilio | [SE2 \\| Platform](https://jobs.example/r1) "
        "| Needs you: The site's anti-bot check stopped the bot. Apply yourself (2 min). | [PDF](https://dl/r1.pdf) |"
    )
    assert rows[1].split(" | ")[3] == "Not a fit" and rows[2].split(" | ")[3] == "Applied"
    assert "not listed" not in body


def test_status_text():
    def row(status, note=""):
        return {"status": status, "note": note}

    assert cvlinks.status_text(row("applied")) == "Applied"
    assert cvlinks.status_text(row("interview")) == "Applied (interview)"
    assert cvlinks.status_text(row("skipped")) == "Not a fit"
    assert (
        cvlinks.status_text(row("needs_review", "missing_answer | needs your answer: no rule for: Notice period?"))
        == "Needs you: Answer: Notice period?"
    )
    long = cvlinks.status_text(row("needs_review", "x" * 300))
    assert long.startswith("Needs you: ") and len(long) <= len("Needs you: ") + 90
    assert cvlinks.status_text(row("failed")) == "Needs you: apply yourself"


def test_index_body_truncates_oldest_rows_with_a_note():
    rows = [
        {
            "id": f"j{i:04d}",
            "company": f"Co{i}",
            "title": "Engineer " + "x" * 80,
            "url": f"https://jobs.example/{i}",
            "status": "applied",
            "note": "",
            "applied_at": f"2026-{1 + i // 28 % 12:02d}-{1 + i % 28:02d}T{i % 24:02d}:00:00",
            "updated": "",
            "cv_url": f"https://dl/{i}.pdf",
        }
        for i in range(300)
    ]
    full = cvlinks.index_body(rows)
    assert "not listed" not in full
    body = cvlinks.index_body(rows, limit=5000)
    assert len(body) <= 5000
    shown = [ln for ln in body.splitlines() if ln.startswith("| 2026")]
    newest = sorted(rows, key=lambda r: r["applied_at"], reverse=True)
    assert shown and [ln.split(" | ")[1] for ln in shown] == [r["company"] for r in newest[: len(shown)]]
    assert f"_{300 - len(shown)} older CVs not listed" in body
    assert len(cvlinks.index_body(rows * 6)) <= cvlinks.BODY_LIMIT  # real limit holds for a big library


def test_update_index_patches_release_body_and_returns_page(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setenv("GITHUB_TOKEN", "t")  # pragma: allowlist secret
    patched = []

    class Http:
        def get(self, url, **k):
            return Resp(200, {"id": 7, "html_url": "https://github.com/o/r/releases/tag/cv-library", "body": "old"})

        def patch(self, url, **k):
            patched.append((url, k["json"]["body"]))
            return Resp(200, {})

    tr = _tracker(tmp_path)
    url = cvlinks.update_index(tr.cv_rows(), http=Http())
    assert url == "https://github.com/o/r/releases/tag/cv-library"
    assert patched[0][0] == "https://api.github.com/repos/o/r/releases/7"
    assert patched[0][1] == cvlinks.index_body(tr.cv_rows())


def test_daily_email_links_all_cvs():
    from jobpilot.digest import daily_markdown

    md, _ = daily_markdown(None, [], [], [], [], {}, "2027-01-02", "https://github.com/o/r/releases/tag/cv-library")
    assert md[2] == "All CVs: https://github.com/o/r/releases/tag/cv-library"
    md, _ = daily_markdown(None, [], [], [], [], {}, "2027-01-02")
    assert not any(line.startswith("All CVs") for line in md)


def test_cv_uploaded_at_apply_time(tmp_path, monkeypatch):
    monkeypatch.setattr(cvlinks, "available", lambda: True)
    monkeypatch.setattr(cvlinks, "publish_now", lambda job, path: f"https://dl/{job.id}.pdf")
    tr = Tracker(str(tmp_path / "t.db"))
    j = Job(company="Co", title="AI Engineer", url="https://boards.greenhouse.io/co/jobs/1", ats="greenhouse")
    tr.upsert(j, "queued")
    ctx = type("C", (), {"tracker": tr})()
    pipeline._publish_cv_now(ctx, j, {"path": "cv.pdf"})
    assert tr.cv_rows()[0]["cv_url"] == f"https://dl/{j.id}.pdf"


def test_publish_now_reuses_nightly_asset_name(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setenv("GITHUB_TOKEN", "t")  # pragma: allowlist secret
    pdf = tmp_path / "cv.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    sent = []

    class Http:
        def get(self, url, **k):
            return Resp(200, {"id": 7, "assets": []})

        def post(self, url, **k):
            sent.append((k["params"]["name"], k["data"]))
            return Resp(201, {"browser_download_url": "https://dl/x"})

    j = Job(company="Acme", title="AI Engineer", url="https://x", ats="greenhouse")
    assert cvlinks.publish_now(j, str(pdf), http=Http()) == "https://dl/x"
    assert sent == [(cvlinks.asset_name("Acme", "AI Engineer", j.id), b"%PDF-1.4")]
