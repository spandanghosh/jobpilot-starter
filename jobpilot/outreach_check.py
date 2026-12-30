"""Quality gate for a planned cold email. An email is `ready` only when every check passes; otherwise
its `blockers` say what to fix. `needs_human` is also true for addresses that aren't high confidence
or that came only from Hunter, so a person looks before a draft is used."""

from __future__ import annotations

import re

from . import lint

HIGH_CONFIDENCE = 0.8  # the posting itself or the company's own site
FINDER_SOURCES = frozenset({"hunter", "snov", "tomba"})  # email-finder APIs (providers.py): always reviewed
MAX_WORDS = 119

# AI-sounding stock phrases. Matched case-insensitively on word boundaries. Keep this list growing.
STOCK_PHRASES = sorted(
    {
        "i hope this email finds you well",
        "i hope this message finds you well",
        "i am excited",
        "i'm excited",
        "i am thrilled",
        "thrilled",
        "passionate",
        "leverage",
        "leveraged",
        "leveraging",
        "delve",
        "synergy",
        "synergies",
        "cutting-edge",
        "cutting edge",
        "game-changer",
        "game changer",
        "dynamic",
        "i am writing to express",
        "i am writing to",
        "esteemed",
        "seamless",
        "seamlessly",
        "robust solutions",
        "unique opportunity",
        "as an ai",
        "as a language model",
        "look no further",
        "rest assured",
        "in today's fast-paced",
        "fast-paced world",
        "results-driven",
        "go-getter",
        "team player",
        "i would be a great fit",
        "perfect fit",
        "tapestry",
        "testament",
        "revolutionize",
        "unlock",
        "elevate",
    }
    | set(lint.BANNED)
)
_NUM = re.compile(r"\d+(?:[.,]\d+)?")


def _norm(t: str) -> str:
    return re.sub(r"\s+", " ", (t or "").replace("\u2019", "'")).strip().lower()


def stock_phrases(text: str) -> list[str]:
    low = _norm(text)
    hits = [p for p in STOCK_PHRASES if re.search(r"(?<![\w-])" + re.escape(p) + r"(?![\w-])", low)]
    if text.count("\u2014") > 1:
        hits.append("em-dash chain")
    return sorted(hits)


def _bank_facts(profile: dict) -> tuple[list[str], set[str]]:
    """Normalised claim fragments the bank supports, and every number written in the bank."""
    frags, nums = [], set()
    for sec in ("experience", "projects"):
        for item in profile.get(sec) or []:
            for f in (item.get("title"), item.get("company"), item.get("name")):
                if f:
                    frags.append(_norm(lint.clean(str(f))))
            for b in item.get("bullets") or []:
                t = lint.clean(" ".join(str(b.get("text", "")).split())).rstrip(".")
                frags.append(_norm(t))
                nums.update(_NUM.findall(t))
            nums.update(_NUM.findall(" ".join(str(item.get(k, "")) for k in ("title", "company", "name", "dates"))))
    return sorted(set(frags), key=len, reverse=True), nums


# connective words the email adds around bank facts; anything else left over is an unsupported claim
_GLUE = {"i'm", "a", "an", "at", "there", "i", "before", "that", "and"}


def unsupported_claims(body: str, profile: dict) -> list[str]:
    """Words in the claims paragraphs (between greeting + intro and ask + sign-off) that no bank fact
    supports, and numbers there that the bank, job title or URL doesn't contain."""
    paras = [p for p in body.split("\n\n") if p.strip()]
    if len(paras) < 5:
        return ["unexpected layout: greeting, intro, claims, ask and sign-off paragraphs expected"]
    middle = paras[2:-2]
    claims = _norm(" ".join(middle))
    frags, nums = _bank_facts(profile)
    rest = claims
    for f in frags:
        if f:
            rest = rest.replace(f, " ")
    left = [w for w in re.findall(r"[a-z0-9'+#.-]+", rest) if w.strip(".,") and w.strip(".,") not in _GLUE]
    problems = [f"claim not in CV bank: {' '.join(left)[:80]}"] if left else []
    allowed_text = " ".join(paras[:2] + paras[-2:])  # greeting, intro (job title, url), ask, sign-off
    extra = {n for n in _NUM.findall(claims) if n not in nums and n not in allowed_text}
    if extra:
        problems.append(f"numbers not in CV bank: {', '.join(sorted(extra))}")
    return problems


def check(item: dict, profile: dict) -> dict:
    """Adds ready / blockers / needs_human to an outreach item and returns it."""
    body, blockers = item.get("body") or "", []
    blockers += [f"stock phrase: {p}" for p in stock_phrases(body + "\n" + (item.get("subject") or ""))]
    n = len(body.split())
    if n > MAX_WORDS:
        blockers.append(f"body is {n} words (max {MAX_WORDS})")
    if not item.get("title") or item["title"] not in body:
        blockers.append("body does not name the job title")
    if not item.get("company") or item["company"] not in body:
        blockers.append("body does not name the company")
    name = (profile.get("name") or "").strip()
    linkedin = ((profile.get("contact") or {}).get("linkedin") or "").strip()
    tail = [ln.strip() for ln in body.strip().splitlines()[-2:]]
    if not name or not linkedin or tail != [name, linkedin]:
        blockers.append("body must end with your name and LinkedIn")
    blockers += unsupported_claims(body, profile)
    if not item.get("cv_url"):
        blockers.append("no CV link (tailored CV not uploaded)")
    if not str(item.get("cv_asset_name") or "").lower().endswith(".pdf"):
        blockers.append("CV attachment is not a PDF")
    if not item.get("to"):
        blockers.append("no recipient")
    conf = float(item.get("confidence") or 0)
    item["ready"] = not blockers
    item["blockers"] = blockers
    item["needs_human"] = (
        bool(blockers)
        or conf < HIGH_CONFIDENCE
        or item.get("to_source") in FINDER_SOURCES
        or bool(item.get("to_needs_human"))
    )
    return item
