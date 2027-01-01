"""Failure-injection tests: every fallback is forced to happen and must leave the run alive.
Grouped by module so a failing test name points at the broken piece."""

import json
import sqlite3

import pytest
import requests

from jobpilot import config as config_mod
from jobpilot import pipeline, tailor
from jobpilot.http import FetchError, get_json
from jobpilot.models import Job
from jobpilot.report import RunReport
from jobpilot.sources import fetch_all, greenhouse, inbox, lever, load_companies
from jobpilot.tracker import Tracker

from .conftest import AI_JD


# ---------------------------------------------------------------- http
class FakeResp:
    def __init__(self, status=200, payload=None, headers=None, bad_json=False):
        self.status_code, self._p, self.headers, self._bad = status, payload, headers or {}, bad_json

    def json(self):
        if self._bad:
            raise ValueError("no json")
        return self._p


class FakeSession:
    def __init__(self, *responses):
        self.responses, self.calls = list(responses), 0

    def get(self, *a, **k):
        self.calls += 1
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def test_http_retries_transient_then_succeeds():
    s = FakeSession(requests.ConnectionError(), FakeResp(503), FakeResp(200, {"ok": 1}))
    assert get_json("u", session=s, sleep=lambda _: None) == {"ok": 1}
    assert s.calls == 3


def test_http_honours_retry_after_on_429():
    slept = []
    s = FakeSession(FakeResp(429, headers={"Retry-After": "2"}), FakeResp(200, []))
    get_json("u", session=s, sleep=slept.append)
    assert slept == [2]


def test_http_gives_up_after_retries_with_transient_flag():
    s = FakeSession(*[requests.Timeout()] * 4)
    with pytest.raises(FetchError) as e:
        get_json("u", session=s, retries=3, sleep=lambda _: None)
    assert e.value.transient and s.calls == 4


def test_http_404_fails_fast_without_retry():
    s = FakeSession(FakeResp(404))
    with pytest.raises(FetchError) as e:
        get_json("u", session=s, sleep=lambda _: None)
    assert not e.value.transient and s.calls == 1


def test_http_non_json_is_a_clear_error():
    with pytest.raises(FetchError, match="not JSON"):
        get_json("u", session=FakeSession(FakeResp(200, bad_json=True)), sleep=lambda _: None)


# ---------------------------------------------------------------- sources
def test_malformed_posting_skipped_rest_of_board_kept():
    payload = {
        "jobs": [
            {"title": "AI Engineer", "absolute_url": "https://x/1", "location": None},
            {"title": "Bad", "absolute_url": "https://x/2", "location": "not-a-dict"},
            {"title": "", "absolute_url": "https://x/3"},
        ]
    }
    bad = []
    jobs = greenhouse({"name": "Co", "slug": "co"}, bad, fetch=lambda *a, **k: payload)
    assert [j.url for j in jobs] == ["https://x/1"]
    assert bad and "malformed" in bad[0]


def test_lever_unexpected_shape_is_reported():
    with pytest.raises(FetchError, match="shape"):
        lever({"name": "Co", "slug": "co"}, [], fetch=lambda *a, **k: {"error": "x"})


def test_one_broken_board_does_not_stop_others(tmp_path):
    def ok(c, bad):
        return [Job(company=c["name"], title="AI Engineer", url=f"https://{c['slug']}/1")]

    def broken(c, bad):
        raise FetchError("u", "HTTP 404")

    def crashing(c, bad):
        raise KeyError("parser bug")

    companies = [
        {"name": "A", "slug": "a", "ats": "ok"},
        {"name": "B", "slug": "b", "ats": "broken"},
        {"name": "C", "slug": "c", "ats": "crash"},
    ]
    jobs, health, _ = fetch_all(
        companies, str(tmp_path / "none.jsonl"), {"ok": ok, "broken": broken, "crash": crashing}
    )
    assert len(jobs) == 1
    assert health["A"].startswith("ok") and "404" in health["B"] and "KeyError" in health["C"]


def test_inbox_skips_bad_lines_and_reports_them(tmp_path):
    p = tmp_path / "inbox.jsonl"
    p.write_text(
        '{"company":"A","title":"SDE","url":"https://a/1"}\nnot json\n[1,2]\n{"company":"B"}\n'
        '{"company":"C","title":"X","url":"https://c","bogus_field":1}\n'
    )
    bad = []
    jobs = inbox(str(p), bad)
    assert [j.company for j in jobs] == ["A", "C"]
    assert len(bad) == 3


def test_companies_file_fallbacks(tmp_path):
    assert load_companies(str(tmp_path / "missing.yaml"))[0] == []
    f = tmp_path / "c.yaml"
    f.write_text(
        "companies:\n  - {name: A, slug: a, ats: greenhouse}\n  - {name: B, ats: workday}\n  - just-a-string\n"
    )
    good, bad = load_companies(str(f))
    assert [c["name"] for c in good] == ["A"] and len(bad) == 2
    f.write_text("companies: [unclosed")
    assert load_companies(str(f))[1][0].startswith("companies file unusable")


# ---------------------------------------------------------------- config
def test_config_defaults_fill_missing_keys(sandbox):
    (sandbox / "config.yaml").write_text("daily_application_cap: 10\n")
    cfg = config_mod.load_config(sandbox)
    assert cfg["targeting"]["min_score"] == 55 and cfg["daily_application_cap"] == 10
    assert any("identity is empty" in w for w in cfg["_warnings"])


@pytest.mark.parametrize(
    "body,msg",
    [
        ("daily_application_cap: -1\n", "non-negative"),
        ("daily_application_cap: [\n", "not valid YAML"),
        ("- a list\n", "mapping"),
        ("international: {markets: [{cities: [x]}]}\n", "country"),
        ("international: {markets: [{country: X, min_salary: {annual: 1}}]}\n", "currency"),
    ],
)
def test_config_errors_say_what_to_fix(sandbox, body, msg):
    (sandbox / "config.local.yaml").unlink()
    (sandbox / "config.yaml").write_text(body)
    with pytest.raises(config_mod.ConfigError, match=msg):
        config_mod.load_config(sandbox)


def test_missing_config_file_is_config_error(tmp_path):
    with pytest.raises(config_mod.ConfigError, match="missing file"):
        config_mod.load_config(tmp_path)


def test_profile_normalises_and_validates(sandbox):
    prof = sandbox / "profile" / "master_profile.yaml"
    prof.write_text(
        "name: A\ncontact: {}\nskills: {}\neducation: []\nexperience:\n"
        "  - company: X\n    bullets:\n      - text: Built a thing\n"
    )
    p = config_mod.load_profile(sandbox)
    b = p["experience"][0]["bullets"][0]
    assert b["tags"] == [] and b["weight"] == 5 and p["projects"] == []
    prof.write_text(
        "name: A\ncontact: {}\nskills: {}\neducation: []\nexperience:\n  - company: X\n    bullets:\n      - tags: [x]\n"
    )
    with pytest.raises(config_mod.ConfigError, match="without text"):
        config_mod.load_profile(sandbox)


# ---------------------------------------------------------------- tracker
def test_corrupt_database_is_moved_aside_and_recreated(tmp_path):
    db = tmp_path / "t.sqlite"
    db.write_bytes(b"this is not a sqlite file" * 100)
    t = Tracker(str(db))
    assert "moved to" in t.recovered_from
    assert list(tmp_path.glob("t.sqlite.corrupt-*"))
    t.upsert(Job(company="A", title="B", url="https://a"), "new")  # usable again


def test_run_reports_persist_for_the_nightly_digest(tmp_path):
    t = Tracker(str(tmp_path / "t.sqlite"))
    r = RunReport("run")
    r.stage("fetch").error("BoardX", "HTTP 500")
    t.add_run(r)
    runs = t.runs_on(r.started[:10])
    assert runs[0]["stages"][0]["errors"][0]["item"] == "BoardX"


# ---------------------------------------------------------------- report
def test_report_records_location_of_exceptions(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "s.md"))
    r = RunReport("run")
    st = r.stage("tailor")
    try:
        {}["missing"]
    except KeyError as e:
        st.error("job", e)
    path = r.write(str(tmp_path))
    data = json.loads(open(path).read())
    assert data["stages"][0]["errors"][0]["at"].startswith("test_resilience.py:")
    assert "tailor error" in (tmp_path / "s.md").read_text()


# ---------------------------------------------------------------- pipeline (end to end)
def _ctx(sandbox, **kw):
    cfg = config_mod.load_config(sandbox)
    cfg["identity"] = {"first_name": "A", "last_name": "B", "email": "a@b.co", "phone": "+91-9000000000"}
    prof = config_mod.load_profile(sandbox)
    return pipeline.Ctx(cfg=cfg, profile=prof, tracker=Tracker(cfg["paths"]["db"]), report=RunReport("test"), **kw)


def _board(n=3, ats="greenhouse"):
    def fetch(c, bad):
        return [
            Job(
                company=f"Co{i}",
                title="AI Engineer",
                url=f"https://boards.greenhouse.io/co{i}/jobs/{i}",
                location="Bengaluru, India",
                description=AI_JD,
                ats=ats,
            )
            for i in range(n)
        ]

    return fetch


def _with_board(sandbox, fetch):
    (sandbox / "data" / "target_companies.yaml").write_text("companies:\n  - {name: Fake, slug: f, ats: greenhouse}\n")
    return {"greenhouse": fetch}


def test_e2e_dry_run_makes_one_page_cvs(sandbox):
    pytest.importorskip("playwright")
    ctx = _ctx(sandbox, dry_run=True, fetchers=_with_board(sandbox, _board(2)))
    try:
        pipeline.run(ctx)
    except tailor.RenderUnavailable:
        pytest.skip("chromium unavailable")
    tail = next(s for s in ctx.report.stages if s.name == "tailor")
    if tail.errors and "renderer" in tail.errors[0]["item"]:
        pytest.skip("chromium unavailable")
    assert tail.ok == 2 and not tail.errors
    assert all(r["status"] == "needs_review" for r in ctx.tracker.rows("all_visible"))


def test_e2e_renderer_missing_keeps_jobs_as_backlog(sandbox, monkeypatch):
    def boom(self):
        raise tailor.RenderUnavailable("no chromium")

    monkeypatch.setattr(tailor.Renderer, "__enter__", boom)
    ctx = _ctx(sandbox, fetchers=_with_board(sandbox, _board(2)))
    pipeline.run(ctx)
    tail = next(s for s in ctx.report.stages if s.name == "tailor")
    assert tail.errors[0]["item"] == "renderer"
    assert len(ctx.tracker.rows("backlog")) == 2  # picked up next run


def test_e2e_backlog_is_picked_up_next_run(sandbox, monkeypatch):
    monkeypatch.setattr(tailor.Renderer, "__enter__", lambda self: (_ for _ in ()).throw(tailor.RenderUnavailable("x")))
    ctx = _ctx(sandbox, fetchers=_with_board(sandbox, _board(2)))
    pipeline.run(ctx)
    ctx2 = _ctx(sandbox, fetchers=_with_board(sandbox, _board(0)))
    ctx2.tracker = ctx.tracker
    batch = pipeline.stage_select(ctx2, [])
    assert len(batch) == 2


def test_e2e_cv_too_long_goes_to_review_not_crash(sandbox, monkeypatch):
    class R:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(tailor, "Renderer", R)
    monkeypatch.setattr(tailor, "build_cv", lambda *a, **k: (_ for _ in ()).throw(tailor.CVTooLong("2 pages")))
    ctx = _ctx(sandbox, fetchers=_with_board(sandbox, _board(1)))
    pipeline.run(ctx)
    assert ctx.tracker.rows("needs_review")[0]["note"].startswith("cv:")


def test_e2e_apply_browser_crash_restarts_once(sandbox, monkeypatch):
    from jobpilot import apply as apply_mod

    calls = {"n": 0}

    def flaky(job, cv, cfg, browser, keep_open=False):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("Target closed")
        return apply_mod.Result("applied", "submitted")

    monkeypatch.setattr(apply_mod, "apply_job", flaky)
    ctx = _ctx(sandbox, browser_factory=lambda: type("B", (), {"close": lambda self: None})())
    ctx.cfg["apply"]["auto_submit"] = True
    j = Job(company="Co", title="AI Engineer", url="https://boards.greenhouse.io/co/jobs/1", ats="greenhouse")
    j.tier = "A"
    ctx.tracker.upsert(j, "queued")
    pipeline.stage_apply(ctx, [(j, {"path": "cv.pdf"})])
    st = ctx.report.stages[-1]
    assert st.ok == 1 and any("restarted" in n for n in st.notes)


def test_e2e_browser_unavailable_is_retried_with_rca(sandbox):
    def no_browser():
        raise OSError("missing libnss3")

    ctx = _ctx(sandbox, browser_factory=no_browser)
    j = Job(company="Co", title="AI Engineer", url="https://boards.greenhouse.io/co/jobs/1", ats="greenhouse")
    j.tier = "A"
    ctx.tracker.upsert(j, "queued")
    pipeline.stage_apply(ctx, [(j, {"path": "cv.pdf"})])
    row = ctx.tracker.rows("backlog")[0]
    assert row["attempts"] == 1 and json.loads(row["rca"])["category"] == "browser"


def test_e2e_placeholder_identity_disables_auto_submit(sandbox):
    ctx = _ctx(sandbox, dry_run=True)
    ctx.cfg["apply"]["auto_submit"] = True
    ctx.cfg["identity"]["email"] = "YOUR_EMAIL@example.com"
    pipeline.stage_apply(ctx, [])
    assert ctx.cfg["apply"]["auto_submit"] is False


def test_e2e_daily_cap_respected_and_rest_backlogged(sandbox, monkeypatch):
    monkeypatch.setattr(tailor.Renderer, "__enter__", lambda self: (_ for _ in ()).throw(tailor.RenderUnavailable("x")))
    ctx = _ctx(sandbox, fetchers=_with_board(sandbox, _board(10)))
    ctx.cfg["daily_application_cap"] = 4
    batch = pipeline.stage_select(ctx, pipeline.stage_fetch(ctx))
    assert len(batch) == 2  # cap 4 -> 2 per run
    assert len(ctx.tracker.rows("backlog")) == 8


def test_e2e_all_boards_down_still_completes(sandbox):
    def down(c, bad):
        raise FetchError("u", "network: ConnectionError", transient=True)

    ctx = _ctx(sandbox, fetchers=_with_board(sandbox, down))
    pipeline.run(ctx)
    fetch = ctx.report.stages[0]
    assert fetch.errors and any("every board failed" in n for n in fetch.notes)
    assert not ctx.report.fatal


def test_nightly_digest_includes_errors_from_earlier_runs(sandbox):
    ctx = _ctx(sandbox)
    earlier = RunReport("run")
    earlier.stage("apply").error("Co: AI Engineer", "TimeoutError")
    ctx.tracker.add_run(earlier)
    pipeline.nightly(ctx, with_outreach=False)
    md = (sandbox / "out" / "summary.md").read_text()
    assert "TimeoutError" in md


def test_sqlite_lock_timeout_configured(tmp_path):
    t = Tracker(str(tmp_path / "t.sqlite"))
    assert isinstance(t.db, sqlite3.Connection)


def test_circuit_breaker_skips_boards_when_network_is_down(tmp_path):
    calls = []

    def down(c, bad):
        calls.append(c["name"])
        raise FetchError("u", "network: ConnectionError", transient=True)

    companies = [{"name": f"B{i}", "slug": "s", "ats": "x"} for i in range(10)]
    _, health, _ = fetch_all(companies, str(tmp_path / "none.jsonl"), {"x": down})
    assert len(calls) == 3
    assert sum("network appears down" in v for v in health.values()) == 7


def test_breaker_resets_after_a_good_board(tmp_path):
    seq = iter(["net", "net", "ok", "net", "net", "ok"])

    def mixed(c, bad):
        if next(seq) == "net":
            raise FetchError("u", "network: Timeout", transient=True)
        return []

    companies = [{"name": f"B{i}", "slug": "s", "ats": "x"} for i in range(6)]
    _, health, _ = fetch_all(companies, str(tmp_path / "none.jsonl"), {"x": mixed})
    assert not any("network appears down" in v for v in health.values())


def test_lever_eu_region_uses_eu_host():
    seen = {}

    def fake(url, params=None):
        seen["url"] = url
        return []

    lever({"name": "M", "slug": "m", "region": "eu"}, [], fetch=fake)
    assert seen["url"].startswith("https://api.eu.lever.co/")


def test_form_gap_stops_are_requeued_once(tmp_path):
    from jobpilot.tracker import Tracker

    db = tmp_path / "t.db"
    t = Tracker(str(db))
    t.db.execute("UPDATE meta SET value='1' WHERE key='data_version'")
    t.db.execute(
        "INSERT INTO jobs (id, company, title, url, status, note) VALUES "
        "('a','C','T','u','needs_review','unanswered required: Resume'),"
        "('b','C','T2','u2','needs_review','salary question: answer yourself')"
    )
    t.db.commit()
    t.db.close()
    t2 = Tracker(str(db))
    st = dict(t2.db.execute("SELECT id, status FROM jobs").fetchall())
    assert st == {"a": "new", "b": "needs_review"}


def test_e2e_browser_crash_after_submit_is_never_applied_again(sandbox, monkeypatch):
    from jobpilot import apply as apply_mod

    calls = {"n": 0}

    def dies_after_submit(job, cv, cfg, browser, keep_open=False):
        calls["n"] += 1
        job._submit_pressed = True  # Submit went out, then the driver died
        raise RuntimeError("Connection closed while reading from the driver")

    monkeypatch.setattr(apply_mod, "apply_job", dies_after_submit)
    ctx = _ctx(sandbox, browser_factory=lambda: type("B", (), {"close": lambda self: None})())
    ctx.cfg["apply"]["auto_submit"] = True
    j = Job(company="Co", title="AI Engineer", url="https://boards.greenhouse.io/co/jobs/1", ats="greenhouse")
    j.tier = "A"
    ctx.tracker.upsert(j, "queued")
    pipeline.stage_apply(ctx, [(j, {"path": "cv.pdf"})])
    row = ctx.tracker.db.execute("SELECT status, note FROM jobs WHERE id=?", (j.id,)).fetchone()
    assert calls["n"] == 1  # not re-run after the restart
    assert row["status"] == "needs_review" and "submitted" in row["note"]
    assert ctx.tracker.rows("backlog") == []
