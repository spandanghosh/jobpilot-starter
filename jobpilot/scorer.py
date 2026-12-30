"""Fit score 0-100: how well the JD matches skills that are actually in the bullet bank."""

from __future__ import annotations

import re

from .models import Job
from .packs import load_pack


def jd_tags(text: str, pack: dict | None = None) -> dict[str, int]:
    pack = pack or load_pack()
    t = (text or "").lower()
    counts: dict[str, int] = {}
    for phrase, tag in pack["synonyms"].items():
        n = len(re.findall(r"\b" + re.escape(phrase), t))
        if n:
            counts[tag] = counts.get(tag, 0) + n
    return counts


def track_for(job: Job, pack: dict | None = None) -> str:
    """The CV angle for this job (e.g. genai vs backend), from the pack's trigger terms."""
    pack = pack or load_pack()
    t = (job.title + " " + job.description[:600]).lower()
    for angle, terms in pack["angles"].items():
        if any(k in t for k in terms):
            return angle
    return pack["default_angle"]


def profile_tags(profile: dict) -> set[str]:
    tags = set()
    for sec in ("experience", "projects"):
        for item in profile.get(sec, []):
            for b in item["bullets"]:
                tags.update(b["tags"])
    return tags


def off_profile_tags(text: str, pack: dict | None = None) -> dict[str, int]:
    pack = pack or load_pack()
    t = " " + (text or "").lower() + " "
    out: dict[str, int] = {}
    for phrase, tag in pack["off_profile"].items():
        n = t.count(phrase)
        if n:
            out[tag] = out.get(tag, 0) + n
    return out


def score(job: Job, profile: dict, cfg: dict, pack: dict | None = None) -> float:
    """0-100. Roughly: 45 coverage + 20 breadth + title/domain/market adjustments from the pack.
    Typical strong fit 75-90, decent 55-75, weak below 55 (filtered)."""
    from .filters import years_required

    pack = pack or load_pack()
    have = profile_tags(profile)
    text = job.title + "\n" + job.description
    want = jd_tags(text, pack)
    off = off_profile_tags(text, pack)
    reasons = []
    matched_w = sum(min(c, 3) for tag, c in want.items() if tag in have)
    total_w = sum(min(c, 3) for c in want.values()) + sum(min(c, 3) for c in off.values())
    coverage = matched_w / total_w if total_w else 0.3
    distinct = [t for t in want if t in have]
    breadth = min(1.0, len(distinct) / 6)
    s = 45 * coverage + 20 * breadth
    hits = sorted(distinct, key=lambda t: -want[t])[:6]
    if hits:
        reasons.append("matches: " + ", ".join(hits))
    if off:
        reasons.append("outside profile: " + ", ".join(sorted(off)[:4]))
    title = job.title.lower()
    for rx, points, reason in pack["_title_res"]:  # first matching title rule wins
        if rx.search(title):
            s += points
            if reason:
                reasons.append(reason)
            break
    if pack["_senior_re"].search(title):
        s -= pack["senior_penalty"]
    for boost in pack["domain_boosts"]:
        if any(k in want for k in boost["tags"]):
            s += boost["points"]
            if boost.get("reason"):
                reasons.append(boost["reason"])
    low = job.description.lower()
    if any(d in low or d in title for d in pack["off_domain"]):
        s -= pack["off_domain_penalty"]  # needs domain expertise the profile does not claim
        reasons.append("off-domain")
    from .config import home_token

    if job.market and job.market != home_token(cfg):
        prio = next((m["priority"] for m in cfg["international"]["markets"] if m["country"] == job.market), 9)
        s += 6 - prio  # priority 1 = +5 ... priority 9 = -3
        if job.company_sponsor:
            s += 2
            reasons.append("known sponsor")
    yrs = years_required(job.description)
    if yrs is not None and yrs <= 3:
        s += 4
        reasons.append(f"asks {yrs}y")
    job.score = round(max(0.0, min(s, 100.0)), 1)
    job.score_reasons = reasons
    return job.score


def assign_tier(job: Job) -> str:
    """A = simple ATS form the bot can fill; B = needs your click (Workday, LinkedIn, Naukri...);
    C = top fit (80+) that should get a referral ask / cold email before or alongside applying."""
    if job.score >= 80:
        job.tier = "C"
    elif job.ats in ("greenhouse", "lever", "ashby"):
        job.tier = "A"
    else:
        job.tier = "B"
    return job.tier
