"""Contact finding (posting, company site, Hunter), no guessing, caps, cache, quality gate.
All HTTP is faked; no network."""

import json
from datetime import datetime, timedelta, timezone

import pytest

from jobpilot import contacts, outreach, outreach_check
from jobpilot.models import Job
from jobpilot.tracker import Tracker

BANK = {
    "name": "Test Person",
    "contact": {"linkedin": "https://www.linkedin.com/in/test-person/"},
    "experience": [
        {
            "company": "Payco",
            "title": "Software Engineer 2",
            "bullets": [
                {
                    "text": "Built an agent pipeline in Python that triages merchant alerts.",
                    "tags": ["agents", "python"],
                },
                {"text": "Wrote internal tooling.", "tags": ["tooling"]},
            ],
        },
        {
            "company": "Bankco",
            "title": "Software Engineer",
            "bullets": [{"text": "Built Java Spring Boot microservices for onboarding.", "tags": ["java", "backend"]}],
        },
    ],
}
CFG = {
    "outreach": {
        "per_night_max": 5,
        "hunter_api_key_env": "HUNTER_API_KEY",  # pragma: allowlist secret (env var name)
        "no_email_companies": ["Celonis"],
    }
}


class Resp:
    def __init__(self, status=200, text="", url="", data=None):
        self.status_code, self.text, self.url, self._data = status, text, url, data

    def json(self):
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class FakeHTTP:
    """Maps URL -> Resp; records every URL requested."""

    def __init__(self, pages=None):
        self.pages, self.calls = pages or {}, []

    def get(self, url, **kw):
        self.calls.append(url)
        r = self.pages.get(url)
        if r is None and url.startswith("https://dns.google/resolve?"):  # every domain has mail unless a test says no
            return Resp(data={"Status": 0, "Answer": [{"type": 15, "data": "10 mx.example.net."}]})
        if r is None:
            return Resp(404, "", url)
        r.url = r.url or url
        return r


def job(company="Acme", url="https://boards.greenhouse.io/acme/jobs/1", desc="", title="AI Engineer"):
    return Job(company=company, title=title, url=url, description=desc)


# ---------------------------------------------------------------- (a) posting
def test_posting_email_extracted_with_highest_confidence():
    html = '<p>Questions? Write to <a href="mailto:talent@acme.io">our team</a> or jane.doe@acme.io.</p>'
    got = contacts.find_contacts(job(url="https://acme.io/careers/1"), html, cfg=CFG, http=FakeHTTP(), env={})
    assert [c["email"] for c in got] == ["talent@acme.io", "jane.doe@acme.io"]
    assert got[0]["source"] == "job_posting" and got[0]["confidence"] >= 0.95


def test_noreply_and_non_recruiting_addresses_skipped():
    text = "Contact no-reply@acme.io, privacy@acme.io, accommodations@acme.io, logo@2x.png, x@greenhouse.io"
    assert contacts.find_contacts(job(), text, cfg=CFG, http=FakeHTTP(), env={}) == []
    assert contacts.usable("noreply@acme.io") is False and contacts.usable("do-not-reply@acme.io") is False
    assert contacts.usable("careers@acme.io") is True


# ---------------------------------------------------------------- no guessing
def test_no_domain_guessed_from_ats_slug_and_nothing_generated():
    http = FakeHTTP()
    got = contacts.find_contacts(
        job(url="https://jobs.lever.co/acme/123"), "No addresses here.", cfg=CFG, http=http, env={"HUNTER_API_KEY": "k"}
    )
    assert got == []
    # no site fetch, no Hunter: the domain isn't known for certain (only the free Wikidata lookup was tried)
    assert http.calls and all(u.startswith("https://www.wikidata.org/") for u in http.calls)
    assert contacts.company_domain(job(url="https://boards.greenhouse.io/acme/jobs/1")) == ""
    assert contacts.company_domain(job(url="https://careers.acme.co.in/job/1")) == "acme.co.in"
    assert not hasattr(outreach, "email_guesses") and not hasattr(contacts, "email_guesses")


def test_company_site_at_most_three_pages_and_only_on_domain_recruiting_addresses():
    http = FakeHTTP(
        {
            "https://acme.io/careers": Resp(text="Send your CV to careers@acme.io or sales@acme.io or hr@agency.com"),
            "https://acme.io/jobs": Resp(text="moved", url="https://jobs.lever.co/acme"),  # redirected off-domain
            "https://acme.io/contact": Resp(text="<a href='mailto:recruiting@acme.io'>Recruiting</a>"),
        }
    )
    got = contacts.find_contacts(job(url="https://acme.io/careers/1"), "", cfg=CFG, http=http, env={})
    assert [c["email"] for c in got] == ["careers@acme.io", "recruiting@acme.io"]
    assert all(c["source"].startswith("company_site:") for c in got)
    pages = [u for u in http.calls if not u.endswith("robots.txt") and "://dns.google/" not in u]
    assert pages == ["https://acme.io/careers", "https://acme.io/jobs", "https://acme.io/contact"]


def test_robots_txt_disallow_is_honoured():
    http = FakeHTTP(
        {
            "https://acme.io/robots.txt": Resp(text="User-agent: *\nDisallow: /careers\nDisallow: /jobs\n"),
            "https://acme.io/careers": Resp(text="careers@acme.io"),
        }
    )
    contacts.find_contacts(job(url="https://acme.io/x"), "", cfg=CFG, http=http, env={})
    assert "https://acme.io/careers" not in http.calls and "https://acme.io/contact" in http.calls


# ---------------------------------------------------------------- (c) Hunter
def _hunter(emails):
    return Resp(data={"data": {"emails": emails}})


def test_hunter_only_with_key_and_only_valid_addresses():
    emails = [
        {
            "value": "r@acme.io",
            "position": "Technical Recruiter",
            "verification": {"status": "valid"},
            "confidence": 90,
        },
        {"value": "g@acme.io", "position": "Talent Partner", "verification": {"status": "accept_all"}},
        {"value": "s@acme.io", "position": "Sales Lead", "verification": {"status": "valid"}},
    ]
    http = FakeHTTP({contacts.HUNTER_URL: _hunter(emails)})
    j = job(url="https://acme.io/x")
    assert contacts.find_contacts(j, "", cfg=CFG, http=http, env={}) == []  # no key: Hunter never called
    assert contacts.HUNTER_URL not in http.calls
    got = contacts.find_contacts(j, "", cfg=CFG, http=http, env={"HUNTER_API_KEY": "k"})
    assert [c["email"] for c in got] == ["r@acme.io"] and got[0]["source"] == "hunter"
    assert got[0]["confidence"] < outreach_check.HIGH_CONFIDENCE


# ---------------------------------------------------------------- cache
def test_company_results_cached_for_30_days(tmp_path):
    t = Tracker(str(tmp_path / "t.sqlite"))
    http = FakeHTTP({"https://acme.io/careers": Resp(text="careers@acme.io")})
    j = job(url="https://acme.io/x")
    first = contacts.find_contacts(j, "", cfg=CFG, tracker=t, http=http, env={})
    n = len(http.calls)
    assert contacts.find_contacts(j, "", cfg=CFG, tracker=t, http=http, env={}) == first and len(http.calls) == n
    hit = json.loads(t.meta_get("contacts:acme"))
    hit["fetched"] = (datetime.now(timezone.utc) - timedelta(days=31)).isoformat()
    t.meta_set("contacts:acme", json.dumps(hit))
    contacts.find_contacts(j, "", cfg=CFG, tracker=t, http=http, env={})
    assert len(http.calls) > n  # expired: looked up again


# ---------------------------------------------------------------- nightly rules
def _applied(t, company, n=1, desc="Email careers@{d} with questions.", cv_url="https://x/cv.pdf"):
    jobs = []
    for i in range(n):
        dom = company.lower().replace(" ", "") + ".io"
        j = Job(
            company=company, title=f"AI Engineer {i}", url=f"https://{dom}/jobs/{i}", description=desc.format(d=dom)
        )
        t.upsert(j, "queued")
        t.set_status(j.id, "applied")
        t.set_cv_url(j.id, cv_url)
        jobs.append(j)
    return jobs


def test_caps_one_per_company_and_no_email_companies(tmp_path):
    t = Tracker(str(tmp_path / "t.sqlite"))
    _applied(t, "Acme", 3)
    _applied(t, "Celonis", 1)
    for c in ["B1", "B2", "B3", "B4", "B5", "B6"]:
        _applied(t, c, 1)
    notes = []
    items = outreach.plan(
        t, BANK, {**CFG, "outreach": {**CFG["outreach"], "per_night_max": 8}}, http=FakeHTTP(), env={}, notes=notes
    )
    cos = [i["company"] for i in items]
    assert len(items) == 5  # hard cap 5 even when config asks for 8
    assert len(set(cos)) == len(cos) and "Celonis" not in cos


def test_same_company_never_twice_within_30_days(tmp_path):
    t = Tracker(str(tmp_path / "t.sqlite"))
    _applied(t, "Acme", 1)
    assert len(outreach.plan(t, BANK, CFG, http=FakeHTTP(), env={})) == 1
    _applied(t, "Acme", 2)
    assert outreach.plan(t, BANK, CFG, http=FakeHTTP(), env={}) == []


def test_posting_that_says_do_not_email_is_skipped(tmp_path):
    t = Tracker(str(tmp_path / "t.sqlite"))
    _applied(t, "Acme", 1, desc="Apply only through our careers portal. Please do not email careers@{d}.")
    assert outreach.plan(t, BANK, CFG, http=FakeHTTP(), env={}) == []


def test_outreach_json_fields_and_ready_email(tmp_path):
    t = Tracker(str(tmp_path / "t.sqlite"))
    (j,) = _applied(t, "Acme", 1)
    items = outreach.plan(t, BANK, CFG, http=FakeHTTP(), env={})
    path = outreach.write(items, tmp_path)
    (item,) = json.loads(path.read_text())
    assert set(item) >= {
        "job_id",
        "company",
        "title",
        "job_url",
        "to",
        "to_source",
        "confidence",
        "subject",
        "body",
        "cv_asset_name",
        "cv_url",
        "ready",
        "blockers",
        "needs_human",
    }
    assert item["to"] == "careers@acme.io" and item["to_source"] == "job_posting"
    assert item["cv_asset_name"].endswith(".pdf") and item["cv_url"]
    assert item["ready"] is True and item["blockers"] == [] and item["needs_human"] is False, item["blockers"]
    body = item["body"]
    assert len(body.split()) < 120 and "I applied" in body and body.strip().endswith(BANK["contact"]["linkedin"])
    assert "agent pipeline in Python" in body  # most relevant bank bullet, as written


# ---------------------------------------------------------------- quality gate
def _item(body, **kw):
    base = {
        "company": "Acme",
        "title": "AI Engineer",
        "to": "careers@acme.io",
        "to_source": "job_posting",
        "confidence": 0.95,
        "subject": "AI Engineer at Acme",
        "cv_url": "https://x/cv.pdf",
        "cv_asset_name": "CV_Acme_AI_Engineer_1.pdf",
        "body": body,
    }
    return {**base, **kw}


def _good_body(
    claims="I'm a Software Engineer 2 at Payco. There, I built an agent pipeline in Python that triages merchant alerts.",
):
    return (
        f"Hello Acme team,\n\nI applied for the AI Engineer role at Acme (https://acme.io/jobs/1) and wanted to "
        f"introduce myself.\n\n{claims}\n\nMy CV is attached.\n\nThanks,\nTest Person\n"
        f"https://www.linkedin.com/in/test-person/"
    )


def test_gate_passes_a_true_short_email():
    it = outreach_check.check(_item(_good_body()), BANK)
    assert it["ready"] and not it["needs_human"], it["blockers"]


@pytest.mark.parametrize(
    "phrase",
    [
        "I hope this email finds you well",
        "I'm EXCITED",
        "passionate",
        "leverage",
        "As an AI",
        "unique opportunity",
        "esteemed",
        "robust solutions",
        "dynamic",
    ],
)
def test_gate_rejects_stock_phrases(phrase):
    body = _good_body().replace("wanted to introduce myself", f"wanted to say {phrase}")
    it = outreach_check.check(_item(body), BANK)
    assert not it["ready"] and any("stock phrase" in b for b in it["blockers"])


def test_gate_rejects_em_dash_chain():
    body = _good_body().replace("wanted to introduce myself", "wanted to \u2014 briefly \u2014 introduce myself")
    assert "em-dash chain" in " ".join(outreach_check.check(_item(body), BANK)["blockers"])


def test_gate_rejects_invented_claims_and_numbers():
    fake = "I'm a Software Engineer 2 at Payco. There, I built an agent pipeline that cut costs by 40%."
    it = outreach_check.check(_item(_good_body(fake)), BANK)
    assert not it["ready"] and any("not in CV bank" in b for b in it["blockers"])


def test_gate_structure_cv_and_confidence():
    long_body = _good_body().replace("My CV is attached.", "word " * 120)
    blockers = outreach_check.check(_item(long_body), BANK)["blockers"]
    assert any("words" in b for b in blockers)
    assert (
        "body does not name the job title"
        in outreach_check.check(_item(_good_body(), title="ML Lead"), BANK)["blockers"]
    )
    no_sig = _good_body().rsplit("\n", 1)[0]
    assert "body must end with your name and LinkedIn" in outreach_check.check(_item(no_sig), BANK)["blockers"]
    it = outreach_check.check(_item(_good_body(), cv_url="", cv_asset_name="cv.html"), BANK)
    assert not it["ready"] and len([b for b in it["blockers"] if "CV" in b]) == 2
    hunter = outreach_check.check(_item(_good_body(), to_source="hunter", confidence=0.74), BANK)
    assert hunter["ready"] and hunter["needs_human"]


def test_nightly_writes_outreach_json_without_network(sandbox, monkeypatch):
    from jobpilot import config as config_mod
    from jobpilot import pipeline
    from jobpilot.report import RunReport

    monkeypatch.delenv("HUNTER_API_KEY", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    from jobpilot import discovery

    monkeypatch.setattr(contacts, "from_website", lambda *a, **k: [])  # no network in tests
    monkeypatch.setattr(discovery, "github_org_email", lambda *a, **k: [])
    monkeypatch.setattr(discovery, "has_mx", lambda *a, **k: True)
    cfg = config_mod.load_config(sandbox)
    ctx = pipeline.Ctx(
        cfg=cfg, profile=config_mod.load_profile(sandbox), tracker=Tracker(cfg["paths"]["db"]), report=RunReport("test")
    )
    _applied(ctx.tracker, "Acme", 1, cv_url="")
    pipeline.nightly(ctx, with_outreach=True)
    (item,) = json.loads((sandbox / "out" / "outreach.json").read_text())
    assert item["to"] == "careers@acme.io" and item["ready"] is False and item["needs_human"] is True
    assert "no CV link (tailored CV not uploaded)" in item["blockers"]


# ---------------------------------------------------------------- supervisor review fixes
def test_job_board_host_is_never_treated_as_the_company_site():
    from jobpilot.contacts import company_domain
    from jobpilot.models import Job

    assert company_domain(Job(company="Acme", title="T", url="https://remoteok.com/jobs/1")) == ""
    assert company_domain(Job(company="Acme Labs", title="T", url="https://careers.acmelabs.io/j/1")) == "acmelabs.io"


def test_unreachable_or_5xx_robots_disallows_crawling():
    from jobpilot.contacts import _robots

    class R:
        def __init__(self, code):
            self.status_code, self.text = code, ""

    class Http5:
        def get(self, *a, **k):
            return R(503)

    rp = _robots("acme.com", Http5())
    assert rp is not None and not rp.can_fetch("jobpilot", "https://acme.com/careers")


def test_security_code_masked_after_words():
    from jobpilot import trace

    assert "AB12CD34" not in trace.mask("your security code is AB12CD34", set())


def test_put_file_replaces_existing_asset(monkeypatch):
    from jobpilot import cvlinks

    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setenv("GITHUB_TOKEN", "t")  # pragma: allowlist secret
    calls = []

    class Resp:
        status_code = 200

        def __init__(self, d):
            self._d = d

        def json(self):
            return self._d

        def raise_for_status(self):
            pass

    class Http:
        def get(self, url, **k):
            return Resp({"id": 1, "assets": [{"id": 9, "name": "outreach-latest.json"}]})

        def delete(self, url, **k):
            calls.append(("DELETE", url))

        def post(self, url, **k):
            calls.append(("POST", k["params"]["name"]))
            return Resp({"browser_download_url": "https://dl/x"})

    assert cvlinks.put_file("outreach-latest.json", b"[]", http=Http()) == "https://dl/x"
    assert calls[0] == ("DELETE", "https://api.github.com/repos/o/r/releases/assets/9")
    assert calls[1] == ("POST", "outreach-latest.json")
