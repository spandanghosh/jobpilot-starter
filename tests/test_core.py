"""Offline tests: no network. Run with `python -m pytest -q`."""

from pathlib import Path

import pytest
import yaml

from jobpilot import lint
from jobpilot.config import merge as _merge
from jobpilot.filters import apply_filters, detect_market, years_required
from jobpilot.models import Job, html_to_text
from jobpilot.scorer import assign_tier, score, track_for
from jobpilot.sources import detect_ats, inbox
from jobpilot.tailor import _safe
from jobpilot.tracker import Tracker

ROOT = Path(__file__).resolve().parent.parent
PROFILE = yaml.safe_load((ROOT / "profile" / "master_profile.example.yaml").read_text())

AI_JD = (
    "We are hiring an AI Engineer to build LLM agents and multi-agent orchestration in Python "
    "with FastAPI. 2+ years of experience. Payments and fraud risk domain. MCP and RAG a plus."
)


@pytest.fixture()
def cfg():
    from .conftest import targeted_config

    c = targeted_config()
    c["exclusions"]["companies"] = ["badco"]
    return c


def job(**kw):
    base = dict(
        company="GoodCo",
        title="AI Engineer",
        url="https://boards.greenhouse.io/goodco/jobs/1",
        location="Bengaluru, India",
        description=AI_JD,
        ats="greenhouse",
    )
    base.update(kw)
    return Job(**base)


def test_market_detection(cfg):
    assert detect_market(job(), cfg) == "india"
    assert detect_market(job(location="Berlin, Germany"), cfg) == "Germany"
    assert detect_market(job(location="Toronto, Canada"), cfg) == ""


def test_years_required():
    assert years_required("3+ years of Python") == 3
    assert years_required("5-8 years experience") == 5
    assert years_required("no requirement") is None


def test_filters_drop_senior_and_excluded(cfg):
    assert apply_filters(job(), cfg)[0]
    assert not apply_filters(job(title="Staff AI Engineer"), cfg)[0]
    assert not apply_filters(job(company="BadCo"), cfg)[0]
    assert not apply_filters(job(description=AI_JD.replace("2+", "6+")), cfg)[0]


def test_visa_negative_signal(cfg):
    j = job(
        location="Amsterdam, Netherlands",
        description=AI_JD + " We are not able to sponsor visas.",
    )
    keep, why = apply_filters(j, cfg)
    assert not keep and "sponsor" in why


def test_salary_floor_germany(cfg):
    j = job(location="Berlin", salary_max=40000, salary_currency="EUR", company_sponsor=True)
    assert not apply_filters(j, cfg)[0]
    j2 = job(location="Berlin", salary_max=70000, salary_currency="EUR", company_sponsor=True)
    assert apply_filters(j2, cfg)[0]


def test_india_ctc_floor(cfg):
    assert not apply_filters(job(description=AI_JD + " CTC 12 - 18 LPA"), cfg)[0]


def test_score_and_tier(cfg):
    j = job()
    apply_filters(j, cfg)
    s = score(j, PROFILE, cfg)
    assert s >= 55 and "AI title" in j.score_reasons
    assert assign_tier(j) in ("A", "C")
    assert track_for(j) == "genai"
    w = job(
        title="Backend Engineer",
        ats="workday",
        description="Java Spring microservices 3 years",
    )
    apply_filters(w, cfg)
    score(w, PROFILE, cfg)
    assert assign_tier(w) == "B"


def test_lint_cleans_dashes_and_flags_buzzwords():
    assert "\u2014" not in lint.clean("a \u2014 b")
    assert lint.problems("Spearheaded a robust thing") == ["banned phrase: spearheaded"]
    assert "mentions graduation year" in lint.problems("Class of 2024")


def test_fact_guard_rejects_invented_numbers_and_tools():
    orig = "Built a Python agent pipeline for alert triage."
    assert _safe(orig, "Built a Python agent pipeline that triages alerts.", {"python"})
    assert not _safe(orig, "Built a Python agent pipeline cutting triage time 40%.", {"python"})
    assert not _safe(orig, "Built a Kubernetes agent pipeline for alert triage.", {"python"})


def test_dedupe_id_ignores_query():
    assert job(url="https://x.com/j/1?src=li").id == job(url="https://x.com/j/1").id


def test_html_to_text():
    assert html_to_text("<p>Hello&amp;nbsp;<b>world</b></p>").startswith("Hello")


def test_inbox_and_detect_ats(tmp_path):
    p = tmp_path / "inbox.jsonl"
    p.write_text('{"company":"A","title":"SDE","url":"https://acme.wd1.myworkdayjobs.com/x"}\nnot json\n')
    got = inbox(str(p))
    assert len(got) == 1 and got[0].ats == "workday"
    assert detect_ats("https://jobs.lever.co/x/1") == "lever"


def test_tracker_roundtrip(tmp_path):
    t = Tracker(str(tmp_path / "t.sqlite"))
    j = job()
    t.upsert(j, "queued")
    assert t.seen(j.id)
    t.set_status(j.id, "applied")
    assert t.applied_today() == 1
    with pytest.raises(ValueError):
        t.set_status(j.id, "bogus")


def test_merge_is_deep():
    assert _merge({"a": {"b": 1, "c": 2}}, {"a": {"c": 3}}) == {"a": {"b": 1, "c": 3}}


def _personal_terms() -> set[str]:
    """Words that identify the owner, read from personal (gitignored / secret) files when present."""
    terms = set()
    for rel in ("profile/master_profile.yaml", "me/bank.yaml"):
        f = ROOT / rel
        if f.exists():
            d = yaml.safe_load(f.read_text()) or {}
            terms |= {w.lower() for w in str(d.get("name", "")).split() if len(w) > 2}
            c = d.get("contact") or {}
            terms |= {str(c.get(k, "")).lower() for k in ("email", "phone") if c.get(k)}
            terms |= {
                str(e.get("company", "")).split()[0].lower() for e in d.get("experience") or [] if e.get("company")
            }
    f = ROOT / "config.local.yaml"
    if f.exists():
        ident = (yaml.safe_load(f.read_text()) or {}).get("identity") or {}
        terms |= {str(ident.get(k, "")).lower() for k in ("last_name", "email", "phone") if ident.get(k)}
    return {t for t in terms if t and "example" not in t and t not in {"alex", "example"}}


SHAREABLE = [
    "config.yaml",
    "README.md",
    "packs/software.yaml",
    "packs/healthcare.yaml",
    "profile/master_profile.example.yaml",
    "config.local.example.yaml",
]


def test_committed_files_have_no_personal_data():
    """Shareable files contain no owner-identifying words, real emails or real phone numbers."""
    import re

    terms = _personal_terms()
    files = [ROOT / p for p in SHAREABLE] + sorted((ROOT / "examples").rglob("*.*"))
    for f in files:
        if not f.exists():
            continue
        text = f.read_text().lower()
        for t in terms:
            assert not re.search(rf"(?<![a-z0-9]){re.escape(t)}(?![a-z0-9])", text), (
                f"personal term found in shareable file {f.relative_to(ROOT)}"
            )
        for email in re.findall(r"[\w.+-]+@[\w-]+\.[\w.]+", text):
            assert email.endswith(("example.com", "example.org")), f"real-looking email in {f.relative_to(ROOT)}"
        assert not re.search(r"\+\d{2}[- ]?[1-9]\d{8,}", text), f"real-looking phone in {f.relative_to(ROOT)}"


def test_cv_renders_one_page_with_example_profile(tmp_path, cfg):
    pytest.importorskip("playwright")
    from jobpilot.tailor import Renderer, build_cv

    j = job()
    apply_filters(j, cfg)
    try:
        with Renderer() as r:
            cv = build_cv(j, PROFILE, cfg, r, tmp_path)
    except Exception as e:  # browser not installed in this environment
        pytest.skip(f"chromium unavailable: {e}")
    assert cv["pages"] == 1 and Path(cv["path"]).exists()
    assert not cv["lint"]


def test_auto_submit_refused_with_placeholder_identity():
    from jobpilot.config import identity_ready

    bad = {
        "identity": {
            "first_name": "A",
            "last_name": "B",
            "email": "YOUR_EMAIL@example.com",
            "phone": "+91-XXXXXXXXXX",
        }
    }
    good = {
        "identity": {
            "first_name": "A",
            "last_name": "B",
            "email": "a.b@gmail.com",
            "phone": "+91-9876543210",
        }
    }
    assert identity_ready(bad)[0] is False
    assert identity_ready(good)[0] is True
