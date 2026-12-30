"""A set-once chain of FREE email finders and verifiers that keeps working when one provider
changes, runs out or dies.

Finders, tried in order until one returns recruiting addresses: Hunter, Snov.io, Tomba.
Verifiers, tried in order until one gives a verdict: MailboxValidator, QuickEmailVerification.
A provider whose key (GitHub secret) is missing is skipped. Nothing here guesses addresses.

Health is kept in the tracker's meta table (key ``provider:<name>``), one JSON record each:
  - disabled   HTTP 401/402/403, 410 Gone, or a 'plan'/'deprecated' error. Stays off until a manual
               reset: replace the secret (a new key re-enables it) or `python -m jobpilot providers
               --reset NAME`. The weekly report lists it.
  - exhausted  HTTP 429 or a quota/credits error, or our own count reached the free quota. Off until
               the 1st of next month (providers with a daily free allowance: until tomorrow, UTC).
  - network errors, timeouts, 5xx: skipped this time only.
Usage is counted per month (and per day where the free plan is daily) and the chain stops
*before* the free quota, so a free plan is never billed or blocked.

Keys: Hunter, Snov.io and Tomba take keys in headers / POST bodies. MailboxValidator and
QuickEmailVerification only accept the key in the query string, so URLs are never logged, error
texts are never logged or stored raw (only the exception type / HTTP status), and anything stored
passes through mask().

Provider docs checked on 2026-12-30 (cited per class below). Where a doc did not say, the code
says "ASSUMED" and handles the unknown defensively.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
from datetime import date, datetime, timedelta, timezone

import requests

from . import contacts as _c
from .http import UA

log = logging.getLogger(__name__)

TIMEOUT = 15  # seconds, every call
MAX_VERIFY = 3  # verifier credits spent per company at most
POSITION_RE = re.compile(r"(?i)(recruit|talent|\bhr\b|human resources|people|hiring)")

HUNTER_URL = "https://api.hunter.io/v2/domain-search"
SNOV_AUTH_URL = "https://api.snov.io/v1/oauth/access_token"
SNOV_PROSPECTS_START = "https://api.snov.io/v2/domain-search/prospects/start"
SNOV_PROSPECTS_RESULT = "https://api.snov.io/v2/domain-search/prospects/result/"
SNOV_EMAILS_RESULT = "https://api.snov.io/v2/domain-search/prospects/search-emails/result/"
TOMBA_URL = "https://api.tomba.io/v1/domain-search"
MBV_URL = "https://api.mailboxvalidator.com/v2/validation/single"
QEV_URL = "https://api.quickemailverification.com/v1/verify"

_QUOTA_WORDS = re.compile(r"(?i)(quota|credit|usage limit|limit reached|limit exceeded|exceeded|too many requests)")
_PLAN_WORDS = re.compile(r"(?i)\bplan\b")
_DEPRECATED_WORDS = re.compile(r"(?i)(deprecat|no longer (?:supported|available)|sunset)")
_SECRETISH = re.compile(r"(?i)\b(key|apikey|api_key|secret|token|client_secret|access_token)=[^&\s\"']+")


_LAST_CALL: dict[str, float] = {}  # provider name -> time of its last call in this process


class ProviderError(Exception):
    """kind: 'disabled' | 'exhausted' | 'skip'. reason: short, key-free text (status + category)."""

    def __init__(self, kind: str, reason: str):
        super().__init__(reason)
        self.kind, self.reason = kind, reason


def mask(text: str, secrets=()) -> str:
    """Remove secret values and key=... query pairs from any text before it is logged or stored."""
    out = str(text or "")
    for s in secrets:
        if s and len(s) >= 3:
            out = out.replace(s, "***")
    return _SECRETISH.sub(lambda m: f"{m.group(1)}=***", out)


def _error_text(body) -> str:
    """The provider's own error message(s) from a JSON body, for keyword classification only."""
    if not isinstance(body, dict):
        return ""
    parts: list[str] = []
    for k in ("message", "error", "error_message", "errors", "detail", "details"):
        v = body.get(k)
        if isinstance(v, str):
            parts.append(v)
        elif isinstance(v, dict):
            parts += [str(x) for x in v.values() if isinstance(x, (str, int))]
        elif isinstance(v, list):
            for e in v:
                parts += [str(x) for x in (e.values() if isinstance(e, dict) else [e]) if isinstance(x, (str, int))]
    return " ".join(parts)


def classify_text(text: str) -> str | None:
    """'disabled' for deprecated / plan errors, 'exhausted' for quota errors, else None.
    Quota words win over 'plan' ("upgrade your plan: monthly limit reached" recovers on its own)."""
    if _DEPRECATED_WORDS.search(text):
        return "disabled"
    if _QUOTA_WORDS.search(text):
        return "exhausted"
    if _PLAN_WORDS.search(text):
        return "disabled"
    return None


# ---------------------------------------------------------------- providers
class Provider:
    name = ""
    env_vars: tuple[str, ...] = ()
    monthly_free_quota = 0
    daily_free_quota = 0  # 0: no daily allowance
    min_interval = 0.0  # seconds between calls within one run (free-plan rate limits)

    def __init__(self, env=None, http=requests, sleep=time.sleep, clock=time.monotonic):
        self.env = os.environ if env is None else env
        self.http, self.sleep, self.clock = http, sleep, clock
        self.used = 0  # credits spent by the current call (set by the chain)
        self.remaining = 0  # credits the current call may spend (set by the chain)
        self._last = None

    # --- keys
    def configured(self) -> bool:
        return bool(self.env_vars) and all(self.env.get(v) for v in self.env_vars)

    def secrets(self) -> list[str]:
        return [self.env.get(v, "") for v in self.env_vars]

    def fingerprint(self) -> str:
        """A short one-way tag of the key, so a replaced secret re-enables a disabled provider."""
        return hashlib.sha256("\0".join(self.secrets()).encode()).hexdigest()[:12]

    # --- HTTP
    def _pace(self) -> None:
        last = _LAST_CALL.get(self.name, self._last)  # shared across objects: one per company is built
        if self.min_interval and last is not None:
            wait = self.min_interval - (self.clock() - last)
            if wait > 0:
                self.sleep(wait)
        self._last = self.clock()
        _LAST_CALL[self.name] = self._last

    def _get(self, url: str, **kw):
        self._pace()
        return self.http.get(url, timeout=TIMEOUT, **kw)

    def _post(self, url: str, **kw):
        self._pace()
        return self.http.post(url, timeout=TIMEOUT, **kw)

    def provider_error(self, status: int, body) -> ProviderError | None:
        """Provider-specific overrides of the generic status rules (see subclasses)."""
        return None

    def check(self, r):
        """JSON body of a successful response, or raise ProviderError with a key-free reason."""
        status = int(getattr(r, "status_code", 0) or 0)
        try:
            body = r.json()
        except ValueError:
            body = None
        special = self.provider_error(status, body)
        if special is not None:
            raise special
        if 200 <= status < 300:
            if body is None:
                raise ProviderError("skip", f"HTTP {status}: response is not JSON")
            kind = (
                classify_text(_error_text(body))
                if isinstance(body, dict) and str(body.get("success")).lower() == "false"
                else None
            )
            if kind:
                raise ProviderError(kind, f"HTTP {status}: {kind} error in response")
            return body
        if status in (401, 402, 403):
            raise ProviderError("disabled", f"HTTP {status}")
        if status == 410:
            raise ProviderError("disabled", "HTTP 410 (deprecated)")
        if status == 429:
            raise ProviderError("exhausted", "HTTP 429")
        if status >= 500 or status == 0:
            raise ProviderError("skip", f"HTTP {status}")
        kind = classify_text(_error_text(body))
        if kind:
            raise ProviderError(kind, f"HTTP {status}: {'plan/deprecated' if kind == 'disabled' else 'quota'} error")
        raise ProviderError("skip", f"HTTP {status}")

    def spend(self, n: int = 1) -> None:
        """Called before every credit-costing request; stops before the free quota."""
        if self.used + n > self.remaining:
            raise ProviderError("exhausted", "free quota reached (counted locally)")
        self.used += n

    # --- results
    def _keep(self, email: str, domain: str, role: str, department: str = "") -> bool:
        email = (email or "").lower()
        if not _c.EMAIL_RE.fullmatch(email) or not _c.usable(email) or not _c._on_domain(email.split("@")[1], domain):
            return False
        # someone at the company, but not a recruiter / HR / hiring manager: never
        return bool(POSITION_RE.search(role or "")) or _c._role_rank(role) != 99 or (department or "").lower() == "hr"

    def find(self, domain: str, company: str) -> list[dict]:  # pragma: no cover - interface
        raise NotImplementedError

    def verify(self, email: str) -> str:  # pragma: no cover - interface
        raise NotImplementedError


def _hit(email, name, role, confidence, verified) -> dict:
    return {
        "email": email.lower(),
        "name": name,
        "role": role,
        "confidence": round(confidence, 2),
        "verified": bool(verified),
    }


class Hunter(Provider):
    """https://hunter.io/api-documentation (Domain Search), checked 2026-12-30:
    GET /v2/domain-search, key in the X-API-KEY header; free plan: limit+offset must not exceed 10
    (`pagination_error`); emails[].value/position/department/confidence/verification.status.
    Errors: 401 no valid key; 403 "You have reached the rate limit" (per-second/minute) -> skip,
    NOT disabled; 429 usage limit reached -> exhausted. Free plan: 50 credits/month
    (https://www.hunter.io/api/domain-search)."""

    name = "hunter"
    env_vars = ("HUNTER_API_KEY",)
    monthly_free_quota = 50

    def provider_error(self, status, body):
        if status == 403:  # Hunter's docs: 403 = rate limit, not a dead key
            return ProviderError("skip", "HTTP 403 (rate limit)")
        return None

    def find(self, domain, company):
        self.spend(1)
        r = self._get(
            HUNTER_URL,
            params={"domain": domain, "department": "hr", "limit": 10},  # never limit+offset > 10
            headers={**UA, "X-API-KEY": self.env["HUNTER_API_KEY"]},
        )
        out = []
        for e in (self.check(r).get("data") or {}).get("emails") or []:
            email = (e.get("value") or "").lower()
            status = ((e.get("verification") or {}).get("status") or "").lower()
            role = e.get("position") or ""
            if status != "valid" or not self._keep(email, domain, role, e.get("department") or ""):
                continue
            name = f"{e.get('first_name') or ''} {e.get('last_name') or ''}".strip()
            conf = 0.5 + min(float(e.get("confidence") or 0), 100) / 400  # 0.50..0.75
            out.append(_hit(email, name, role, conf, True))
        return out


class Snov(Provider):
    """https://snov.io/api, checked 2026-12-30:
    POST /v1/oauth/access_token (grant_type=client_credentials, client_id, client_secret) ->
    access_token (expires_in 3600), sent as `Authorization: Bearer`.
    POST /v2/domain-search/prospects/start (domain, positions[] up to 10, page) -> meta.task_hash,
    links.result; GET /v2/domain-search/prospects/result/{task_hash} -> status 'completed',
    data[] (first_name, last_name, position, search_emails_start). POST search_emails_start ->
    task_hash; GET /v2/domain-search/prospects/search-emails/result/{task_hash} -> data.emails[]
    (email, smtp_status valid|unknown). 1 credit per prospect with an email; 60 requests/minute;
    deprecated methods return 410 Gone.
    ASSUMED (not stated in the docs read): the prospects search itself is counted as 1 credit
    (conservative), the free Trial gives 50 credits/month, in-progress status names, and the exact
    error codes (generic rules apply)."""

    name = "snov"
    env_vars = ("SNOV_CLIENT_ID", "SNOV_CLIENT_SECRET")
    monthly_free_quota = 50
    MAX_PROSPECTS = 3
    POLLS, POLL_WAIT = 6, 2.0
    POSITIONS = ["Recruiter", "Technical Recruiter", "Talent Acquisition", "HR Manager", "Human Resources", "People"]

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self._bearer: str | None = None

    def _auth(self) -> dict:
        if not self._bearer:
            r = self._post(
                SNOV_AUTH_URL,
                data={
                    "grant_type": "client_credentials",
                    "client_id": self.env["SNOV_CLIENT_ID"],
                    "client_secret": self.env["SNOV_CLIENT_SECRET"],
                },
                headers=UA,
            )
            self._bearer = str(self.check(r).get("access_token") or "")
            if not self._bearer:
                raise ProviderError("skip", "no access token in response")
        return {**UA, "Authorization": f"Bearer {self._bearer}"}

    @staticmethod
    def _snov_url(url, fallback_base: str, task_hash: str) -> str:
        if isinstance(url, str) and url.startswith("https://api.snov.io/"):
            return url  # only ever follow links on Snov's own API host
        if not task_hash:
            raise ProviderError("skip", "no task hash in response")
        return fallback_base + str(task_hash)

    def _poll(self, url: str, headers: dict) -> dict:
        for i in range(self.POLLS):
            body = self.check(self._get(url, headers=headers))
            status = str(body.get("status") or "").lower()
            if status == "completed" or (not status and body.get("data") is not None):
                return body
            if i < self.POLLS - 1:
                self.sleep(self.POLL_WAIT)
        raise ProviderError("skip", "search still running after polling")

    def find(self, domain, company):
        headers = self._auth()
        self.spend(1)
        start = self.check(
            self._post(SNOV_PROSPECTS_START, data={"domain": domain, "positions[]": self.POSITIONS}, headers=headers)
        )
        res_url = self._snov_url(
            (start.get("links") or {}).get("result"),
            SNOV_PROSPECTS_RESULT,
            (start.get("meta") or {}).get("task_hash"),
        )
        prospects = self._poll(res_url, headers).get("data") or []
        out = []
        for p in [p for p in prospects if isinstance(p, dict) and POSITION_RE.search(p.get("position") or "")][
            : self.MAX_PROSPECTS
        ]:
            link = p.get("search_emails_start")
            if not (isinstance(link, str) and link.startswith("https://api.snov.io/")):
                continue
            self.spend(1)
            st = self.check(self._post(link, headers=headers))
            url = self._snov_url(
                (st.get("links") or {}).get("result"), SNOV_EMAILS_RESULT, (st.get("meta") or {}).get("task_hash")
            )
            data = self._poll(url, headers).get("data") or {}
            emails = data.get("emails") if isinstance(data, dict) else None
            name = f"{p.get('first_name') or ''} {p.get('last_name') or ''}".strip()
            role = p.get("position") or ""
            for e in emails or []:
                email = (e.get("email") or "").lower()
                smtp = (e.get("smtp_status") or "").lower()
                if smtp == "invalid" or not self._keep(email, domain, role):
                    continue
                out.append(_hit(email, name, role, 0.6 if smtp == "valid" else 0.5, smtp == "valid"))
        return out


class Tomba(Provider):
    """https://tomba.io/api/domain-search, checked 2026-12-30:
    GET https://api.tomba.io/v1/domain-search with X-Tomba-Key / X-Tomba-Secret headers; params
    domain, limit (at most 10 on the Free plan), department; data.emails[] with email,
    first_name, last_name, position, department, score (0-100), verification.status (valid,
    accept_all, invalid, unknown). Free plan (https://tomba.io/pricing): 25 searches/month,
    finder rate limit 2/min. ASSUMED: 'hr' is an accepted department value (the docs list none);
    on a 400 the search is retried once without it. Error codes beyond 429/451: not documented."""

    name = "tomba"
    env_vars = ("TOMBA_KEY", "TOMBA_SECRET")
    monthly_free_quota = 25
    min_interval = 31.0  # free plan: 2 requests per minute

    def find(self, domain, company):
        headers = {**UA, "X-Tomba-Key": self.env["TOMBA_KEY"], "X-Tomba-Secret": self.env["TOMBA_SECRET"]}
        self.spend(1)
        r = self._get(TOMBA_URL, params={"domain": domain, "department": "hr", "limit": 10}, headers=headers)
        if getattr(r, "status_code", 0) == 400:  # department value not accepted: once more without it
            self.spend(1)  # a second search is a second credit
            r = self._get(TOMBA_URL, params={"domain": domain, "limit": 10}, headers=headers)
        if getattr(r, "status_code", 0) == 429 and "quota" not in (getattr(r, "text", "") or "").lower():
            raise requests.ConnectionError("tomba rate limit (per minute): skipped this time")
        out = []
        for e in (self.check(r).get("data") or {}).get("emails") or []:
            email = (e.get("email") or "").lower()
            status = ((e.get("verification") or {}).get("status") or "").lower()
            role = e.get("position") or ""
            if status == "invalid" or not self._keep(email, domain, role, e.get("department") or ""):
                continue
            name = (e.get("full_name") or f"{e.get('first_name') or ''} {e.get('last_name') or ''}").strip()
            conf = 0.5 + min(float(e.get("score") or 0), 100) / 400
            out.append(_hit(email, name, role, conf, status == "valid"))
        return out


class MailboxValidator(Provider):
    """https://www.mailboxvalidator.com/api-single-validation, checked 2026-12-30:
    GET https://api.mailboxvalidator.com/v2/validation/single?key=&email=&format=json ->
    status (bool), is_disposable, is_server_down, is_greylisted, credits_available ...
    Errors: error.error_code 10001 key not found / 10002 disabled / 10003 expired (HTTP 401) ->
    disabled; 10004 insufficient credits (also HTTP 401!) -> exhausted; 10000/10005 -> skip.
    The key must go in the query string: URLs are never logged. ASSUMED: 300 free credits/month
    (the docs pages read did not state the free amount)."""

    name = "mailboxvalidator"
    env_vars = ("MAILBOXVALIDATOR_KEY",)
    monthly_free_quota = 300

    def provider_error(self, status, body):
        err = body.get("error") if isinstance(body, dict) else None
        if not isinstance(err, dict):
            return None
        code = int(err.get("error_code") or 0)
        if code == 10004:
            return ProviderError("exhausted", f"HTTP {status}: error 10004 (insufficient credits)")
        if code in (10001, 10002, 10003):
            return ProviderError("disabled", f"HTTP {status}: error {code} (key not found/disabled/expired)")
        return ProviderError("skip", f"HTTP {status}: error {code}")

    def verify(self, email):
        self.spend(1)
        r = self._get(MBV_URL, params={"key": self.env["MAILBOXVALIDATOR_KEY"], "email": email, "format": "json"})
        b = self.check(r)
        if b.get("is_server_down") is True or b.get("is_greylisted") is True:
            return "unknown"
        if b.get("status") is True and b.get("is_disposable") is not True:
            return "valid"
        if b.get("status") is False or b.get("is_disposable") is True:
            return "invalid"
        return "unknown"


class QuickEmailVerification(Provider):
    """https://docs.quickemailverification.com/email-verification-api/verify-an-email-address and
    .../kick-start-with-email-validation-api, checked 2026-12-30:
    GET https://api.quickemailverification.com/v1/verify?email=&apikey= -> result
    (valid|invalid|unknown), disposable, success, message. HTTP 401 bad key, 403 account
    disabled -> disabled; 402 "running out of its credit limit" and 429 rate limit -> exhausted
    (402 is a credits error per QEV's own docs, so it recovers instead of needing a reset).
    Free: 100 credits/day (https://quickemailverification.com/email-verification-api), so
    'exhausted' lasts until tomorrow. Key in the query string: URLs are never logged."""

    name = "qev"
    env_vars = ("QEV_KEY",)
    monthly_free_quota = 3000
    daily_free_quota = 100

    def provider_error(self, status, body):
        if status == 402:
            return ProviderError("exhausted", "HTTP 402 (credits)")
        return None

    def verify(self, email):
        self.spend(1)
        b = self.check(self._get(QEV_URL, params={"email": email, "apikey": self.env["QEV_KEY"]}, headers=UA))
        res = str(b.get("result") or "").lower()
        if res == "valid" and str(b.get("disposable")).lower() != "true":
            return "valid"
        if res == "invalid" or (res == "valid" and str(b.get("disposable")).lower() == "true"):
            return "invalid"
        return "unknown"


FINDERS = (Hunter, Snov, Tomba)
VERIFIERS = (MailboxValidator, QuickEmailVerification)
ALL = FINDERS + VERIFIERS
FINDER_SOURCES = frozenset(p.name for p in FINDERS)


# ---------------------------------------------------------------- health (tracker meta)
class _MemoryMeta:
    """Stand-in when no tracker is given (tests, one-off calls): health lives for this process."""

    def __init__(self):
        self.d: dict[str, str] = {}

    def meta_get(self, k):
        return self.d.get(k)

    def meta_set(self, k, v):
        self.d[k] = v


def _first_of_next_month(d: date) -> date:
    return (d.replace(day=1) + timedelta(days=32)).replace(day=1)


def load(tracker, name: str) -> dict:
    raw = tracker.meta_get(f"provider:{name}") if tracker is not None else None
    try:
        rec = json.loads(raw) if raw else {}
    except ValueError:
        rec = {}
    return rec if isinstance(rec, dict) else {}


def save(tracker, name: str, rec: dict) -> None:
    tracker.meta_set(f"provider:{name}", json.dumps(rec, sort_keys=True))


def reset(tracker, name: str) -> None:
    """Manual reset after fixing a disabled provider (new key, new plan)."""
    rec = load(tracker, name)
    rec.update({"state": "ok", "reason": "", "until": ""})
    save(tracker, name, rec)


def _usable_now(p: Provider, rec: dict, today: date) -> bool:
    state = rec.get("state") or "ok"
    if state == "disabled":
        if rec.get("key_fp") and rec["key_fp"] != p.fingerprint():
            rec.update({"state": "ok", "reason": "", "until": ""})  # the secret was replaced: try again
            return True
        return False
    if state == "exhausted":
        until = rec.get("until") or ""
        if until and today.isoformat() < until:
            return False
        rec.update({"state": "ok", "reason": "", "until": ""})
    return True


def _remaining(p: Provider, rec: dict, today: date) -> int:
    month, day = today.strftime("%Y-%m"), today.isoformat()
    left = p.monthly_free_quota - int((rec.get("usage") or {}).get(month, 0))
    if p.daily_free_quota:
        left = min(left, p.daily_free_quota - int((rec.get("daily") or {}).get(day, 0)))
    return max(0, left)


def _record_use(p: Provider, rec: dict, today: date, n: int) -> None:
    if n <= 0:
        return
    month, day = today.strftime("%Y-%m"), today.isoformat()
    rec["usage"] = {month: int((rec.get("usage") or {}).get(month, 0)) + n}  # only the current month is kept
    if p.daily_free_quota:
        rec["daily"] = {day: int((rec.get("daily") or {}).get(day, 0)) + n}


def _mark(p: Provider, rec: dict, kind: str, reason: str, today: date, now: datetime) -> None:
    reason = mask(reason, p.secrets())[:120]
    if kind == "disabled":
        rec.update({"state": "disabled", "reason": reason, "until": "", "since": now.isoformat(timespec="seconds")})
        rec["key_fp"] = p.fingerprint()
    elif kind == "exhausted":
        until = today + timedelta(days=1) if p.daily_free_quota else _first_of_next_month(today)
        if p.daily_free_quota and _remaining(p, {**rec, "daily": {}}, today) <= 0:
            until = _first_of_next_month(today)  # the monthly allowance is gone too
        rec.update({"state": "exhausted", "reason": reason, "until": until.isoformat()})


def call(p: Provider, method: str, arg, *args, tracker, now: datetime):
    """Run one provider call with health, quota and error handling. Returns the result, or None
    when the provider was not usable or failed (the reason is recorded, never the key or URL)."""
    today = now.date()
    rec = load(tracker, p.name)
    if not _usable_now(p, rec, today):
        return None
    p.remaining, p.used = _remaining(p, rec, today), 0
    if p.remaining <= 0:
        _mark(p, rec, "exhausted", "free quota reached (counted locally)", today, now)
        save(tracker, p.name, rec)
        log.info("provider %s: free quota reached, resting until %s", p.name, rec["until"])
        return None
    result = None
    try:
        result = getattr(p, method)(arg, *args)
        rec["last_ok"] = now.isoformat(timespec="seconds")
    except ProviderError as e:
        if e.kind in ("disabled", "exhausted"):
            _mark(p, rec, e.kind, e.reason, today, now)
        log.warning("provider %s %s: %s", p.name, e.kind, mask(e.reason, p.secrets()))
    except requests.RequestException as e:  # network: skip this time only. Never log str(e): it holds the URL
        log.warning("provider %s skipped: network %s", p.name, type(e).__name__)
    except Exception as e:  # noqa: BLE001  a provider changing its JSON must not stop the night
        log.warning("provider %s skipped: %s", p.name, type(e).__name__)
    _record_use(p, rec, today, p.used)
    rec.setdefault("state", "ok")
    save(tracker, p.name, rec)
    return result


class ChainResult(list):
    """Candidates, best first. `complete` is False when a configured finder could not be asked
    (network, rest, quota), so the caller should not cache an empty answer for long."""

    complete = True


def find_chain(
    domain: str,
    company: str,
    tracker=None,
    *,
    env=None,
    http=requests,
    now: datetime | None = None,
    sleep=time.sleep,
    clock=time.monotonic,
) -> ChainResult:
    """Recruiting addresses at `domain` from the first finder that has some, each checked by a
    verifier when any verifier key is set. Candidate: {email, name, role, source, confidence,
    verified, verified_by, needs_human}. Addresses a verifier calls invalid are dropped."""
    env = os.environ if env is None else env
    tracker = tracker if tracker is not None else _MemoryMeta()
    now = now or datetime.now(timezone.utc)
    out = ChainResult()
    answered = configured = False
    for cls in FINDERS:
        p = cls(env, http, sleep, clock)
        if not p.configured():
            continue
        configured = True
        got = call(p, "find", domain, company, tracker=tracker, now=now)
        if got is None:
            continue
        answered = True
        seen = set()
        for h in got:
            if h["email"] not in seen:
                seen.add(h["email"])
                out.append({**h, "source": p.name})
        if out:
            break
    out.complete = answered or not configured
    if not out:
        return out
    out.sort(key=lambda c: (not c["verified"], _c._role_rank(c["role"]), -c["confidence"]))

    verifiers = [v for v in (cls(env, http, sleep, clock) for cls in VERIFIERS) if v.configured()]
    kept = ChainResult()
    kept.complete = out.complete
    spent = 0
    for c in out:
        c = {**c, "verified_by": "", "needs_human": True}
        if verifiers and spent < MAX_VERIFY and not any(k.get("verified_by") for k in kept):
            spent += 1
            verdict = "unknown"
            for v in verifiers:
                r = call(v, "verify", c["email"], tracker=tracker, now=now)
                if r in ("valid", "invalid"):
                    verdict, c["verified_by"] = r, v.name
                    break
            if verdict == "invalid":
                continue
            c["needs_human"] = verdict != "valid"
        kept.append(c)
    kept.sort(key=lambda c: (c["needs_human"], not c["verified"], _c._role_rank(c["role"]), -c["confidence"]))
    return kept


# ---------------------------------------------------------------- report
def status_lines(tracker, now: datetime | None = None) -> list[str]:
    """One short line per provider for the weekly report (no keys, no addresses)."""
    today = (now or datetime.now(timezone.utc)).date()
    month = today.strftime("%Y-%m")
    lines = []
    for cls in ALL:
        rec = load(tracker, cls.name)
        if not rec:
            lines.append(f"{cls.name}: not used yet (no key set, or nothing needed it)")
            continue
        used = int((rec.get("usage") or {}).get(month, 0))
        state = rec.get("state") or "ok"
        if state == "exhausted" and (rec.get("until") or "") <= today.isoformat():
            state = "ok"
        txt = f"{cls.name}: {state}, {used}/{cls.monthly_free_quota} used this month"
        if state == "disabled":
            txt += (
                f" (DISABLED: {rec.get('reason') or 'error'}; replace the secret or run "
                f"`python -m jobpilot providers --reset {cls.name}`)"
            )
        elif state == "exhausted":
            txt += f" (resting until {rec.get('until')}: {rec.get('reason') or 'quota'})"
        lines.append(txt)
    return lines
