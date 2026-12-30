"""Hard filters: market detection, seniority, exclusions, salary floors, visa signals.
Each returns (keep: bool, reason: str)."""

from __future__ import annotations

import csv
import re
from functools import lru_cache
from pathlib import Path

from .models import Job

YEARS_RE = re.compile(r"(\d{1,2})\s*(?:\+|plus)?\s*(?:-|to|–)?\s*(\d{1,2})?\s*\+?\s*(?:years|yrs)", re.I)
LPA_RE = re.compile(r"(\d{1,3}(?:\.\d)?)\s*(?:-|to|–)\s*(\d{1,3}(?:\.\d)?)\s*(?:lpa|lakhs?|l\b)", re.I)


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", " ", (s or "").lower())


def detect_market(job: Job, cfg: dict) -> str:
    from .config import home_token

    home = home_token(cfg)
    loc = _norm(job.location)
    for city in cfg["home"]["cities"]:
        if city != "remote" and city in loc:
            return home
    if home in loc:
        return home
    for m in cfg["international"]["markets"]:
        if m["country"].lower() in loc or any(c in loc for c in m["cities"]):
            return m["country"]
    # remote roles: treat as home only if the JD mentions the home country (or a region containing it)
    if "remote" in loc:
        text = _norm(job.description)
        regions = cfg["home"].get("regions") or (["apac"] if home == "india" else [])
        if home in text or any(r in text for r in regions) or "anywhere" in loc:
            return home
    return ""


def years_required(text: str) -> int | None:
    """Smallest 'N years' requirement mentioned in the JD (most JDs say '3+ years')."""
    found = []
    for m in YEARS_RE.finditer(text or ""):
        n = int(m.group(1))
        if 0 < n <= 20:
            found.append(n)
    return min(found) if found else None


def title_ok(job: Job, cfg: dict) -> tuple[bool, str]:
    t = " " + _norm(job.title) + " "
    tc = cfg["targeting"]
    if not any(f" {k} " in t or k in t for k in tc["titles_include"]):
        return False, "title not in target list"
    for bad in tc["titles_exclude"]:
        if f" {bad} " in t:
            return False, f"title excluded ({bad})"
    yrs = years_required(job.description)
    if yrs is not None and yrs > tc["max_years_required"]:
        return False, f"asks {yrs}+ years"
    if " senior " in t or " sr " in t:
        if yrs is None or yrs > tc["allow_senior_if_years_le"]:
            return False, "senior title without a <=4y requirement"
    return True, ""


def excluded(job: Job, cfg: dict) -> bool:
    c = _norm(job.company)
    return any(_norm(x) == c or _norm(x) in c.split() for x in cfg["exclusions"]["companies"]) or any(
        d in job.url.lower() for d in cfg["exclusions"]["domains"]
    )


@lru_cache(maxsize=8)
def _sponsor_names(path: str) -> frozenset[str]:
    p = Path(path)
    if not p.exists():
        return frozenset()
    names = set()
    with p.open(encoding="utf-8", errors="ignore") as f:
        for row in csv.reader(f):
            if row:
                names.add(_norm(row[0]).strip())
    return frozenset(names)


def sponsor_ok(job: Job, market_cfg: dict) -> tuple[bool | None, str]:
    """True/False if a register exists and we can check; None if unknown."""
    path = market_cfg.get("sponsor_register")
    if not path:
        return None, ""
    names = _sponsor_names(path)
    if not names:
        return None, "sponsor register file missing"
    c = _norm(job.company).strip()
    hit = any(c == n or n.startswith(c + " ") for n in names)
    return hit, "" if hit else "not on sponsor register"


def salary_ok(job: Job, cfg: dict, market_cfg: dict | None) -> tuple[bool, str]:
    from .config import home_token

    if job.market == home_token(cfg):
        home = cfg["home"]
        if home.get("min_ctc_lpa"):
            m = LPA_RE.search(job.description or "")
            if m and float(m.group(2)) < home["min_ctc_lpa"]:
                return False, f"posted max {m.group(2)} LPA below floor"
        floor = home.get("min_salary")
        if floor and job.salary_max and (not job.salary_currency or job.salary_currency.upper() == floor["currency"]):
            if job.salary_max < floor["annual"]:
                return False, f"posted max {job.salary_max:.0f} below your floor {floor['annual']}"
        return True, ""
    floor = (market_cfg or {}).get("min_salary")
    if floor and job.salary_max and (not job.salary_currency or job.salary_currency.upper() == floor["currency"]):
        if job.salary_max < floor["annual"]:
            return (
                False,
                f"posted max {job.salary_max:.0f} below visa floor {floor['annual']}",
            )
    return True, ""


def visa_text(job: Job, cfg: dict) -> tuple[int, str]:
    text = (job.description or "").lower()
    sig = cfg["international_text_signals"]
    for neg in sig["negative"]:
        if neg in text:
            return -1, f"JD says '{neg}'"
    for pos in sig["positive"]:
        if pos in text:
            return 1, f"JD mentions '{pos}'"
    return 0, ""


def apply_filters(job: Job, cfg: dict) -> tuple[bool, str]:
    from .config import home_token

    if excluded(job, cfg):
        return False, "excluded company"
    job.market = detect_market(job, cfg)
    if not job.market:
        return False, f"location not targeted ({job.location[:40]})"
    ok, why = title_ok(job, cfg)
    if not ok:
        return False, why
    market_cfg = None
    if job.market != home_token(cfg):
        if not cfg["international"]["enabled"]:
            return False, "international disabled"
        market_cfg = next(m for m in cfg["international"]["markets"] if m["country"] == job.market)
        sig, why = visa_text(job, cfg)
        if sig < 0:
            return False, why
        if market_cfg.get("only_if_mentions_sponsorship") and sig <= 0:
            return False, "US role without a sponsorship mention"
        spons, why = sponsor_ok(job, market_cfg)
        if spons is False:
            return False, why
        if job.company_sponsor is False and sig <= 0:
            return False, "company not known to sponsor"
    ok, why = salary_ok(job, cfg, market_cfg)
    if not ok:
        return False, why
    return True, ""
