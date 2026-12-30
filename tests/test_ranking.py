"""Ranking quality on realistic postings: duplicates collapse, scores spread in a sensible order."""

from jobpilot import pipeline
from jobpilot.config import load_config, load_profile
from jobpilot.filters import apply_filters
from jobpilot.models import Job
from jobpilot.report import RunReport
from jobpilot.scorer import score
from jobpilot.tracker import Tracker

FINTECH_AGENT = (
    "Build LLM agents and multi-agent orchestration in Python and FastAPI for payments fraud and "
    "AML compliance. RAG, MCP, evaluation, production reliability. 2+ years of experience."
)
BACKEND = "Backend services in Java and Spring Boot microservices, REST APIs, Redis, cloud. 3+ years of experience."
INFRA_GO = (
    "Kubernetes operators in Go (golang), Terraform, SRE on-call, networking, kernel tuning, devops. "
    "Some Python. 3+ years of experience."
)
LIFE_SCI = (
    "Applied AI engineer for molecular design and drug discovery with chemistry and biology teams. "
    "Python, LLM agents. 3+ years of experience."
)


def _job(title, desc, url):
    return Job(company="Co", title=title, url=url, location="Bengaluru, India", description=desc, ats="greenhouse")


def _scored(sandbox, title, desc, url="https://x/1"):
    cfg = load_config(sandbox)
    prof = load_profile(sandbox)
    j = _job(title, desc, url)
    apply_filters(j, cfg)
    return score(j, prof, cfg)


def test_scores_spread_in_sensible_order(sandbox):
    a = _scored(sandbox, "AI Engineer", FINTECH_AGENT)
    b = _scored(sandbox, "Backend Engineer", BACKEND)
    c = _scored(sandbox, "Software Engineer", INFRA_GO)
    d = _scored(sandbox, "Applied AI Engineer", LIFE_SCI)
    assert a > b > c, (a, b, c)
    assert a - d >= 15, (a, d)  # off-domain penalised clearly
    assert a <= 100 and c >= 0


def test_scores_do_not_saturate(sandbox):
    assert _scored(sandbox, "AI Engineer", FINTECH_AGENT) < 97


def _ctx(sandbox, jobs):
    (sandbox / "data" / "target_companies.yaml").write_text("companies:\n  - {name: F, slug: f, ats: greenhouse}\n")
    cfg = load_config(sandbox)
    return pipeline.Ctx(
        cfg=cfg,
        profile=load_profile(sandbox),
        tracker=Tracker(cfg["paths"]["db"]),
        report=RunReport("t"),
        fetchers={"greenhouse": lambda c, bad: jobs},
    )


def test_same_role_under_five_links_collapses_to_one(sandbox):
    jobs = [
        Job(
            company="Rubrik",
            title="Senior AI Engineer - Enterprise Agentic Systems",
            url=f"https://boards.greenhouse.io/rubrik/jobs/{i}",
            location="Bengaluru, India",
            description=FINTECH_AGENT,
            ats="greenhouse",
        )
        for i in range(5)
    ]
    ctx = _ctx(sandbox, jobs)
    batch = pipeline.stage_select(ctx, pipeline.stage_fetch(ctx))
    assert len(batch) == 1
    assert sum(1 for r in ctx.tracker.rows("all_visible") if "duplicate role" in (r["note"] or "")) == 0
    # duplicates are recorded as filtered (not visible in tracker export, still in DB)
    n = ctx.tracker.db.execute("SELECT COUNT(*) FROM jobs WHERE note LIKE 'duplicate role%'").fetchone()[0]
    assert n == 4


def test_role_applied_earlier_is_not_applied_again(sandbox):
    first = Job(
        company="Acme",
        title="AI Engineer",
        url="https://boards.greenhouse.io/acme/jobs/1",
        location="Bengaluru, India",
        description=FINTECH_AGENT,
        ats="greenhouse",
    )
    ctx = _ctx(sandbox, [])
    ctx.tracker.upsert(first, "queued")
    ctx.tracker.set_status(first.id, "applied", "submitted")
    repost = Job(
        company="Acme",
        title="AI Engineer",
        url="https://boards.greenhouse.io/acme/jobs/999",
        location="Bengaluru, India",
        description=FINTECH_AGENT,
        ats="greenhouse",
    )
    assert pipeline.stage_select(ctx, [repost]) == []


def test_different_roles_same_company_both_kept(sandbox):
    jobs = [
        Job(
            company="Acme",
            title="AI Engineer",
            url="https://boards.greenhouse.io/acme/jobs/1",
            location="Bengaluru, India",
            description=FINTECH_AGENT,
            ats="greenhouse",
        ),
        Job(
            company="Acme",
            title="Backend Engineer",
            url="https://boards.greenhouse.io/acme/jobs/2",
            location="Bengaluru, India",
            description=BACKEND + " Python FastAPI agents LLM",
            ats="greenhouse",
        ),
    ]
    ctx = _ctx(sandbox, jobs)
    assert len(pipeline.stage_select(ctx, pipeline.stage_fetch(ctx))) == 2


# ---------------------------------------------------------------- backlog re-evaluation
import sqlite3  # noqa: E402


def test_old_database_is_migrated_in_place(tmp_path):
    db = tmp_path / "old.sqlite"
    con = sqlite3.connect(db)
    con.execute(
        "CREATE TABLE jobs (id TEXT PRIMARY KEY, company TEXT, title TEXT, url TEXT, location TEXT, "
        "market TEXT, ats TEXT, source TEXT, score REAL, reasons TEXT, tier TEXT, status TEXT, cv_path TEXT, "
        "note TEXT, first_seen TEXT, updated TEXT, applied_at TEXT, follow_up TEXT)"
    )
    con.commit()
    con.close()
    t = Tracker(str(db))
    cols = {r["name"] for r in t.db.execute("PRAGMA table_info(jobs)")}
    assert {"description", "company_sponsor"} <= cols
    t.upsert(Job(company="A", title="B", url="https://a", description="text"), "new")


def test_backlog_scores_are_recalculated_and_duplicates_collapse(sandbox):
    ctx = _ctx(sandbox, [])
    for i in range(2):  # same role twice, stored with an inflated old score
        j = Job(
            company="OpenAI",
            title="Applied AI Engineer, Mid-Market Enterprise",
            url=f"https://jobs.ashbyhq.com/openai/{i}",
            location="Bengaluru, India",
            description=FINTECH_AGENT,
            ats="ashby",
        )
        j.score, j.tier = 95.0, "C"
        ctx.tracker.upsert(j, "new", "backlog: over today's cap")
    batch = pipeline.stage_select(ctx, [])
    assert len(batch) == 1
    assert batch[0].score != 95.0


def test_backlog_without_description_is_dropped(sandbox):
    ctx = _ctx(sandbox, [])
    ctx.tracker.upsert(
        Job(company="A", title="AI Engineer", url="https://a/1", location="Bengaluru"), "new", "backlog: x"
    )
    assert pipeline.stage_select(ctx, []) == []
    assert ctx.tracker.status_of(Job(company="A", title="AI Engineer", url="https://a/1").id) == "filtered"


def test_backlogged_job_seen_again_is_reevaluated_not_skipped(sandbox):
    j = Job(
        company="Acme",
        title="AI Engineer",
        url="https://boards.greenhouse.io/acme/jobs/7",
        location="Bengaluru, India",
        description=FINTECH_AGENT,
        ats="greenhouse",
    )
    ctx = _ctx(sandbox, [j])
    ctx.tracker.upsert(j, "new", "backlog: over today's cap")
    batch = pipeline.stage_select(ctx, pipeline.stage_fetch(ctx))
    assert [b.url for b in batch] == [j.url]


def test_low_priority_market_costs_points(sandbox):
    india = _scored(sandbox, "AI Engineer", FINTECH_AGENT)
    cfg = load_config(sandbox)
    prof = load_profile(sandbox)
    us = Job(
        company="Co",
        title="AI Engineer",
        url="https://x/9",
        location="New York, United States",
        description=FINTECH_AGENT + " We offer visa sponsorship.",
        ats="greenhouse",
    )
    apply_filters(us, cfg)
    assert score(us, prof, cfg) < india
