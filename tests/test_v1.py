"""V1: profession packs, Markdown profiles, multi-profile runs, weekly pilot report, bank checks."""

import csv
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import re

import pytest
import yaml

from jobpilot import pipeline, weekly
from jobpilot.bank import check_bank
from jobpilot.config import ConfigError, _normalise_bullets, load_config, load_profile
from jobpilot.filters import apply_filters
from jobpilot.models import Job
from jobpilot.packs import PackError, load_pack
from jobpilot.profiles import load_profiles, parse_markdown
from jobpilot.report import RunReport
from jobpilot.scorer import score, track_for
from jobpilot.tracker import Tracker

ROOT = Path(__file__).resolve().parent.parent
GOLDEN = json.loads((Path(__file__).parent / "fixtures" / "golden_scores.json").read_text())

ICU_JD = (
    "Staff Nurse, Adult ICU. Care for ventilated patients in intensive care, medication administration, "
    "infection control, BLS and ACLS required, NMBI registration. 2+ years of experience."
)
SOFTWARE_JD = "Backend engineer: Java, Spring Boot microservices, Kubernetes, Go. 3+ years of experience."


def _nurse_bank():
    b = yaml.safe_load((Path(__file__).parent / "fixtures" / "nurse_bank.yaml").read_text())
    _normalise_bullets(b["experience"], "e")
    return b


# ---------------------------------------------------------------- packs
def test_golden_scores_unchanged_by_the_pack_refactor(sandbox):
    """The software pack reproduces the pre-refactor scores exactly (example bank)."""
    bank = yaml.safe_load((ROOT / "profile" / "master_profile.example.yaml").read_text())
    _normalise_bullets(bank["experience"], "e")
    _normalise_bullets(bank["projects"], "p")
    cfg = load_config(sandbox)
    markets = yaml.safe_load((Path(__file__).parent / "fixtures" / "golden_markets.yaml").read_text())["markets"]
    cfg["international"] = {"enabled": True, "markets": markets}  # the 8 markets the golden scores used
    for key, (want_score, want_track) in GOLDEN.items():
        title, loc, desc = key.split("|", 2)
        j = Job(company="Co", title=title, url="u" + key, location=loc, description=desc, company_sponsor=True)
        apply_filters(j, cfg)
        assert [score(j, bank, cfg), track_for(j)] == [want_score, want_track], key


def test_nurse_profile_ranks_icu_job_with_healthcare_pack():
    cfg = load_config()
    hc = load_pack("healthcare")
    bank = _nurse_bank()
    icu = Job(company="H", title="Staff Nurse - ICU", url="u1", location="Dublin, Ireland", description=ICU_JD)
    sw = Job(company="S", title="Backend Engineer", url="u2", location="Dublin, Ireland", description=SOFTWARE_JD)
    a, b = score(icu, bank, cfg, hc), score(sw, bank, cfg, hc)
    assert a >= 70 and b < 30, (a, b)
    assert track_for(icu, hc) == "critical-care"


def test_unknown_pack_is_a_clear_error():
    with pytest.raises(PackError, match="not found"):
        load_pack("astronaut")
    with pytest.raises(PackError, match="invalid"):
        load_pack("../etc/passwd")


# ---------------------------------------------------------------- profiles
def _write_profile(root: Path, name: str, body: str):
    d = root / "me" / "profiles"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{name}.md").write_text(body)


PROFILE_A = """---
name: ai
pack: software
daily_cap: 4
titles_include: [ai engineer]
home: {country: India, cities: [bengaluru]}
---
AI roles."""
PROFILE_B = """---
name: backend
pack: software
daily_cap: 4
titles_include: [backend engineer, ai engineer]
home: {country: India, cities: [bengaluru]}
---
Backend roles."""


def test_profile_markdown_parsing_and_errors(sandbox):
    meta, notes = parse_markdown(PROFILE_A)
    assert meta["name"] == "ai" and notes == "AI roles."
    with pytest.raises(ConfigError, match="YAML header"):
        parse_markdown("no header here")
    (sandbox / "config.local.yaml").unlink()  # no fallback titles, so the empty-titles warning shows
    _write_profile(sandbox, "typo", "---\nname: t\ntitles_inclde: [x]\n---\n")
    ps = load_profiles(load_config(sandbox), sandbox)
    assert any("unknown key 'titles_inclde'" in w for w in ps[0].warnings)
    assert any("titles_include is empty" in w for w in ps[0].warnings)


def test_no_profiles_falls_back_to_default(sandbox):
    ps = load_profiles(load_config(sandbox), sandbox)
    assert [p.name for p in ps] == ["default"]


def test_inactive_profiles_skipped_and_duplicates_rejected(sandbox):
    _write_profile(sandbox, "a", PROFILE_A)
    _write_profile(sandbox, "off", PROFILE_B.replace("name: backend", "name: off\nactive: false"))
    assert [p.name for p in load_profiles(load_config(sandbox), sandbox)] == ["ai"]
    _write_profile(sandbox, "dup", PROFILE_A)
    with pytest.raises(ConfigError, match="two profiles"):
        load_profiles(load_config(sandbox), sandbox)


def test_profile_exclusions_add_to_global(sandbox):
    (sandbox / "config.yaml").write_text("exclusions: {companies: [globalco], domains: []}\n")
    _write_profile(
        sandbox, "a", PROFILE_A.replace("pack: software", "pack: software\nexclusions: {companies: [localco]}")
    )
    p = load_profiles(load_config(sandbox), sandbox)[0]
    assert p.cfg["exclusions"]["companies"] == ["globalco", "localco"]


def test_example_profiles_are_valid(sandbox):
    import shutil

    shutil.copytree(ROOT / "examples" / "me", sandbox / "me")
    shutil.copytree(ROOT / "packs", sandbox / "packs", dirs_exist_ok=True)
    (sandbox / "data" / "healthcare_companies.yaml").write_text("companies: []\n")
    names = [p.name for p in load_profiles(load_config(sandbox), sandbox, only=None)]
    assert names == ["software-engineer"]  # the nurse example ships inactive
    nurse = load_profiles(load_config(sandbox), sandbox, only="icu-nurse-ireland")[0]
    assert nurse.pack["name"] == "healthcare" and nurse.cfg["home"]["country"] == "Ireland"


# ---------------------------------------------------------------- multi-profile runs
FINTECH = "Build LLM agents in Python and FastAPI for payments risk. MCP, RAG. 2+ years of experience."


def _jobs():
    return [
        Job(
            company=f"Co{i}",
            title="AI Engineer",
            url=f"https://boards.greenhouse.io/c{i}/jobs/{i}",
            location="Bengaluru, India",
            description=FINTECH,
            ats="greenhouse",
        )
        for i in range(3)
    ] + [
        Job(
            company="Be",
            title="Backend Engineer",
            url="https://boards.greenhouse.io/be/jobs/9",
            location="Bengaluru, India",
            description="Java Spring Boot microservices REST APIs Redis. 3+ years.",
            ats="greenhouse",
        )
    ]


def _ctx(sandbox):
    (sandbox / "data" / "target_companies.yaml").write_text("companies:\n  - {name: F, slug: f, ats: greenhouse}\n")
    cfg = load_config(sandbox)
    return pipeline.Ctx(
        cfg=cfg,
        profile=load_profile(sandbox),
        tracker=Tracker(cfg["paths"]["db"]),
        report=RunReport("run"),
        dry_run=True,
        fetchers={"greenhouse": lambda c, bad: _jobs()},
    )


def test_job_is_never_taken_by_two_profiles(sandbox, monkeypatch):
    from jobpilot import tailor

    monkeypatch.setattr(tailor, "Renderer", type("R", (), {"__enter__": lambda s: s, "__exit__": lambda s, *a: False}))
    monkeypatch.setattr(
        tailor,
        "build_cv",
        lambda j, *a, **k: {"path": "cv.pdf", "lint": [], "track": "genai", "bullets": ["b"], "html": "<p>cv</p>"},
    )
    _write_profile(sandbox, "1-ai", PROFILE_A)
    _write_profile(sandbox, "2-backend", PROFILE_B)
    ctx = _ctx(sandbox)
    pipeline.run_profiles(ctx, load_profiles(ctx.cfg, sandbox))
    rows = ctx.tracker.rows("needs_review")
    by_profile = {}
    for r in rows:
        by_profile.setdefault(r["profile"], []).append(r["company"])
    # ai profile (cap 4 -> 2 per run) takes 2 AI jobs; backend profile gets the backend job + remaining AI job
    assert len(by_profile["ai"]) == 2
    assert "Be" in by_profile["backend"]
    assert not set(by_profile["ai"]) & set(by_profile["backend"])
    assert ctx.tracker.db.execute("SELECT cv_html FROM jobs WHERE cv_html != ''").fetchone()[0] == "<p>cv</p>"


def test_job_filtered_by_one_profile_is_still_open_to_another(sandbox, monkeypatch):
    from jobpilot import tailor

    monkeypatch.setattr(tailor.Renderer, "__enter__", lambda s: (_ for _ in ()).throw(tailor.RenderUnavailable("x")))
    _write_profile(sandbox, "1-ai", PROFILE_A)  # rejects "Backend Engineer" by title
    _write_profile(sandbox, "2-backend", PROFILE_B)
    ctx = _ctx(sandbox)
    pipeline.run_profiles(ctx, load_profiles(ctx.cfg, sandbox))
    be = ctx.tracker.db.execute("SELECT status, profile FROM jobs WHERE company='Be'").fetchone()
    assert be["profile"] == "backend" and be["status"] == "new"  # picked by backend (backlog: no renderer)


# ---------------------------------------------------------------- weekly pilot report
def _applied(t, company, title, days_ago, now, profile="ai", angle="genai"):
    j = Job(
        company=company,
        title=title,
        url=f"https://jobs.lever.co/{company}/1",
        location="Bengaluru",
        market="india",
        profile=profile,
    )
    t.upsert(j, "queued")
    t.save_cv(j.id, {"track": angle, "bullets": ["Built an agent pipeline", "Shipped tests"], "html": "<p>CV</p>"})
    t.record_outcome(j.id, "applied", "submitted")
    when = (now - timedelta(days=days_ago)).isoformat(timespec="seconds")
    t.db.execute("UPDATE jobs SET applied_at=? WHERE id=?", (when, j.id))
    t.db.commit()


def test_weekly_report_lists_every_application_with_its_cv(tmp_path):
    now = datetime(2026, 12, 27, 15, 37, tzinfo=timezone.utc)
    t = Tracker(str(tmp_path / "t.sqlite"))
    _applied(t, "Acme", "AI Engineer", 1, now)
    _applied(t, "Beta", "Backend Engineer", 3, now, profile="backend", angle="backend")
    _applied(t, "Old", "AI Engineer", 9, now)  # previous week
    title, md = weekly.run(t, str(tmp_path / "out"), now=now)
    assert "2 applications" in title and "+1 vs previous week (1)" in title
    assert "https://jobs.lever.co/Acme/1" in md and "CV angle **genai**" in md and "Built an agent pipeline" in md
    assert "| backend | 1 |" in md
    rows = list(csv.DictReader(open(tmp_path / "out" / "weekly" / "applications.csv")))
    assert {r["company"] for r in rows} == {"Acme", "Beta"} and all(r["outcome"] == "" for r in rows)
    assert rows[0]["cv_file"]  # exact CV rebuilt (PDF or HTML fallback)
    assert any((tmp_path / "out" / "weekly" / "cvs").iterdir())


def test_weekly_report_with_no_applications(tmp_path):
    title, md = weekly.run(Tracker(str(tmp_path / "t.sqlite")), str(tmp_path / "out"))
    assert "0 applications" in title and "No applications this week" in md


# ---------------------------------------------------------------- bank check
def test_bank_check_flags_invented_numbers_and_tools(tmp_path):
    cv = tmp_path / "cv.txt"
    cv.write_text("Cared for ventilated patients in a 20-bed adult intensive care unit. Epic.")
    bank = _nurse_bank()
    bank["experience"][0]["bullets"].append({"text": "Cut readmissions by 35% using Cerner.", "tags": ["ehr"]})
    problems = check_bank(bank, cv)
    assert any("'35%'" in p for p in problems) and any("'Cerner'" in p for p in problems)
    assert not any("20-bed" in p and "number" in p for p in problems)


def test_template_export_has_no_personal_data(tmp_path):
    """The shareable export drops me/ and personal files, and no owner-identifying term survives."""
    import subprocess

    from .test_core import _personal_terms

    if subprocess.run(["git", "-C", str(ROOT), "rev-parse"], capture_output=True).returncode != 0:
        pytest.skip("not a git checkout")
    dest = tmp_path / "tpl"
    subprocess.run([str(ROOT / "scripts" / "export_template.sh"), str(dest)], check=True, capture_output=True)
    files = [p for p in dest.rglob("*") if p.is_file() and ".git" not in p.parts]
    assert files and not (dest / "me").exists()
    assert (dest / "examples" / "me" / "bank.yaml").exists() and (dest / "CLAUDE.md").exists()
    terms = _personal_terms()
    for p in files:
        text = p.read_text(errors="ignore").lower()
        for t in terms:
            assert not re.search(rf"(?<![a-z0-9]){re.escape(t)}(?![a-z0-9])", text), (
                f"personal term in exported {p.relative_to(dest)}"
            )


# ---------------------------------------------------------------- review regressions (C1, C2)
def _sel_ctx(sandbox):
    cfg = load_config(sandbox)
    return pipeline.Ctx(
        cfg=cfg, profile=load_profile(sandbox), tracker=Tracker(cfg["paths"]["db"]), report=RunReport("run")
    )


def _role(i, company="Co", title="AI Engineer", source="greenhouse"):
    return Job(
        company=company,
        title=title,
        url=f"https://boards.greenhouse.io/co/jobs/{i}",
        location="Bengaluru, India",
        description=FINTECH,
        ats="greenhouse",
        source=source,
    )


def test_c1_backlog_duplicate_role_is_never_applied_twice(sandbox):
    ctx = _sel_ctx(sandbox)
    a, b = _role(1), _role(2)
    ctx.tracker.upsert(a, "new", "backlog: over today's cap")  # A waits in the backlog
    batch = pipeline.stage_select(ctx, [b, a])  # run 1: B fetched first
    assert [j.url for j in batch] == [b.url]
    ctx.tracker.record_outcome(b.id, "applied", "submitted")
    assert ctx.tracker.status_of(a.id) == "filtered"  # A closed as a duplicate role
    ctx2 = _sel_ctx(sandbox)
    ctx2.tracker = ctx.tracker
    assert pipeline.stage_select(ctx2, []) == []  # run 2: A not fetched, not picked


def test_c1_backlog_loop_checks_roles_applied_in_earlier_runs(sandbox):
    ctx = _sel_ctx(sandbox)
    a, b = _role(1), _role(2)
    ctx.tracker.upsert(b, "queued")
    ctx.tracker.record_outcome(b.id, "applied", "submitted")
    ctx.tracker.upsert(a, "new", "backlog: over today's cap")
    assert pipeline.stage_select(ctx, []) == []


def test_c2_rejected_or_skipped_roles_are_not_reopened(sandbox):
    for final in ("rejected", "skipped"):
        ctx = _sel_ctx(sandbox)
        a, b = _role(1, company=f"X{final}"), _role(2, company=f"X{final}")
        ctx.tracker.upsert(a, "queued")
        ctx.tracker.set_status(a.id, final, "by the user")
        ctx.tracker.upsert(b, "filtered", "duplicate role (same company and title)")
        assert pipeline.stage_select(ctx, [b]) == [], final


def test_c2_filtered_is_final_for_the_same_profile(sandbox):
    ctx = _sel_ctx(sandbox)
    j = _role(5)
    j.profile = "default"  # rows written by runs carry their profile
    ctx.tracker.upsert(j, "filtered", "excluded company")
    assert pipeline.stage_select(ctx, [j]) == []  # default profile: stays filtered
    other = _sel_ctx(sandbox)
    other.tracker, other.profile_name = ctx.tracker, "someone-else"
    assert [x.url for x in pipeline.stage_select(other, [j])] == [j.url]  # a different profile may take it


# ---------------------------------------------------------------- review fixes (H1, M1, M2, L1, L2)
@pytest.mark.parametrize(
    "home,label,market,expected",
    [
        ("United Kingdom", "Do you require sponsorship to work in the UK?", "United Kingdom", "No"),
        ("United Kingdom", "Are you authorized to work in the UK?", "United Kingdom", "Yes"),
        ("Ireland", "Are you authorised to work in the EU?", "Ireland", "Yes"),
        ("Ireland", "Do you need visa sponsorship to work in the EEA?", "Ireland", "No"),
        ("United States", "Are you legally authorized to work in the United States?", "United States", "Yes"),
        ("USA", "Will you require sponsorship for the US?", "United States", "No"),
        ("India", "Are you authorised to work in the EU?", "Germany", "No"),
        ("Germany", "Do you require sponsorship?", "Germany", "No"),
    ],
)
def test_h1_legal_answers_for_any_home_country(home, label, market, expected):
    from jobpilot.apply.answers import resolve

    assert resolve(label, {}, market, home)[0] == expected


def test_m1_one_broken_profile_does_not_stop_the_others(sandbox):
    _write_profile(sandbox, "a", PROFILE_A)
    _write_profile(sandbox, "broken", "---\nname: [unclosed\n---\n")
    errors = []
    ps = load_profiles(load_config(sandbox), sandbox, errors=errors)
    assert [p.name for p in ps] == ["ai"] and errors and "broken.md" in errors[0]
    with pytest.raises(ConfigError):
        load_profiles(load_config(sandbox), sandbox)  # strict mode still raises (profiles command)


def test_l1_profile_can_only_turn_auto_submit_off(sandbox):
    (sandbox / "config.local.yaml").write_text(
        (sandbox / "config.local.yaml").read_text() + "\napply: {auto_submit: false}\n"
    )
    _write_profile(sandbox, "on", PROFILE_A.replace("pack: software", "pack: software\nauto_submit: true"))
    p = load_profiles(load_config(sandbox), sandbox)[0]
    assert p.cfg["apply"]["auto_submit"] is False and any("ignored" in w for w in p.warnings)
    (sandbox / "config.local.yaml").write_text(
        (sandbox / "config.local.yaml").read_text() + "\napply: {auto_submit: true}\n"
    )
    _write_profile(sandbox, "on", PROFILE_A.replace("pack: software", "pack: software\nauto_submit: false"))
    assert load_profiles(load_config(sandbox), sandbox)[0].cfg["apply"]["auto_submit"] is False


def test_l2_default_is_a_reserved_profile_name(sandbox):
    _write_profile(sandbox, "x", PROFILE_A.replace("name: ai", "name: default"))
    with pytest.raises(ConfigError, match="reserved"):
        load_profiles(load_config(sandbox), sandbox)


def test_m2_example_identity_is_never_used_for_submitting():
    from jobpilot.config import identity_ready

    ex = yaml.safe_load((ROOT / "examples" / "me" / "identity.yaml").read_text())
    assert identity_ready(ex)[0] is False
    assert "daily_application_cap" not in ex and "apply" not in ex  # examples don't override your settings


def test_profile_change_rescores_filtered_rows_once(sandbox, tmp_path):
    ctx = _sel_ctx(sandbox)
    a, b = _role(11, company="Ra"), _role(12, company="Rb")
    for j in (a, b):
        j.profile = "default"
        ctx.tracker.upsert(j, "filtered", "score 40 < 55")  # rejected under an older profile
    prof = tmp_path / "p.md"
    prof.write_text("---\nname: p\n---\nv1\n")
    ctx.profile_hash = pipeline.profile_file_hash(prof)
    assert [x.url for x in pipeline.stage_select(ctx, [a])] == [a.url]  # new hash: re-scored, picked
    assert ctx.tracker.meta_get("profile_hash:default") == ctx.profile_hash
    again = _sel_ctx(sandbox)
    again.tracker, again.profile_hash = ctx.tracker, ctx.profile_hash
    assert pipeline.stage_select(again, [b]) == []  # same hash: filtered stays final
    prof.write_text("---\nname: p\n---\nv2\n")
    changed = _sel_ctx(sandbox)
    changed.tracker, changed.profile_hash = ctx.tracker, pipeline.profile_file_hash(prof)
    assert [x.url for x in pipeline.stage_select(changed, [b])] == [b.url]  # edited profile: once more
    assert pipeline.profile_file_hash(tmp_path / "missing.md") is None


def test_backlog_job_missing_from_its_loaded_board_is_closed_not_picked(sandbox):
    ctx = _sel_ctx(sandbox)
    gone = _role(1, company="Level AI", title="Senior Backend Engineer")
    other = _role(2, company="Level AI", title="ML Engineer")
    away = _role(3, company="Quietco", title="Backend Engineer")  # its board didn't load today
    inbox = _role(4, company="Level AI", title="Data Engineer", source="inbox")  # added by hand: can't judge
    ctx.tracker.upsert(gone, "new", "backlog: over today's cap")
    ctx.tracker.upsert(away, "new", "backlog: over today's cap")
    ctx.tracker.upsert(inbox, "new", "backlog: over today's cap")
    batch = pipeline.stage_select(ctx, [other])
    closed = ctx.tracker.db.execute("SELECT id FROM jobs WHERE note LIKE '%posting closed%'").fetchall()
    assert [r["id"] for r in closed] == [gone.id]
    assert gone.url not in [j.url for j in batch]
    assert ctx.tracker.status_of(gone.id) == "filtered"
    assert (
        ctx.tracker.status_of(away.id) != "filtered"
        or "closed" not in (ctx.tracker.db.execute("SELECT note FROM jobs WHERE id=?", (away.id,)).fetchone()["note"])
    )
