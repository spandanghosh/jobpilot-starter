"""Domain discovery, JSON-LD and GitHub org contacts, and the MX gate. All HTTP is faked; no network."""

import json
from datetime import datetime, timedelta, timezone

from jobpilot import contacts, discovery
from jobpilot.models import Job
from jobpilot.tracker import Tracker

WD = "https://www.wikidata.org/w/api.php?"
WD_SEARCH = WD + "action=wbsearchentities&search={q}&language=en&type=item&limit=10&format=json"
WD_ENTITY = WD + "action=wbgetentities&ids={qid}&props=claims&format=json"
GOOGLE = "https://dns.google/resolve?name={d}&type=MX"
CLOUDFLARE = "https://cloudflare-dns.com/dns-query?name={d}&type=MX"
MX_OK = {"Status": 0, "Answer": [{"type": 15, "data": "10 mx1.mailhost.net."}]}


class Resp:
    def __init__(self, status=200, text="", url="", data=None):
        self.status_code, self.text, self.url, self._data = status, text, url, data

    def json(self):
        if self._data is None:
            raise ValueError("not json")
        return self._data


class FakeHTTP:
    """Maps URL -> Resp (or an exception to raise); records URLs and headers. Unknown URL: 404."""

    def __init__(self, pages=None, mx_default=True):
        self.pages, self.calls, self.headers, self.mx_default = pages or {}, [], [], mx_default

    def get(self, url, headers=None, timeout=None, **kw):
        assert timeout is not None and timeout <= 30, "every request needs a timeout"
        self.calls.append(url)
        self.headers.append(headers or {})
        r = self.pages.get(url)
        if isinstance(r, Exception):
            raise r
        if r is None and self.mx_default and url.startswith("https://dns.google/resolve?"):
            return Resp(data=MX_OK)
        if r is None:
            return Resp(404, "", url)
        r.url = r.url or url
        return r


def job(company="Acme", url="https://boards.greenhouse.io/acme/jobs/1", desc=""):
    return Job(company=company, title="AI Engineer", url=url, description=desc)


def home(title="", site_name=""):
    meta = f'<meta property="og:site_name" content="{site_name}">' if site_name else ""
    return Resp(text=f"<html><head><title>{title}</title>{meta}</head><body>hi</body></html>")


def wd_search(*hits):
    return Resp(data={"search": [{"id": i, "label": label, "description": d} for i, label, d in hits]})


def wd_entity(qid, *urls, rank="normal"):
    claims = {"P856": [{"rank": rank, "mainsnak": {"datavalue": {"value": u}}} for u in urls]}
    return Resp(data={"entities": {qid: {"claims": claims}}})


# ---------------------------------------------------------------- 1. candidates
def test_posting_host_used_only_when_not_an_ats():
    http = FakeHTTP()
    got = discovery.company_domain_candidates(job(url="https://careers.acme.co.in/j/1"), "", http)
    assert got[0] == ("acme.co.in", "posting_url", 0.9)
    got = discovery.company_domain_candidates(job(url="https://jobs.lever.co/acme/1"), "", http)
    assert all(d not in ("lever.co", "acme.com") for d, _, _ in got) and got == []


def test_description_links_need_two_links_or_company_named_in_link_text():
    desc = (
        '<p>See <a href="https://www.acmeco.io/about">our story</a> and <a href="https://acmeco.io/team">team</a>.</p>'
        '<p><a href="https://partner.dev/x">a partner</a> <a href="https://jobs.lever.co/acme">apply</a>'
        '<a href="https://twitter.com/acme">x</a> <a href="https://twitter.com/acme2">y</a>'
        '<a href="https://acme-ai.net/">Acme website</a></p>'
    )
    got = discovery.company_domain_candidates(job(), desc, FakeHTTP())
    assert [(d, s) for d, s, _ in got] == [("acmeco.io", "description_link"), ("acme-ai.net", "description_link")]


def test_wikidata_exact_company_match_reads_p856():
    http = FakeHTTP(
        {
            WD_SEARCH.format(q="Acme"): wd_search(
                ("Q1", "Acme", "American technology company"), ("Q2", "Acme Records", "record label")
            ),
            WD_ENTITY.format(qid="Q1"): wd_entity("Q1", "https://www.acme-corp.example/"),
        }
    )
    got = discovery.company_domain_candidates(job(), "", http)
    assert got == [("acme-corp.example", "wikidata", 0.8)]
    assert all("jobpilot" in h["User-Agent"] for h in http.headers)


def test_wikidata_ambiguous_or_non_company_matches_are_rejected():
    ambiguous = FakeHTTP(
        {
            WD_SEARCH.format(q="Acme"): wd_search(
                ("Q1", "Acme", "software company"), ("Q2", "ACME", "business in Ohio")
            ),
            WD_ENTITY.format(qid="Q1"): wd_entity("Q1", "https://acme1.example/"),
        }
    )
    assert discovery.wikidata_domains("Acme", ambiguous) == []
    assert not any("wbgetentities" in u for u in ambiguous.calls)
    not_company = FakeHTTP({WD_SEARCH.format(q="Acme"): wd_search(("Q3", "Acme", "village in Poland"))})
    assert discovery.wikidata_domains("Acme", not_company) == []
    partial = FakeHTTP({WD_SEARCH.format(q="Acme"): wd_search(("Q4", "Acme Labs", "software company"))})
    assert discovery.wikidata_domains("Acme", partial) == []


def test_wikidata_preferred_rank_and_errors_are_safe():
    import requests

    http = FakeHTTP(
        {
            WD_SEARCH.format(q="Acme"): wd_search(("Q1", "Acme", "company")),
            WD_ENTITY.format(qid="Q1"): wd_entity("Q1", "https://acme-new.example", rank="preferred"),
        }
    )
    assert discovery.wikidata_domains("Acme", http) == ["acme-new.example"]
    down = FakeHTTP({WD_SEARCH.format(q="Acme"): requests.ConnectionError("x")})
    assert discovery.company_domain_candidates(job(), "", down) == []


# ---------------------------------------------------------------- 2. confirm
def test_confirm_domain_by_title_or_site_name():
    assert discovery.confirm_domain("acme.io", "Acme Inc.", FakeHTTP({"https://acme.io/": home("Acme | Home")}))
    assert discovery.confirm_domain("acme.io", "Acme", FakeHTTP({"https://acme.io/": home("Welcome", "ACME")}))
    assert not discovery.confirm_domain("acme.io", "Acme", FakeHTTP({"https://acme.io/": home("Parked domain")}))
    assert not discovery.confirm_domain("acme.io", "Acme", FakeHTTP())  # 404


def test_confirm_domain_respects_robots_and_redirects():
    blocked = FakeHTTP(
        {
            "https://acme.io/robots.txt": Resp(text="User-agent: *\nDisallow: /\n"),
            "https://acme.io/": home("Acme"),
        }
    )
    assert not discovery.confirm_domain("acme.io", "Acme", blocked) and "https://acme.io/" not in blocked.calls
    moved = FakeHTTP({"https://acme.io/": Resp(text="<title>Acme</title>", url="https://forsale.example/")})
    assert not discovery.confirm_domain("acme.io", "Acme", moved)


def test_discover_domain_confirms_and_caches_for_90_days(tmp_path):
    t = Tracker(str(tmp_path / "t.sqlite"))
    desc = '<a href="https://notacme.io/">Acme blog</a> <a href="https://acme.dev/">Acme site</a>'
    http = FakeHTTP({"https://acme.dev/": home("Acme - build things")})
    assert discovery.discover_domain(job(), desc, http=http, tracker=t) == ("acme.dev", "description_link")
    n = len(http.calls)
    assert discovery.discover_domain(job(), desc, http=http, tracker=t) == ("acme.dev", "description_link")
    assert len(http.calls) == n  # cached
    hit = json.loads(t.meta_get("discovery:acme"))
    hit["fetched"] = (datetime.now(timezone.utc) - timedelta(days=89)).isoformat()
    t.meta_set("discovery:acme", json.dumps(hit))
    discovery.discover_domain(job(), desc, http=http, tracker=t)
    assert len(http.calls) == n
    hit["fetched"] = (datetime.now(timezone.utc) - timedelta(days=91)).isoformat()
    t.meta_set("discovery:acme", json.dumps(hit))
    discovery.discover_domain(job(), desc, http=http, tracker=t)
    assert len(http.calls) > n


# ---------------------------------------------------------------- 3. JSON-LD
def test_jsonld_contacts_handles_graph_lists_and_contactpoints():
    page = (
        '<script type="application/ld+json">{"@context":"https://schema.org","@graph":['
        '{"@type":"JobPosting","title":"x","applicationContact":[{"@type":"ContactPoint","email":"mailto:Jobs@Acme.io"},'
        '"talent@acme.io"]},{"@type":"Organization","contactPoint":{"@type":"ContactPoint","email":"hr@acme.io"}}]}'
        "</script>"
        '<script type="application/ld+json">[{"@type":["ContactPoint"],"email":["people@acme.io","noreply@acme.io"]}]'
        "</script>"
        '<script type="application/ld+json">{broken json</script>'
        '<script type="application/ld+json">{"@type":"Organization","email":"sales@acme.io"}</script>'
    )
    assert discovery.jsonld_contacts(page) == ["jobs@acme.io", "talent@acme.io", "hr@acme.io", "people@acme.io"]
    assert discovery.jsonld_contacts("") == [] and discovery.jsonld_contacts("<p>no scripts</p>") == []


# ---------------------------------------------------------------- 4. GitHub org
def test_github_org_email_only_when_blog_matches_confirmed_domain():
    right = FakeHTTP(
        {"https://api.github.com/orgs/acme": Resp(data={"blog": "https://www.acme.io", "email": "jobs@acme.io"})}
    )
    got = discovery.github_org_email("Acme", right, "acme.io", env={"GITHUB_TOKEN": "t"})
    assert [(c["email"], c["source"], c["confidence"]) for c in got] == [("jobs@acme.io", "github_org", 0.5)]
    assert right.headers[0]["Authorization"] == "Bearer t"
    wrong = FakeHTTP(
        {"https://api.github.com/orgs/acme": Resp(data={"blog": "acme-games.example", "email": "a@acme-games.example"})}
    )
    assert discovery.github_org_email("Acme", wrong, "acme.io", env={}) == []
    assert "Authorization" not in wrong.headers[0]
    off_domain = FakeHTTP(
        {"https://api.github.com/orgs/acme": Resp(data={"blog": "acme.io", "email": "someone@gmail.com"})}
    )
    assert discovery.github_org_email("Acme", off_domain, "acme.io", env={}) == []
    assert discovery.github_org_email("Acme", right, "", env={}) == []  # no confirmed domain: not even asked


# ---------------------------------------------------------------- 5. MX
def test_has_mx_google_then_cloudflare_and_null_mx():
    ok = FakeHTTP({GOOGLE.format(d="acme.io"): Resp(data=MX_OK)})
    assert discovery.has_mx("acme.io", ok) and ok.calls == [GOOGLE.format(d="acme.io")]
    fallback = FakeHTTP({GOOGLE.format(d="acme.io"): Resp(503), CLOUDFLARE.format(d="acme.io"): Resp(data=MX_OK)})
    assert discovery.has_mx("acme.io", fallback)
    assert fallback.headers[-1]["accept"] == "application/dns-json"
    nx = FakeHTTP({GOOGLE.format(d="gone.io"): Resp(data={"Status": 3})})
    assert not discovery.has_mx("gone.io", nx) and len(nx.calls) == 1
    null_mx = FakeHTTP(
        {GOOGLE.format(d="nomail.io"): Resp(data={"Status": 0, "Answer": [{"type": 15, "data": "0 ."}]})}
    )
    assert not discovery.has_mx("nomail.io", null_mx)
    down = FakeHTTP(mx_default=False)
    assert not discovery.has_mx("acme.io", down) and len(down.calls) == 2


def test_has_mx_caches_definitive_answers_only(tmp_path):
    t = Tracker(str(tmp_path / "t.sqlite"))
    down = FakeHTTP(mx_default=False)
    assert not discovery.has_mx("acme.io", down, t) and t.meta_get("mx:acme.io") is None
    ok = FakeHTTP({GOOGLE.format(d="acme.io"): Resp(data=MX_OK)})
    assert discovery.has_mx("acme.io", ok, t)
    assert discovery.has_mx("acme.io", FakeHTTP(mx_default=False), t)  # from cache


# ---------------------------------------------------------------- 6. find_contacts hooks
def test_find_contacts_drops_addresses_without_mx():
    desc = "Write to careers@acme.io or to talent@deadmail.io."
    http = FakeHTTP({GOOGLE.format(d="deadmail.io"): Resp(data={"Status": 0, "Answer": []})})
    got = contacts.find_contacts(job(url="https://acme.io/jobs/1"), desc, http=http, env={})
    assert [c["email"] for c in got] == ["careers@acme.io"]


def test_find_contacts_uses_discovered_domain_jsonld_and_github(tmp_path):
    t = Tracker(str(tmp_path / "t.sqlite"))
    desc = (
        '<p>Learn more at <a href="https://acme.dev/">Acme</a>.</p>'
        '<script type="application/ld+json">{"@type":"JobPosting","applicationContact":'
        '{"@type":"ContactPoint","email":"hiring@acme.dev"}}</script>'
    )
    http = FakeHTTP(
        {
            "https://acme.dev/": home("Acme"),
            "https://api.github.com/orgs/acme": Resp(data={"blog": "https://acme.dev", "email": "hello@acme.dev"}),
        }
    )
    got = contacts.find_contacts(job(), desc, tracker=t, http=http, env={})
    assert [(c["email"], c["source"]) for c in got] == [("hiring@acme.dev", "jsonld"), ("hello@acme.dev", "github_org")]
    assert "https://acme.dev/careers" in http.calls  # the confirmed domain's own site was read
    assert json.loads(t.meta_get("contacts:acme"))["domain"] == "acme.dev"


def test_find_contacts_config_domain_skips_discovery_and_nothing_is_constructed():
    http = FakeHTTP()
    cfg = {"outreach": {"company_domains": {"Acme": "acme.io"}}}
    assert contacts.find_contacts(job(), "No addresses.", cfg=cfg, http=http, env={}) == []
    assert not any("wikidata" in u or u == "https://acme.io/" for u in http.calls)
    assert not any("dns.google" in u for u in http.calls)  # no candidates, so nothing to check or invent


# ---------------------------------------------------------------- supervisor review regressions
def test_offline_run_caches_nothing(monkeypatch):
    import requests

    from jobpilot import contacts, discovery
    from jobpilot.models import Job

    class Down:
        def get(self, *a, **k):
            raise requests.ConnectionError("offline")

    class T:
        def __init__(self):
            self.meta = {}

        def meta_get(self, k):
            return self.meta.get(k)

        def meta_set(self, k, v):
            self.meta[k] = v

    tr = T()
    j = Job(company="Acmecorp", title="AI Engineer", url="https://acmecorp.io/jobs/1", description="")
    monkeypatch.setattr(discovery, "has_mx", lambda *a, **k: False)
    assert contacts.find_contacts(j, "", tracker=tr, http=Down(), env={}) == []
    assert not any(k.startswith(("discovery:", "contacts:")) for k in tr.meta)


def test_short_name_needs_a_whole_word_in_the_title():
    from jobpilot.discovery import _name_in_title, normalise

    assert not _name_in_title(normalise("Box"), "Dropbox | Keep life organized")
    assert _name_in_title(normalise("Box"), "Box | Content Cloud")
    assert _name_in_title(normalise("Acme Labs"), "Acme Labs - Careers")


def _meta_tracker():
    class T:
        def __init__(self):
            self.meta = {}

        def meta_get(self, k):
            return self.meta.get(k)

        def meta_set(self, k, v):
            self.meta[k] = v

    return T()


class _Resp:
    def __init__(self, code, text="", data=None, url=""):
        self.status_code, self.text, self._d, self.url = code, text, data or {}, url

    def json(self):
        return self._d


def test_503_everywhere_caches_nothing(monkeypatch):
    from jobpilot import contacts, discovery
    from jobpilot.models import Job

    class Http503:
        def get(self, url, **k):
            return _Resp(503, url=url)

    tr = _meta_tracker()
    monkeypatch.setattr(discovery, "has_mx", lambda *a, **k: False)
    for url in ("https://boards.greenhouse.io/acmecorp/jobs/1", "https://acmecorp.io/jobs/1"):
        j = Job(company="Acmecorp", title="AI Engineer", url=url, description="")
        assert contacts.find_contacts(j, "", tracker=tr, http=Http503(), env={}) == []
    assert not any(k.startswith(("discovery:", "contacts:")) for k in tr.meta)


def test_github_outage_marks_lookup_incomplete(monkeypatch):
    import requests

    from jobpilot import contacts, discovery
    from jobpilot.models import Job

    class Http:
        def get(self, url, **k):
            if "api.github.com" in url:
                raise requests.ConnectionError("down")
            if url.endswith("/robots.txt"):
                return _Resp(404, url=url)
            return _Resp(200, "<html>nothing here</html>", url=url)

    tr = _meta_tracker()
    monkeypatch.setattr(discovery, "has_mx", lambda *a, **k: True)
    j = Job(company="Acmecorp", title="AI Engineer", url="https://acmecorp.io/jobs/1", description="")
    assert contacts.find_contacts(j, "", tracker=tr, http=Http(), env={}) == []
    assert not any(k.startswith("contacts:") for k in tr.meta)
