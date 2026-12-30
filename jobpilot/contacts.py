"""Find a real address to write to about a job, from free and legitimate sources only.

In order of trust:
  (a) addresses written in the job posting itself (text or mailto: links)
  (b) recruiting addresses the company publishes on its own website: at most 3 pages
      (/careers, /jobs, /contact), robots.txt honoured, and only when the company's domain is
      known for certain (the posting's apply URL is on the company's own site, or
      `outreach.company_domains` in config names it). Never guessed from an ATS slug.
  (c) free email-finder APIs (providers.find_chain: Hunter, then Snov.io, then Tomba), each only
      when its key is set, checked by a verifier (MailboxValidator, QuickEmailVerification) when
      one is configured; unverified addresses are marked needs_human.
When neither config nor the posting URL gives the domain, discovery.py looks for it (description
links, Wikidata P856) and confirms it against the homepage. discovery.py also adds schema.org
JSON-LD contacts from the posting and the public email of the company's GitHub org, and every
address must have an MX record (DNS-over-HTTPS) or it is dropped.

Nothing here generates or guesses an address (no first.last@ patterns), reads LinkedIn or uses
people-search sites. No-reply and non-recruiting role mailboxes (privacy@, sales@, ...) are dropped.
Company-level results (b, c) are cached in the tracker for 30 days.
"""

from __future__ import annotations

import html as _html
import json
import logging
import os
import re
from datetime import datetime, timedelta, timezone
from urllib import robotparser
from urllib.parse import urlparse

import requests

from .http import UA
from .models import Job, html_to_text

log = logging.getLogger(__name__)

CACHE_DAYS = 30
SITE_PAGES = ("/careers", "/jobs", "/contact")
HUNTER_URL = "https://api.hunter.io/v2/domain-search"

# Hosts that belong to job boards / ATS vendors, not to the hiring company. A posting URL on one of
# these says nothing certain about the company's own domain, and addresses on them are the vendor's.
ATS_HOSTS = (
    "greenhouse.io",
    "lever.co",
    "ashbyhq.com",
    "myworkdayjobs.com",
    "myworkdaysite.com",
    "workday.com",
    "smartrecruiters.com",
    "workable.com",
    "bamboohr.com",
    "icims.com",
    "jobvite.com",
    "taleo.net",
    "successfactors.com",
    "successfactors.eu",
    "oraclecloud.com",
    "recruitee.com",
    "personio.de",
    "personio.com",
    "teamtailor.com",
    "breezy.hr",
    "rippling.com",
    "rippling-ats.com",
    "jazzhr.com",
    "applytojob.com",
    "linkedin.com",
    "indeed.com",
    "naukri.com",
    "wellfound.com",
    "angel.co",
    "instahyre.com",
    "glassdoor.com",
    "google.com",
    "ycombinator.com",
    "workatastartup.com",
    "hirist.com",
    "hirist.tech",
    "cutshort.io",
    "foundit.in",
    "monster.com",
    "gupy.io",
    "pinpointhq.com",
    "dover.com",
    "freshteam.com",
    "zohorecruit.com",
    "keka.com",
    "darwinbox.in",
)
# second-level public suffixes, so careers.acme.co.in -> acme.co.in (not co.in)
_SECOND_LEVEL = {"co", "com", "org", "net", "ac", "gov", "edu", "ltd", "plc"}

EMAIL_RE = re.compile(r"(?<![\w.%+-])([A-Za-z0-9][A-Za-z0-9._%+-]{0,63})@((?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,24})\b")
MAILTO_RE = re.compile(r"""(?i)href\s*=\s*["']\s*mailto:([^"'?\s]+)""")
NO_REPLY = re.compile(
    r"(?i)^(no[-_.]?reply|do[-_.]?not[-_.]?reply|donotreply|mailer[-_.]?daemon|bounces?|postmaster|"
    r"notifications?|alerts?|automated|system)([-_.+].*)?$"
)
# role mailboxes that are never the right inbox for a job application (info@/hello@ are kept only when
# the posting itself names them: site and Hunter results must look like recruiting)
NOT_RECRUITING = re.compile(
    r"(?i)^(privacy|gdpr|dpo|data[-_.]?protection|legal|compliance|security|abuse|accommodations?|"
    r"accessibility|support|help|helpdesk|press|media|pr|invoices?|billing|accounts|ap|finance|sales|"
    r"marketing|partners?|investors?|ir|webmaster|feedback|ethics|"
    r"whistleblow\w*|report\w*|fraud|safety|trust)([-_.+].*)?$"
)
RECRUITING = re.compile(
    r"(?i)(recruit|talent|career|jobs?\b|hiring|hire|^hr\b|^hr[-_.]|people|join|apply|ta[-_.]|resume|cv\b)"
)
_FILE_TLDS = {"png", "jpg", "jpeg", "gif", "svg", "webp", "pdf", "js", "css"}
_PLACEHOLDER_DOMAINS = ("example.com", "example.org", "domain.com", "email.com", "yourcompany.com", "company.com")

# A posting that says not to email: write nobody there.
PORTAL_ONLY = re.compile(
    r"(?i)(do not (?:send|e-?mail)|don't (?:send|e-?mail)|please refrain from (?:e-?mailing|contacting)|"
    r"applications? (?:sent |submitted )?(?:by|via) e-?mail (?:will not|won't|cannot) be|"
    r"(?:only|solely) (?:accept|consider)\w* applications? (?:through|via|on) (?:our|the)|"
    r"apply (?:only|exclusively) (?:through|via|on) (?:our|the)|no (?:e-?mails?|calls),? please)"
)


# ---------------------------------------------------------------- helpers
def registrable(host: str) -> str:
    host = (host or "").lower().strip(".")
    parts = host.split(".")
    if len(parts) >= 3 and parts[-2] in _SECOND_LEVEL and len(parts[-1]) == 2:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:]) if len(parts) >= 2 else host


def _on_domain(host: str, domain: str) -> bool:
    host = (host or "").lower()
    return host == domain or host.endswith("." + domain)


def _is_ats(host: str) -> bool:
    return any(_on_domain(host, a) for a in ATS_HOSTS)


def company_domain(job: Job, cfg: dict | None = None) -> str:
    """The company's own domain, or "" when it isn't known for certain. Sources: the config map
    `outreach.company_domains` (company name -> domain), else the posting URL when it is on the
    company's own site (not an ATS or job board). Never derived from a board slug or the name."""
    mapping = {
        str(k).strip().lower(): str(v).strip().lower()
        for k, v in ((cfg or {}).get("outreach", {}).get("company_domains") or {}).items()
    }
    if job.company.strip().lower() in mapping:
        return mapping[job.company.strip().lower()]
    host = urlparse(job.url or "").hostname or ""
    if not host or _is_ats(host) or re.fullmatch(r"[\d.]+", host):
        return ""
    dom = registrable(host)
    token = re.sub(r"[^a-z0-9]", "", job.company.lower())[:6]
    if len(token) < 3 or token not in re.sub(r"[^a-z0-9]", "", dom.split(".")[0]):
        return ""  # a job board or another company's site: never email its addresses for this job
    return dom


def portal_only(text: str) -> bool:
    return bool(PORTAL_ONLY.search(text or ""))


def usable(email: str) -> bool:
    local, _, domain = email.lower().rpartition("@")
    if not local or not domain or domain.rsplit(".", 1)[-1] in _FILE_TLDS:
        return False
    if any(_on_domain(domain, d) for d in _PLACEHOLDER_DOMAINS) or _is_ats(domain):
        return False
    return not (NO_REPLY.match(local) or NOT_RECRUITING.match(local))


def extract_emails(text_or_html: str) -> list[str]:
    """Addresses written in a page or posting, in order of appearance, de-duplicated, lower-cased."""
    raw = _html.unescape(_html.unescape(text_or_html or ""))
    found = [m.strip().strip(".") for m in MAILTO_RE.findall(raw)]
    plain = html_to_text(raw) if "<" in raw else raw
    found += [f"{a}@{d}".strip(".") for a, d in EMAIL_RE.findall(plain)]
    out: list[str] = []
    for e in found:
        e = e.lower()
        if "@" in e and e not in out and EMAIL_RE.fullmatch(e):
            out.append(e)
    return out


def _cand(email: str, source: str, confidence: float, name: str = "", role: str = "") -> dict:
    return {"email": email, "name": name, "role": role, "source": source, "confidence": round(confidence, 2)}


# ---------------------------------------------------------------- (a) the posting
def from_posting(job: Job, description_text: str, domain: str) -> list[dict]:
    out = []
    for e in extract_emails(description_text):
        if not usable(e):
            continue
        local, edom = e.split("@")
        conf = 0.9 + 0.05 * bool(domain and _on_domain(edom, domain)) + 0.04 * bool(RECRUITING.search(local))
        out.append(_cand(e, "job_posting", conf, role="named in the job posting"))
    return out


# ---------------------------------------------------------------- (b) the company's own site
def _robots(domain: str, http) -> robotparser.RobotFileParser | None:
    rp = robotparser.RobotFileParser()
    deny = robotparser.RobotFileParser()
    deny.parse(["User-agent: *", "Disallow: /"])
    try:
        r = http.get(f"https://{domain}/robots.txt", headers=UA, timeout=10)
    except requests.RequestException:
        deny._jobpilot_unreachable = True
        return deny  # unreachable robots.txt: treat as "disallow all" (RFC 9309)
    if r.status_code >= 500:
        deny._jobpilot_unreachable = True
        return deny
    if r.status_code >= 400:
        return None  # no robots.txt (4xx): crawling allowed
    rp.parse((r.text or "").splitlines())
    return rp


def from_website(domain: str, http=requests, problems: list | None = None) -> list[dict]:
    """Recruiting addresses on the company's own domain, from at most 3 pages of its site.
    Network failures and 5xx are added to `problems` so the result is not cached as 'nothing'."""
    rp = _robots(domain, http)
    if rp is not None and problems is not None and getattr(rp, "_jobpilot_unreachable", False):
        problems.append("robots.txt unreachable")
    out: list[dict] = []
    for path in SITE_PAGES:  # exactly these 3 pages, never more
        url = f"https://{domain}{path}"
        if rp is not None and not rp.can_fetch(UA["User-Agent"], url):
            continue
        try:
            r = http.get(url, headers=UA, timeout=12, allow_redirects=False)  # robots checked per URL
        except requests.RequestException as e:
            log.info("site page %s: %s", url, type(e).__name__)
            if problems is not None:
                problems.append(type(e).__name__)
            continue
        if r.status_code >= 500 and problems is not None:
            problems.append(f"HTTP {r.status_code}")
        final = urlparse(getattr(r, "url", "") or url).hostname or ""
        if r.status_code >= 400 or not _on_domain(final, domain):
            continue  # moved off the company's domain (to an ATS or elsewhere): not its own page
        for e in extract_emails(r.text or ""):
            local, edom = e.split("@")
            if not (usable(e) and _on_domain(edom, domain) and RECRUITING.search(local)):
                continue
            if all(c["email"] != e for c in out):
                out.append(_cand(e, f"company_site:{path}", 0.8, role="recruiting address on company site"))
    return out


# ---------------------------------------------------------------- (c) finder APIs (providers.py)
_ROLE_ORDER = (
    "recruit",
    "talent",
    "hiring",
    "engineering manager",
    "head of engineering",
    "director of engineering",
    "head of ai",
    "people",
    "hr",
)


def _role_rank(role: str) -> int:
    r = (role or "").lower()
    return next((i for i, k in enumerate(_ROLE_ORDER) if k in r), 99)


# ---------------------------------------------------------------- cache (tracker)
def _cache_get(tracker, company: str) -> dict | None:
    if tracker is None:
        return None
    raw = tracker.meta_get(f"contacts:{company.strip().lower()}")
    if not raw:
        return None
    try:
        hit = json.loads(raw)
        when = datetime.fromisoformat(hit["fetched"])
    except (ValueError, KeyError, TypeError):
        return None
    if datetime.now(timezone.utc) - when > timedelta(days=CACHE_DAYS):
        return None
    return hit


def _cache_put(tracker, company: str, domain: str, candidates: list[dict]) -> None:
    if tracker is None:
        return
    payload = {
        "fetched": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "domain": domain,
        "candidates": candidates,
    }
    tracker.meta_set(f"contacts:{company.strip().lower()}", json.dumps(payload))


# ---------------------------------------------------------------- entry point
def find_contacts(
    job: Job,
    description_text: str,
    *,
    cfg: dict | None = None,
    tracker=None,
    http=requests,
    env: dict | None = None,
) -> list[dict]:
    """Ranked [{email, name, role, source, confidence}], best first. Empty when nothing real was found."""
    from . import discovery  # late import: discovery imports helpers from this module

    env = os.environ if env is None else env
    desc = description_text or job.description
    cached = _cache_get(tracker, job.company)
    domain = company_domain(job, cfg)
    discovered_ok = True
    if not domain and cached is not None:  # cached only after a conclusive lookup
        domain = cached.get("domain") or ""
    elif not domain:
        try:
            domain, _src, discovered_ok = discovery.discover_domain_ex(job, desc, http=http, tracker=tracker)
        except Exception as e:  # noqa: BLE001  discovery is best effort; never log response text
            log.info("domain discovery failed for %s: %s", job.company, type(e).__name__)
            domain, discovered_ok = "", False
    found = [  # structured contact in the posting first, so its source is the one recorded
        _cand(e, "jsonld", 0.95 if (domain and _on_domain(e.split("@")[1], domain)) else 0.75, role="posting JSON-LD")
        for e in discovery.jsonld_contacts(desc)
    ]
    found += from_posting(job, desc, domain)

    if cached is not None:
        company_level = cached.get("candidates") or []
    else:
        company_level, complete = [], discovered_ok  # an outage is never cached as "nothing found"
        if domain:
            site_problems: list = []
            company_level += from_website(domain, http, site_problems)
            if site_problems:
                complete = False
            if not company_level:  # free and low confidence: only when the site had nothing
                try:
                    company_level += discovery.github_org_email(job.company, http, domain, env)
                except Exception as e:  # noqa: BLE001
                    log.info("github org lookup failed for %s: %s", domain, type(e).__name__)
                    complete = False
            if not company_level:  # spend the small free quotas only when every free source had nothing
                from . import providers

                key_env = ((cfg or {}).get("outreach") or {}).get("hunter_api_key_env") or "HUNTER_API_KEY"
                if key_env != "HUNTER_API_KEY" and env.get(key_env):
                    env = {**env, "HUNTER_API_KEY": env[key_env]}
                chain = providers.find_chain(domain, job.company, tracker, env=env, http=http)
                company_level += list(chain)
                complete = complete and chain.complete
        if complete:
            _cache_put(tracker, job.company, domain, company_level)

    out: list[dict] = []
    mx: dict[str, bool] = {}
    for c in found + company_level:
        if any(o["email"] == c["email"] for o in out):
            continue
        edom = c["email"].rpartition("@")[2]
        if edom not in mx:
            mx[edom] = discovery.has_mx(edom, http, tracker)
        if mx[edom]:  # no MX record: mail to it would bounce
            out.append(c)
    src_rank = {"job_posting": 0, "jsonld": 0, "company_site": 1, "hunter": 2, "snov": 2, "tomba": 2, "github_org": 3}
    out.sort(key=lambda c: (src_rank.get(c["source"].split(":")[0], 9), -c["confidence"]))
    return out
