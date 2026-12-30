"""Free, no-account discovery of a company's own domain and of recruiting addresses it publishes.

Domain candidates, in order of trust (each must then pass `confirm_domain`):
  1. the posting's own URL / apply URL, when its host is not an ATS or job board;
  2. links in the job description: a domain counts only if it is linked at least twice or the link
     text names the company;
  3. Wikidata "official website" (P856), only for a single exact-label match described as a
     company / organisation / business. Ambiguous names are rejected.
A domain is never derived from an ATS slug or by appending ".com" to the name.

Address sources added here: schema.org JSON-LD in the posting (JobPosting.applicationContact,
ContactPoint.email), and the public email of the company's GitHub organisation, only when that
org's `blog` points at the confirmed company domain. Every address must have an MX record
(checked over DNS-over-HTTPS). Nothing is guessed or constructed; there is no SMTP probing.

All HTTP goes through an injectable `http` object (requests-like `.get`) with timeouts.
Results are cached in the tracker's meta table for 90 days.
"""

from __future__ import annotations

import html as _html
import json
import logging
import os
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urlencode, urlparse

import requests

from .contacts import ATS_HOSTS, EMAIL_RE, _on_domain, _robots, registrable, usable
from .http import UA

log = logging.getLogger(__name__)

CACHE_DAYS = 90
TIMEOUT = 10
WIKIDATA_API = "https://www.wikidata.org/w/api.php"
GITHUB_API = "https://api.github.com/orgs/"
DOH_GOOGLE = "https://dns.google/resolve"
DOH_CLOUDFLARE = "https://cloudflare-dns.com/dns-query"
# Wikimedia asks automated clients to identify themselves; no personal contact details here.
DISCOVERY_UA = {"User-Agent": "jobpilot/0.2 (personal job-search tool; company domain lookup) python-requests"}

# Hosts that never identify the hiring company when linked from a description.
NOT_COMPANY_HOSTS = ATS_HOSTS + (
    "twitter.com",
    "x.com",
    "facebook.com",
    "instagram.com",
    "youtube.com",
    "youtu.be",
    "github.com",
    "medium.com",
    "t.co",
    "bit.ly",
    "wikipedia.org",
    "wikidata.org",
    "crunchbase.com",
    "eeoc.gov",
    "dol.gov",
    "w3.org",
    "schema.org",
    "apple.com",
    "microsoft.com",
    "forms.gle",
    "docs.google.com",
    "notion.site",
    "calendly.com",
)
_LEGAL_SUFFIX = re.compile(
    r"\b(inc|incorporated|llc|llp|ltd|limited|pvt|private|plc|gmbh|ag|sa|sas|bv|nv|corp|corporation|"
    r"co|company|pty|oy|ab|as|srl|spa|kk)\b\.?"
)
_ORG_WORDS = re.compile(r"(?i)\b(company|companies|organi[sz]ation|business|enterprise|corporation|firm|startup)\b")
_HREF_RE = re.compile(r"""(?is)<a\b[^>]*?href\s*=\s*["']([^"']+)["'][^>]*>(.*?)</a>""")
_BARE_URL_RE = re.compile(r"""(?i)\bhttps?://[^\s<>"')\]]+""")
_TITLE_RE = re.compile(r"(?is)<title[^>]*>(.*?)</title>")
_META_RE = re.compile(r"(?is)<meta\b[^>]*>")
_JSONLD_RE = re.compile(r"""(?is)<script\b[^>]*type\s*=\s*["']application/ld\+json["'][^>]*>(.*?)</script>""")


# ---------------------------------------------------------------- helpers
def normalise(name: str) -> str:
    """Lower-case, accents stripped, legal suffixes removed, only letters and digits kept."""
    s = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower()
    s = s.replace("&", " and ")
    s = _LEGAL_SUFFIX.sub(" ", s)
    return re.sub(r"[^a-z0-9]", "", s)


def _not_company_host(host: str) -> bool:
    return not host or bool(re.fullmatch(r"[\d.:]+", host)) or any(_on_domain(host, h) for h in NOT_COMPANY_HOSTS)


def _host(url: str) -> str:
    try:
        return (urlparse((url or "").strip()).hostname or "").lower()
    except ValueError:
        return ""


def _cache_get(tracker, key: str, days: int = CACHE_DAYS) -> dict | None:
    if tracker is None:
        return None
    raw = tracker.meta_get(key)
    if not raw:
        return None
    try:
        hit = json.loads(raw)
        when = datetime.fromisoformat(hit["fetched"])
    except (ValueError, KeyError, TypeError):
        return None
    if datetime.now(timezone.utc) - when > timedelta(days=days):
        return None
    return hit


def _cache_put(tracker, key: str, payload: dict) -> None:
    if tracker is not None:
        stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        tracker.meta_set(key, json.dumps({**payload, "fetched": stamp}))


# ---------------------------------------------------------------- 1. domain candidates
def _posting_urls(job) -> list[str]:
    urls = [getattr(job, "url", "") or ""]
    for attr in ("absolute_url", "apply_url"):
        v = getattr(job, attr, "") or ""
        if v and v not in urls:
            urls.append(v)
    return urls


def _description_links(description_html: str, company: str) -> list[str]:
    raw = _html.unescape(description_html or "")
    token = normalise(company)
    counts: dict[str, int] = {}
    named: set[str] = set()
    order: list[str] = []
    anchors = _HREF_RE.findall(raw)
    hrefs = {h for h, _ in anchors}
    links = list(anchors) + [(u, "") for u in _BARE_URL_RE.findall(re.sub(r"(?is)<[^>]+>", " ", raw)) if u not in hrefs]
    for href, text in links:
        host = _host(href)
        if not href.strip().lower().startswith(("http://", "https://")) or _not_company_host(host):
            continue
        dom = registrable(host)
        if dom not in counts:
            order.append(dom)
        counts[dom] = counts.get(dom, 0) + 1
        label = normalise(re.sub(r"(?is)<[^>]+>", " ", text))
        if len(token) >= 3 and token in label:
            named.add(dom)
    return [d for d in order if counts[d] >= 2 or d in named]


def wikidata_domains(company: str, http=requests) -> list[str]:
    """Official website(s) from Wikidata, only for one unambiguous company-like exact match."""
    want = normalise(company)
    if len(want) < 2:
        return []
    q = urlencode(
        {
            "action": "wbsearchentities",
            "search": company.strip(),
            "language": "en",
            "type": "item",
            "limit": 10,
            "format": "json",
        }
    )
    r = http.get(f"{WIKIDATA_API}?{q}", headers=DISCOVERY_UA, timeout=TIMEOUT)
    if r.status_code >= 500 or r.status_code == 429:
        raise requests.ConnectionError(f"wikidata unavailable ({r.status_code})")
    if r.status_code >= 400:
        return []
    hits = [
        h
        for h in (r.json() or {}).get("search") or []
        if normalise(h.get("label") or "") == want and _ORG_WORDS.search(h.get("description") or "")
    ]
    if len(hits) != 1:
        if len(hits) > 1:
            log.info("wikidata: %d company-like matches, ambiguous, skipped", len(hits))
        return []
    qid = hits[0].get("id") or ""
    if not re.fullmatch(r"Q\d+", qid):
        return []
    q = urlencode({"action": "wbgetentities", "ids": qid, "props": "claims", "format": "json"})
    r = http.get(f"{WIKIDATA_API}?{q}", headers=DISCOVERY_UA, timeout=TIMEOUT)
    if r.status_code >= 500 or r.status_code == 429:
        raise requests.ConnectionError(f"wikidata unavailable ({r.status_code})")
    if r.status_code >= 400:
        return []
    claims = (((r.json() or {}).get("entities") or {}).get(qid) or {}).get("claims") or {}
    stmts = [s for s in claims.get("P856") or [] if s.get("rank") != "deprecated"]
    preferred = [s for s in stmts if s.get("rank") == "preferred"]
    out: list[str] = []
    for s in preferred or stmts:
        url = ((s.get("mainsnak") or {}).get("datavalue") or {}).get("value")
        host = _host(url if isinstance(url, str) else "")
        if host and not _not_company_host(host) and registrable(host) not in out:
            out.append(registrable(host))
    return out


def company_domain_candidates(
    job, description_html: str, http=requests, problems: list | None = None
) -> list[tuple[str, str, float]]:
    """[(domain, source, confidence)], best first, de-duplicated. Unconfirmed: see confirm_domain."""
    out: list[tuple[str, str, float]] = []

    def add(dom: str, source: str, conf: float) -> None:
        if dom and all(d != dom for d, _, _ in out):
            out.append((dom, source, conf))

    for url in _posting_urls(job):
        host = _host(url)
        if not _not_company_host(host):
            add(registrable(host), "posting_url", 0.9)
    for dom in _description_links(description_html, job.company):
        add(dom, "description_link", 0.7)
    try:
        for dom in wikidata_domains(job.company, http):
            add(dom, "wikidata", 0.8)
    except (requests.RequestException, ValueError) as e:
        log.info("wikidata lookup failed: %s", type(e).__name__)
        if problems is not None:
            problems.append("wikidata")
    return out


# ---------------------------------------------------------------- 2. confirmation
def _site_names(page: str) -> list[str]:
    names = list(_TITLE_RE.findall(page or "")[:1])
    for tag in _META_RE.findall(page or ""):
        if re.search(r"""(?i)(property|name)\s*=\s*["']og:site_name["']""", tag):
            m = re.search(r"""(?i)content\s*=\s*["']([^"']*)["']""", tag)
            if m:
                names.append(m.group(1))
    return [_html.unescape(n) for n in names]


def confirm_domain(domain: str, company: str, http=requests) -> bool | None:
    """True when https://<domain>/ (robots.txt permitting) has the company's name in its <title>
    or og:site_name, and does not redirect off the domain. None = could not tell (network, 5xx)."""
    want = normalise(company)
    if len(want) < 3 or not domain:
        return False
    rp = _robots(domain, http)
    url = f"https://{domain}/"
    if rp is not None and getattr(rp, "_jobpilot_unreachable", False):
        return None  # robots.txt could not be read (outage): undecided, never cached as "no"
    if rp is not None and not rp.can_fetch(UA["User-Agent"], url):
        return False
    try:
        r = http.get(url, headers=UA, timeout=TIMEOUT)
    except requests.RequestException as e:
        log.info("confirm %s: %s", domain, type(e).__name__)
        return None
    if r.status_code >= 500:
        return None
    final = _host(getattr(r, "url", "") or url)
    if r.status_code >= 400 or not _on_domain(final, domain):
        return False
    return any(_name_in_title(want, n) for n in _site_names(r.text or ""))


def _name_in_title(want: str, title: str) -> bool:
    """The company name as a whole word of the title, or a whole title segment ('Box' != 'Dropbox')."""
    segs = [normalise(x) for x in re.split(r"[|\-:–—·]", title or "")]
    if want in segs:
        return True
    words = re.findall(r"[a-z0-9]+", (title or "").lower())
    return want in words or want in {
        "".join(words[i:j]) for i in range(len(words)) for j in range(i + 1, min(len(words), i + 4) + 1)
    }


def discover_domain(job, description_html: str, *, http=requests, tracker=None) -> tuple[str, str]:
    """(domain, source) of the first confirmed candidate, or ("", ""). Cached per company 90 days."""
    dom, src, _ = discover_domain_ex(job, description_html, http=http, tracker=tracker)
    return dom, src


def discover_domain_ex(job, description_html: str, *, http=requests, tracker=None) -> tuple[str, str, bool]:
    """(domain, source, conclusive). "No domain" is cached only when every lookup gave a definite answer,
    so an outage never records a company as having no website."""
    key = f"discovery:{job.company.strip().lower()}"
    hit = _cache_get(tracker, key)
    if hit is not None:
        return hit.get("domain") or "", hit.get("source") or "", True
    problems: list = []
    conclusive = True
    for dom, source, _conf in company_domain_candidates(job, description_html, http, problems):
        ok = confirm_domain(dom, job.company, http)
        if ok:
            _cache_put(tracker, key, {"domain": dom, "source": source})
            return dom, source, True
        if ok is None:
            conclusive = False
    if problems:
        conclusive = False
    if conclusive:
        _cache_put(tracker, key, {"domain": "", "source": ""})
    return "", "", conclusive


# ---------------------------------------------------------------- 3. JSON-LD
def _walk(node, out: list[dict]) -> None:
    if isinstance(node, list):
        for n in node:
            _walk(n, out)
    elif isinstance(node, dict):
        out.append(node)
        for v in node.values():
            if isinstance(v, (dict, list)):
                _walk(v, out)


def _types(node: dict) -> set[str]:
    t = node.get("@type")
    return {str(x).rsplit("/", 1)[-1] for x in (t if isinstance(t, list) else [t]) if x}


def _emails_in(value) -> list[str]:
    vals = value if isinstance(value, list) else [value]
    out = []
    for v in vals:
        if isinstance(v, dict):
            out += _emails_in(v.get("email"))
        elif isinstance(v, str):
            e = v.strip().removeprefix("mailto:").split("?")[0].strip().lower()
            if EMAIL_RE.fullmatch(e):
                out.append(e)
    return out


def jsonld_contacts(html: str) -> list[str]:
    """Emails from schema.org JobPosting.applicationContact and ContactPoint.email in JSON-LD."""
    nodes: list[dict] = []
    for block in _JSONLD_RE.findall(html or ""):
        try:
            _walk(json.loads(_html.unescape(block.strip())), nodes)
        except ValueError:
            continue
    found: list[str] = []
    for n in nodes:
        types = _types(n)
        if "JobPosting" in types:
            found += _emails_in(n.get("applicationContact"))
        if "ContactPoint" in types:
            found += _emails_in(n.get("email"))
    out: list[str] = []
    for e in found:
        if e not in out and usable(e):
            out.append(e)
    return out


# ---------------------------------------------------------------- 4. GitHub organisation
def _org_logins(company: str) -> list[str]:
    s = unicodedata.normalize("NFKD", company or "").encode("ascii", "ignore").decode().lower()
    s = _LEGAL_SUFFIX.sub(" ", s)
    words = re.findall(r"[a-z0-9]+", s)
    out = []
    for login in ("".join(words), "-".join(words)):
        if len(login) >= 2 and login not in out:
            out.append(login)
    return out


def github_org_email(company: str, http=requests, domain: str = "", env: dict | None = None) -> list[dict]:
    """The public email of the company's GitHub org, only when the org's `blog` is on the confirmed
    company `domain` (so it is the right org) and the email is on that domain too. Low confidence."""
    if not domain:
        return []
    env = os.environ if env is None else env
    headers = {**UA, "Accept": "application/vnd.github+json"}
    token = env.get("GITHUB_TOKEN", "")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    for login in _org_logins(company):
        try:
            r = http.get(GITHUB_API + quote(login, safe="-"), headers=headers, timeout=TIMEOUT)
        except requests.RequestException as e:
            log.info("github org lookup failed: %s", type(e).__name__)
            raise  # the caller marks the lookup incomplete
        if r.status_code >= 500 or r.status_code == 429:
            raise requests.ConnectionError(f"github api unavailable ({r.status_code})")
        headers_in = getattr(r, "headers", None) or {}
        if r.status_code == 403 and str(headers_in.get("X-RateLimit-Remaining", "")) == "0":
            raise requests.ConnectionError("github rate limited")
        if r.status_code != 200:
            continue
        try:
            org = r.json() or {}
        except ValueError:
            continue
        blog = (org.get("blog") or "").strip()
        blog_host = _host(blog if "//" in blog else "https://" + blog)
        if not blog_host or registrable(blog_host) != domain:
            continue  # someone else's org with the same name
        email = (org.get("email") or "").strip().lower()
        if EMAIL_RE.fullmatch(email) and usable(email) and _on_domain(email.split("@")[1], domain):
            return [
                {
                    "email": email,
                    "name": "",
                    "role": "public email of the company's GitHub organisation",
                    "source": "github_org",
                    "confidence": 0.5,
                }
            ]
        return []
    return []


# ---------------------------------------------------------------- 5. MX over DNS-over-HTTPS
def _mx_answer(data: dict) -> bool | None:
    """True: MX present. False: domain doesn't exist or publishes no (or a null) MX. None: unknown."""
    status = data.get("Status")
    if status == 3:
        return False  # NXDOMAIN
    if status != 0:
        return None
    mx = [a for a in data.get("Answer") or [] if a.get("type") == 15]
    real = [a for a in mx if str(a.get("data") or "").split()[-1:] not in ([], ["."])]
    return bool(real)  # RFC 7505 null MX ("0 .") means "accepts no mail"


def mx_status(domain: str, http=requests) -> bool | None:
    q = urlencode({"name": domain, "type": "MX"})
    for url, headers in (
        (f"{DOH_GOOGLE}?{q}", {**UA, "accept": "application/dns-json"}),
        (f"{DOH_CLOUDFLARE}?{q}", {**UA, "accept": "application/dns-json"}),
    ):
        try:
            r = http.get(url, headers=headers, timeout=TIMEOUT)
            if r.status_code >= 400:
                continue
            got = _mx_answer(r.json() or {})
        except (requests.RequestException, ValueError, AttributeError) as e:
            log.info("DoH lookup failed: %s", type(e).__name__)
            continue
        if got is not None:
            return got
    return None


def has_mx(domain: str, http=requests, tracker=None) -> bool:
    """True only when a DoH resolver confirms the domain has a usable MX record. Definitive answers
    are cached 90 days; resolver failures are not cached (and count as False)."""
    domain = (domain or "").lower().strip(".")
    if not domain:
        return False
    key = f"mx:{domain}"
    hit = _cache_get(tracker, key)
    if hit is not None:
        return bool(hit.get("mx"))
    got = mx_status(domain, http)
    if got is not None:
        _cache_put(tracker, key, {"mx": got})
    return bool(got)
