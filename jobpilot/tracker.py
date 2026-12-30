"""SQLite tracker. One row per job; CSV export for the Sheet / Excel."""

from __future__ import annotations

import csv
import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .models import Job

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY, company TEXT, title TEXT, url TEXT, location TEXT, market TEXT,
  ats TEXT, source TEXT, score REAL, reasons TEXT, tier TEXT, status TEXT,
  cv_path TEXT, note TEXT, first_seen TEXT, updated TEXT, applied_at TEXT, follow_up TEXT
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS runs (
  started TEXT, mode TEXT, fatal INTEGER, report TEXT
);
CREATE TABLE IF NOT EXISTS outreach (
  job_id TEXT, contact_name TEXT, contact_role TEXT, email TEXT, email_confidence TEXT,
  draft_path TEXT, status TEXT, created TEXT, PRIMARY KEY (job_id, email)
);
"""
# Fixed, parameterised queries only: no caller-supplied SQL fragments.
QUERIES = {
    "all_visible": "status NOT IN ('filtered')",
    "needs_review": "status='needs_review'",
    "applied_on": "status='applied' AND substr(applied_at,1,10)=?",
    "applied_since": "status='applied' AND applied_at >= ?",
    "missed_since": "last_attempt >= ? AND status != 'applied'",
    "failed_on": "status='failed' AND substr(updated,1,10)=?",
    "backlog": "status='new' AND note LIKE 'backlog%'",
    "active_on": "status IN ('applied','needs_review','queued') AND substr(updated,1,10)=?",
}
# (column, declaration) added after the first release; applied by Tracker._migrate
MIGRATIONS = [
    ("description", "TEXT DEFAULT ''"),
    ("company_sponsor", "INTEGER"),
    ("attempts", "INTEGER DEFAULT 0"),
    ("rca", "TEXT DEFAULT ''"),
    ("last_attempt", "TEXT DEFAULT ''"),
    ("profile", "TEXT DEFAULT ''"),
    ("cv_angle", "TEXT DEFAULT ''"),
    ("cv_bullets", "TEXT DEFAULT ''"),
    ("cv_html", "TEXT DEFAULT ''"),
    ("cv_url", "TEXT DEFAULT ''"),
]

STATUSES = [
    "new",
    "filtered",
    "queued",
    "applied",
    "needs_review",
    "skipped",
    "failed",
    "interview",
    "rejected",
    "offer",
]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Tracker:
    """Fallback: an unreadable/corrupt database is moved aside (kept for inspection) and a fresh
    one is created, so a bad cache restore never blocks applying."""

    def __init__(self, path: str):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.path, self.recovered_from = path, ""
        try:
            self._open()
        except sqlite3.DatabaseError as e:
            backup = f"{path}.corrupt-{datetime.now(timezone.utc):%Y%m%d%H%M%S}"
            os.replace(path, backup)
            self.recovered_from = f"{type(e).__name__}: moved to {Path(backup).name}"
            self._open()

    def _open(self) -> None:
        self.db = sqlite3.connect(self.path, timeout=30)
        self.db.row_factory = sqlite3.Row
        if self.db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            self.db.close()
            raise sqlite3.DatabaseError("quick_check failed")
        self.db.executescript(SCHEMA)
        self._migrate()

    def _migrate(self) -> None:
        """Older databases (restored from cache) lack newer columns: add them in place."""
        cols = {r["name"] for r in self.db.execute("PRAGMA table_info(jobs)")}
        for name, decl in MIGRATIONS:
            if name not in cols:
                self.db.execute(f"ALTER TABLE jobs ADD COLUMN {name} {decl}")  # noqa: S608  # nosec B608
        self.db.commit()
        self._data_fixes()

    def _data_fixes(self) -> None:
        """One-time corrections to stored state, each applied once (tracked in meta.data_version)."""
        row = self.db.execute("SELECT value FROM meta WHERE key='data_version'").fetchone()
        version = int(row["value"]) if row else 0
        if version < 1:
            # v1: the old CAPTCHA check flagged every form that merely loaded an invisible reCAPTCHA
            # script. Those jobs were never really blocked: put them back for the next run.
            self.db.execute(
                "UPDATE jobs SET status='new', attempts=0, rca='', "
                "note='backlog: requeued (earlier CAPTCHA flag was a false positive)' "
                "WHERE status='needs_review' AND (note LIKE '%captcha present%' OR rca LIKE '%\"captcha\"%')"
            )
            version = 1
        if version < 2:
            # v2: the CV went into Ashby's 'autofill from resume' box instead of the real Resume field,
            # and the form filler changed a lot on 26 Dec. Retry every form-gap stop once.
            self.db.execute(
                "UPDATE jobs SET status='new', attempts=0, rca='', "
                "note='backlog: requeued (form filler upgraded)' "
                "WHERE status='needs_review' AND note LIKE 'unanswered required:%'"
            )
            version = 2
        if version < 3:
            # v3: Greenhouse emailed security codes for these three on 28 Dec (seen in Gmail), so they were
            # never completed. Retry once now that the bot can enter the code.
            self.db.execute(
                "UPDATE jobs SET status='new', attempts=0, rca='', note='backlog: requeued (security code step)' "
                "WHERE status='needs_review' AND company IN ('Celonis','GitLab') AND note LIKE '%no confirmation seen%'"
            )
            version = 3
        if version < 4:
            # v4: the relay missed codes (reply footer not matched); Greenhouse never received these
            self.db.execute(
                "UPDATE jobs SET status='new', attempts=0, rca='', note='backlog: requeued (security code relay fixed)' "
                "WHERE status='needs_review' AND note LIKE '%security code emailed%'"
            )
            version = 4
        if version < 5:
            # v5: these got a stale relay code ("Incorrect security code"): Greenhouse did not accept them
            self.db.execute(
                "UPDATE jobs SET status='new', attempts=0, rca='', note='backlog: requeued (stale security code)' "
                "WHERE status='needs_review' AND note LIKE '%security code entered%' AND note LIKE '%validation errors%'"
            )
            version = 5
        self._requeue_on_filler_change()
        self.db.execute("INSERT OR REPLACE INTO meta VALUES ('data_version', ?)", (str(version),))
        self.db.commit()

    # Bump when the form filler learns new questions: every job held for a form gap is retried once.
    FILLER_VERSION = "3"
    # notes are stored as "<rca category> | <detail>"; match the detail anywhere in the note
    _FORM_GAP = (
        "%unanswered required:%",
        "%unlabelled field%",
        "%needs your answer:%",
        "%form fill incomplete:%",
        "%untrusted_host%",
        "%not an automated form host%",
        "%form fill error before submit%",
    )

    def _requeue_on_filler_change(self) -> int:
        row = self.db.execute("SELECT value FROM meta WHERE key='filler_version'").fetchone()
        if row and row["value"] == self.FILLER_VERSION:
            return 0
        cur = self.db.execute(
            "UPDATE jobs SET status='new', rca='', note='backlog: requeued (form filler upgraded)' "
            "WHERE status='needs_review' AND attempts < 2 AND note NOT LIKE '%unconfirmed%' "
            "AND note NOT LIKE '%security code%' "
            "AND note NOT LIKE '%submit%' AND ("
            "note LIKE ? OR note LIKE ? OR note LIKE ? OR note LIKE ? OR note LIKE ? OR note LIKE ? OR note LIKE ?)",
            self._FORM_GAP,
        )
        self.db.execute("INSERT OR REPLACE INTO meta VALUES ('filler_version', ?)", (self.FILLER_VERSION,))
        return cur.rowcount

    def set_cv_url(self, job_id: str, url: str) -> None:
        self.db.execute("UPDATE jobs SET cv_url=? WHERE id=?", (url, job_id))
        self.db.commit()

    def cv_rows(self) -> list[sqlite3.Row]:
        """Every job whose CV is uploaded to the cv-library release (for the release-page index)."""
        return self.db.execute("SELECT * FROM jobs WHERE cv_url != '' ORDER BY updated DESC").fetchall()

    def company_applied_since(self, company: str, days: int) -> int:
        since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        row = self.db.execute(
            "SELECT COUNT(*) AS n FROM jobs WHERE company=? AND updated >= ? AND ("
            "status IN ('applied','interview','offer','rejected') OR note LIKE '%submitted?%' "
            "OR note LIKE '%submitted,%' OR note LIKE '%unconfirmed%')",
            (company, since),
        ).fetchone()
        return int(row["n"] or 0)

    def challenged_since(self, company: str, days: int) -> bool:
        """A picture CAPTCHA appeared after Submit at this company recently: don't keep trying it."""
        since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        row = self.db.execute(
            "SELECT 1 FROM jobs WHERE company=? AND updated >= ? AND note LIKE '%captcha%' LIMIT 1", (company, since)
        ).fetchone()
        return row is not None

    def save_cv(self, job_id: str, cv: dict) -> None:
        """Keep the exact CV sent for this job (angle, bullets, full HTML) so it can be rebuilt and
        audited later, long after the run's files expire."""
        self.db.execute(
            "UPDATE jobs SET cv_angle=?, cv_bullets=?, cv_html=? WHERE id=?",
            (cv.get("track", ""), json.dumps(cv.get("bullets", [])), cv.get("html", ""), job_id),
        )
        self.db.commit()

    def applications_between(self, start_iso: str, end_iso: str) -> list:
        return self.db.execute(
            "SELECT * FROM jobs WHERE status='applied' AND applied_at >= ? AND applied_at < ? ORDER BY applied_at",
            (start_iso, end_iso),
        ).fetchall()

    def attempts_between(self, start_iso: str, end_iso: str) -> list:
        return self.db.execute(
            "SELECT * FROM jobs WHERE last_attempt >= ? AND last_attempt < ? AND status != 'applied' "
            "ORDER BY last_attempt",
            (start_iso, end_iso),
        ).fetchall()

    def meta_get(self, key: str) -> str | None:
        row = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else None

    def meta_set(self, key: str, value: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, value))
        self.db.commit()

    def status_and_owner(self, job_id: str) -> tuple[str | None, str]:
        row = self.db.execute("SELECT status, profile FROM jobs WHERE id=?", (job_id,)).fetchone()
        return (row["status"], row["profile"] or "") if row else (None, "")

    def status_of(self, job_id: str) -> str | None:
        row = self.db.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()
        return row["status"] if row else None

    def close(self) -> None:
        self.db.close()

    def seen(self, job_id: str) -> bool:
        return self.db.execute("SELECT 1 FROM jobs WHERE id=?", (job_id,)).fetchone() is not None

    def upsert(self, job: Job, status: str, note: str = "", cv_path: str = "") -> None:
        now = _now()
        self.db.execute(
            """INSERT INTO jobs (id,company,title,url,location,market,ats,source,score,reasons,tier,status,
                                 cv_path,note,first_seen,updated,description,company_sponsor,profile)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET status=excluded.status, note=excluded.note,
                 cv_path=COALESCE(NULLIF(excluded.cv_path,''), jobs.cv_path), score=excluded.score,
                 tier=excluded.tier, reasons=excluded.reasons, updated=excluded.updated,
                 description=COALESCE(NULLIF(excluded.description,''), jobs.description),
                 company_sponsor=COALESCE(excluded.company_sponsor, jobs.company_sponsor),
                 profile=COALESCE(NULLIF(excluded.profile,''), jobs.profile)""",
            (
                job.id,
                job.company,
                job.title,
                job.url,
                job.location,
                job.market,
                job.ats,
                job.source,
                job.score,
                json.dumps(job.score_reasons),
                job.tier,
                status,
                cv_path,
                note,
                now,
                now,
                (job.description or "")[:20000],
                None if job.company_sponsor is None else int(bool(job.company_sponsor)),
                job.profile or "",
            ),
        )
        self.db.commit()

    def record_outcome(self, job_id: str, status: str, note: str = "") -> dict | None:
        """Store an apply attempt. Applied -> done. Anything else gets an RCA and either goes back to
        the backlog for an automatic retry (transient causes) or to your review list."""
        from .rca import classify, next_action

        if status == "skipped":  # not a fit: the form asked for experience your CV doesn't show
            self.set_status(job_id, "skipped", note)
            return None
        if status == "applied":
            self.set_status(job_id, "applied", note)
            self.db.execute("UPDATE jobs SET rca='', last_attempt=? WHERE id=?", (_now(), job_id))
            self.db.commit()
            return None
        row = self.db.execute("SELECT attempts FROM jobs WHERE id=?", (job_id,)).fetchone()
        attempts = (row["attempts"] or 0) + 1 if row else 1
        rca = classify(note)
        new_status, action = next_action(rca, attempts)
        self.db.execute(
            "UPDATE jobs SET status=?, note=?, rca=?, attempts=?, last_attempt=?, updated=? WHERE id=?",
            (new_status, f"{action} | {note}"[:500], json.dumps(rca.to_dict()), attempts, _now(), _now(), job_id),
        )
        self.db.commit()
        return {**rca.to_dict(), "attempts": attempts, "status": new_status}

    def set_status(self, job_id: str, status: str, note: str = "") -> None:
        if status not in STATUSES:
            raise ValueError(f"status must be one of {STATUSES}")
        now = _now()
        if status == "applied":
            self.db.execute(
                "UPDATE jobs SET status=?, note=?, updated=?, applied_at=?, follow_up=date(?, '+7 day') WHERE id=?",
                (status, note, now, now, now[:10], job_id),
            )
        else:
            self.db.execute(
                "UPDATE jobs SET status=?, note=?, updated=? WHERE id=?",
                (status, note, now, job_id),
            )
        self.db.commit()

    def applied_today(self, profile: str | None = None) -> int:
        today = datetime.now(timezone.utc).date().isoformat()
        sql = "SELECT COUNT(*) FROM jobs WHERE status='applied' AND substr(applied_at,1,10)=?"
        args: tuple = (today,)
        if profile:
            sql += " AND profile=?"
            args = (today, profile)
        return self.db.execute(sql, args).fetchone()[0]

    def rows(self, query: str = "all_visible", args: tuple = ()) -> list[sqlite3.Row]:
        sql = "SELECT * FROM jobs WHERE " + QUERIES[query] + " ORDER BY score DESC"  # noqa: S608  # nosec B608
        return self.db.execute(sql, args).fetchall()

    def role_seen(self, company: str, title: str, days: int = 45) -> bool:
        """Same company + same role title already queued/applied/reviewed recently (re-posted
        under another link, or one role listed per city)."""
        row = self.db.execute(
            "SELECT 1 FROM jobs WHERE lower(company)=? AND lower(title)=? "
            "AND status IN ('queued','applied','needs_review','interview','offer','rejected','skipped','failed') "
            "AND updated >= datetime('now', ?) LIMIT 1",
            (company.strip().lower(), title.strip().lower(), f"-{int(days)} days"),
        ).fetchone()
        return row is not None

    def add_run(self, report) -> None:
        payload = json.dumps([s.__dict__ for s in report.stages])
        self.db.execute("INSERT INTO runs VALUES (?,?,?,?)", (report.started, report.mode, int(report.fatal), payload))
        self.db.commit()

    def runs_on(self, day: str) -> list[dict]:
        rows = self.db.execute("SELECT * FROM runs WHERE substr(started,1,10)=? ORDER BY started", (day,)).fetchall()
        return [{"started": r["started"], "mode": r["mode"], "stages": json.loads(r["report"])} for r in rows]

    def add_outreach(self, job_id, name, role, email, conf, draft_path) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO outreach VALUES (?,?,?,?,?,?,?,?)",
            (job_id, name, role, email, conf, draft_path, "draft", _now()),
        )
        self.db.commit()

    def export_csv(self, path: str) -> str:
        rows = self.rows("all_visible")
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            cols = [
                "company",
                "title",
                "market",
                "score",
                "tier",
                "status",
                "url",
                "applied_at",
                "follow_up",
                "note",
            ]
            w.writerow(cols)
            for r in rows:
                w.writerow([r[c] for c in cols])
        return path
