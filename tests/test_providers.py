"""Email finder / verifier chain (providers.py). All HTTP is faked; no network, no real keys."""

import json
import logging
from datetime import datetime, timezone

import pytest
import requests

from jobpilot import contacts, outreach_check, providers, weekly
from jobpilot.models import Job
from jobpilot.tracker import Tracker

NOW = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
HUNTER_K = "hunter-test-key-123"  # pragma: allowlist secret
MBV_K = "mbv-test-key-456"  # pragma: allowlist secret
QEV_K = "qev-test-key-789"  # pragma: allowlist secret
ALL_KEYS = {
    "HUNTER_API_KEY": HUNTER_K,
    "SNOV_CLIENT_ID": "snov-id",
    "SNOV_CLIENT_SECRET": "snov-secret-000",  # pragma: allowlist secret
    "TOMBA_KEY": "tomba-key-111",  # pragma: allowlist secret
    "TOMBA_SECRET": "tomba-secret-222",  # pragma: allowlist secret
}


class Resp:
    def __init__(self, status=200, data=None):
        self.status_code, self._data, self.headers, self.text = status, data, {}, json.dumps(data)

    def json(self):
        if self._data is None:
            raise ValueError("no json")
        return self._data


class FakeHTTP:
    """Routes by URL prefix to a list of responses (popped in order; the last one repeats),
    a Resp, or an exception to raise. Records every call."""

    def __init__(self, routes=None):
        self.routes, self.calls = routes or {}, []

    def _go(self, method, url, kw):
        self.calls.append({"method": method, "url": url, **kw})
        assert "timeout" in kw and kw["timeout"], "every provider call needs a timeout"
        for prefix, r in self.routes.items():
            if url.startswith(prefix):
                if isinstance(r, list):
                    r = r.pop(0) if len(r) > 1 else r[0]
                if isinstance(r, Exception):
                    raise r
                return r
        return Resp(404, {"error": "not found"})

    def get(self, url, **kw):
        return self._go("GET", url, kw)

    def post(self, url, **kw):
        return self._go("POST", url, kw)

    def urls(self, prefix):
        return [c for c in self.calls if c["url"].startswith(prefix)]


def hunter_ok(*emails):
    return Resp(data={"data": {"emails": list(emails)}})


R1 = {"value": "r@acme.io", "position": "Technical Recruiter", "verification": {"status": "valid"}, "confidence": 90}
TOMBA_HIT = Resp(
    data={
        "data": {
            "emails": [
                {"email": "t@acme.io", "position": "Talent Partner", "score": 80, "verification": {"status": "valid"}}
            ]
        }
    }
)


@pytest.fixture
def tr(tmp_path):
    return Tracker(str(tmp_path / "t.sqlite"))


def chain(http, tr, env, now=NOW):
    return providers.find_chain("acme.io", "Acme", tr, env=env, http=http, now=now, sleep=lambda s: None)


# ---------------------------------------------------------------- order and keys
def test_missing_keys_skip_providers_and_no_calls(tr):
    http = FakeHTTP()
    got = chain(http, tr, {})
    assert got == [] and got.complete and http.calls == []


def test_chain_order_falls_through_to_next_finder(tr):
    http = FakeHTTP(
        {
            providers.HUNTER_URL: hunter_ok(),  # Hunter answers, but nobody useful
            providers.SNOV_AUTH_URL: Resp(500),  # Snov down: skip this time
            providers.TOMBA_URL: TOMBA_HIT,
        }
    )
    got = chain(http, tr, ALL_KEYS)
    assert [c["email"] for c in got] == ["t@acme.io"] and got[0]["source"] == "tomba"
    order = [c["url"] for c in http.calls]
    assert order.index(providers.HUNTER_URL) < order.index(providers.SNOV_AUTH_URL) < order.index(providers.TOMBA_URL)
    assert providers.load(tr, "snov").get("state") == "ok"  # 5xx: skipped, not disabled


def test_first_finder_with_results_stops_the_chain(tr):
    http = FakeHTTP({providers.HUNTER_URL: hunter_ok(R1), providers.TOMBA_URL: TOMBA_HIT})
    got = chain(http, tr, ALL_KEYS)
    assert [c["email"] for c in got] == ["r@acme.io"] and got[0]["source"] == "hunter"
    assert not http.urls("https://api.snov.io") and not http.urls(providers.TOMBA_URL)
    call = http.urls(providers.HUNTER_URL)[0]
    assert call["params"]["limit"] + call["params"].get("offset", 0) <= 10 and call["params"]["department"] == "hr"
    assert call["headers"]["X-API-KEY"] == HUNTER_K and HUNTER_K not in call["url"]


def test_hunter_keeps_only_valid_recruiting_addresses(tr):
    emails = [
        R1,
        {"value": "g@acme.io", "position": "Talent Partner", "verification": {"status": "accept_all"}},
        {"value": "s@acme.io", "position": "Sales Lead", "verification": {"status": "valid"}},
        {"value": "x@other.io", "position": "Recruiter", "verification": {"status": "valid"}},
    ]
    got = chain(FakeHTTP({providers.HUNTER_URL: hunter_ok(*emails)}), tr, {"HUNTER_API_KEY": HUNTER_K})
    assert [c["email"] for c in got] == ["r@acme.io"]


def test_snov_oauth_async_flow():
    pros = "https://api.snov.io/v2/domain-search/prospects/result/abc"
    start_mail = "https://api.snov.io/v2/domain-search/prospects/search-emails/start/p1"
    mail_res = "https://api.snov.io/v2/domain-search/prospects/search-emails/result/m1"
    http = FakeHTTP(
        {
            providers.SNOV_AUTH_URL: Resp(data={"access_token": "tok", "expires_in": 3600}),
            providers.SNOV_PROSPECTS_START: Resp(data={"meta": {"task_hash": "abc"}, "links": {"result": pros}}),
            pros: [
                Resp(data={"status": "in_progress"}),
                Resp(
                    data={
                        "status": "completed",
                        "data": [
                            {
                                "first_name": "A",
                                "last_name": "B",
                                "position": "Recruiter",
                                "search_emails_start": start_mail,
                            },
                            {"first_name": "C", "position": "CFO", "search_emails_start": start_mail},
                        ],
                    }
                ),
            ],
            start_mail: Resp(data={"meta": {"task_hash": "m1"}, "links": {"result": mail_res}}),
            mail_res: Resp(
                data={"status": "completed", "data": {"emails": [{"email": "a@acme.io", "smtp_status": "valid"}]}}
            ),
        }
    )
    env = {k: v for k, v in ALL_KEYS.items() if k.startswith("SNOV")}
    tr = providers._MemoryMeta()
    got = chain(http, tr, env)
    assert [(c["email"], c["source"], c["verified"]) for c in got] == [("a@acme.io", "snov", True)]
    tok = http.urls(providers.SNOV_AUTH_URL)[0]
    assert tok["method"] == "POST" and tok["data"]["grant_type"] == "client_credentials"
    assert http.urls(providers.SNOV_PROSPECTS_START)[0]["headers"]["Authorization"] == "Bearer tok"
    assert len(http.urls(start_mail)) == 1  # the CFO is never searched (no credit spent)
    assert providers.load(tr, "snov")["usage"] == {"2026-12": 2}


# ---------------------------------------------------------------- health
def test_403_disables_until_manual_reset(tr):
    env = {"TOMBA_KEY": "tk", "TOMBA_SECRET": "ts"}  # pragma: allowlist secret
    http = FakeHTTP({providers.TOMBA_URL: Resp(403, {"message": "forbidden"})})
    assert chain(http, tr, env) == []
    rec = providers.load(tr, "tomba")
    assert rec["state"] == "disabled" and "403" in rec["reason"]
    n = len(http.calls)
    later = datetime(2027, 3, 1, tzinfo=timezone.utc)
    assert chain(http, tr, env, now=later) == [] and len(http.calls) == n  # still off next month
    lines = weekly.render_markdown(weekly.build(tr, NOW))[1]
    assert "**Providers:**" in lines and "tomba: disabled" in lines and "--reset tomba" in lines
    providers.reset(tr, "tomba")
    http.routes[providers.TOMBA_URL] = TOMBA_HIT
    assert [c["email"] for c in chain(http, tr, env)] == ["t@acme.io"]


def test_new_key_re_enables_a_disabled_provider(tr):
    http = FakeHTTP({providers.HUNTER_URL: Resp(401, {"errors": [{"id": "authentication_failed"}]})})
    chain(http, tr, {"HUNTER_API_KEY": "old-key-1"})  # pragma: allowlist secret
    assert providers.load(tr, "hunter")["state"] == "disabled"
    http.routes[providers.HUNTER_URL] = hunter_ok(R1)
    assert chain(http, tr, {"HUNTER_API_KEY": "old-key-1"}) == []  # pragma: allowlist secret
    assert len(chain(http, tr, {"HUNTER_API_KEY": "new-key-2"})) == 1  # pragma: allowlist secret


def test_plan_or_deprecated_error_disables(tr):
    http = FakeHTTP({providers.TOMBA_URL: Resp(400, {"message": "This endpoint is deprecated"})})
    chain(http, tr, {"TOMBA_KEY": "a", "TOMBA_SECRET": "b"})  # pragma: allowlist secret
    assert providers.load(tr, "tomba")["state"] == "disabled"
    snov = FakeHTTP({providers.SNOV_AUTH_URL: Resp(410, {"message": "gone"})})
    chain(snov, tr, {"SNOV_CLIENT_ID": "a", "SNOV_CLIENT_SECRET": "b"})  # pragma: allowlist secret
    assert providers.load(tr, "snov")["state"] == "disabled"


def test_429_exhausts_until_first_of_next_month(tr):
    env = {"HUNTER_API_KEY": HUNTER_K}
    http = FakeHTTP({providers.HUNTER_URL: Resp(429, {"errors": [{"details": "usage limit"}]})})
    got = chain(http, tr, env)
    assert got == [] and not got.complete  # don't cache an empty answer for 30 days
    rec = providers.load(tr, "hunter")
    assert rec["state"] == "exhausted" and rec["until"] == "2027-01-01"
    n = len(http.calls)
    chain(http, tr, env, now=datetime(2026, 12, 31, 23, 0, tzinfo=timezone.utc))
    assert len(http.calls) == n  # resting
    http.routes[providers.HUNTER_URL] = hunter_ok(R1)
    assert len(chain(http, tr, env, now=datetime(2027, 1, 1, 1, 0, tzinfo=timezone.utc))) == 1


def test_hunter_403_is_rate_limit_skip_not_disable(tr):
    chain(FakeHTTP({providers.HUNTER_URL: Resp(403, {})}), tr, {"HUNTER_API_KEY": HUNTER_K})
    assert providers.load(tr, "hunter")["state"] == "ok"


def test_network_error_skips_this_time_only(tr):
    http = FakeHTTP({providers.HUNTER_URL: [requests.ConnectionError("boom"), hunter_ok(R1)]})
    got = chain(http, tr, {"HUNTER_API_KEY": HUNTER_K})
    assert got == [] and not got.complete and providers.load(tr, "hunter")["state"] == "ok"
    assert len(chain(http, tr, {"HUNTER_API_KEY": HUNTER_K})) == 1


def test_quota_stop_before_the_free_limit(tr):
    env = {"HUNTER_API_KEY": HUNTER_K}
    http = FakeHTTP({providers.HUNTER_URL: hunter_ok()})
    for _ in range(providers.Hunter.monthly_free_quota + 5):
        chain(http, tr, env)
    assert len(http.urls(providers.HUNTER_URL)) == providers.Hunter.monthly_free_quota
    rec = providers.load(tr, "hunter")
    assert rec["state"] == "exhausted" and rec["until"] == "2027-01-01" and rec["usage"]["2026-12"] == 50


def test_daily_verifier_quota_rests_until_tomorrow(tr):
    env = {"HUNTER_API_KEY": HUNTER_K, "QEV_KEY": QEV_K}
    http = FakeHTTP({providers.HUNTER_URL: hunter_ok(R1), providers.QEV_URL: Resp(402, {"success": False})})
    chain(http, tr, env)
    assert providers.load(tr, "qev")["until"] == "2026-12-31"


# ---------------------------------------------------------------- verifier gating
def test_no_verifier_key_marks_needs_human(tr):
    got = chain(FakeHTTP({providers.HUNTER_URL: hunter_ok(R1)}), tr, {"HUNTER_API_KEY": HUNTER_K})
    assert got[0]["needs_human"] and got[0]["verified_by"] == ""


def test_verifier_valid_clears_needs_human_and_invalid_drops(tr):
    r2 = {**R1, "value": "t@acme.io", "position": "Talent Lead"}
    env = {"HUNTER_API_KEY": HUNTER_K, "MAILBOXVALIDATOR_KEY": MBV_K}
    http = FakeHTTP(
        {
            providers.HUNTER_URL: hunter_ok(R1, r2),
            providers.MBV_URL: [Resp(data={"status": False}), Resp(data={"status": True, "is_disposable": False})],
        }
    )
    got = chain(http, tr, env)
    assert [(c["email"], c["verified_by"], c["needs_human"]) for c in got] == [("t@acme.io", "mailboxvalidator", False)]


def test_unknown_from_first_verifier_falls_to_second_then_needs_human(tr):
    env = {"HUNTER_API_KEY": HUNTER_K, "MAILBOXVALIDATOR_KEY": MBV_K, "QEV_KEY": QEV_K}
    http = FakeHTTP(
        {
            providers.HUNTER_URL: hunter_ok(R1),
            providers.MBV_URL: Resp(401, {"error": {"error_code": 10004, "error_message": "Insufficient credits."}}),
            providers.QEV_URL: Resp(data={"result": "unknown", "success": True}),
        }
    )
    got = chain(http, tr, env)
    assert got[0]["needs_human"] and http.urls(providers.QEV_URL)
    assert providers.load(tr, "mailboxvalidator")["state"] == "exhausted"  # 10004 = credits, not a dead key


def test_outreach_check_honours_needs_human():
    item = {"to_source": "snov", "confidence": 0.9}
    assert outreach_check.check(dict(item), {})["needs_human"]
    item = {"to_source": "company_site", "confidence": 0.9, "to_needs_human": True}
    assert outreach_check.check(dict(item), {})["needs_human"]


# ---------------------------------------------------------------- keys never leak
def test_keys_never_logged_or_stored(tr, caplog):
    caplog.set_level(logging.DEBUG)
    env = {"HUNTER_API_KEY": HUNTER_K, "MAILBOXVALIDATOR_KEY": MBV_K, "QEV_KEY": QEV_K}
    leak = f"bad request {providers.MBV_URL}?key={MBV_K}&email=x"
    http = FakeHTTP(
        {
            providers.HUNTER_URL: hunter_ok(R1),
            providers.MBV_URL: requests.ConnectionError(leak),
            providers.QEV_URL: Resp(401, {"success": False, "message": f"bad apikey {QEV_K}"}),
        }
    )
    chain(http, tr, env)
    stored = " ".join(tr.meta_get(f"provider:{p.name}") or "" for p in providers.ALL)
    for k in (HUNTER_K, MBV_K, QEV_K):
        assert k not in caplog.text and k not in stored
    for c in http.calls:  # query-key providers get the key as params, never baked into the URL string
        assert MBV_K not in c["url"] and QEV_K not in c["url"]
    assert providers.load(tr, "qev")["state"] == "disabled"


def test_mask():
    assert providers.mask(f"https://x/?apikey={QEV_K}&email=a", []) == "https://x/?apikey=***&email=a"
    assert "s3cr3tvalue" not in providers.mask("oops s3cr3tvalue here", ["s3cr3tvalue"])


# ---------------------------------------------------------------- hook in contacts
def test_contacts_uses_the_chain_and_does_not_cache_incomplete(tr, monkeypatch):
    from jobpilot import discovery

    monkeypatch.setattr(discovery, "has_mx", lambda *a, **k: True)  # no DNS in tests
    monkeypatch.setattr(discovery, "github_org_email", lambda *a, **k: [])
    j = Job(company="Acme", title="AI Engineer", url="https://acme.io/x", description="")
    http = FakeHTTP({providers.HUNTER_URL: [requests.Timeout("t"), hunter_ok(R1)]})
    env = {"HUNTER_API_KEY": HUNTER_K}
    assert contacts.find_contacts(j, "", tracker=tr, http=http, env=env) == []
    assert tr.meta_get("contacts:acme") is None  # network error: not cached
    got = contacts.find_contacts(j, "", tracker=tr, http=http, env=env)
    assert got[0]["email"] == "r@acme.io" and got[0]["source"] == "hunter" and got[0]["needs_human"]


def test_tomba_spacing_is_shared_between_companies():
    from jobpilot import providers

    providers._LAST_CALL.clear()
    waits, now = [], [100.0]
    a = providers.Tomba(env={"TOMBA_KEY": "k", "TOMBA_SECRET": "s"}, sleep=waits.append, clock=lambda: now[0])
    a._pace()
    b = providers.Tomba(env={"TOMBA_KEY": "k", "TOMBA_SECRET": "s"}, sleep=waits.append, clock=lambda: now[0])
    b._pace()
    assert waits and waits[0] >= 30
