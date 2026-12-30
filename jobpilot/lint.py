"""House-style checks for anything that goes out under your name."""

from __future__ import annotations

import re

BANNED = [
    "spearheaded",
    "leveraged",
    "leveraging",
    "synergy",
    "synergies",
    "passionate",
    "results-driven",
    "results driven",
    "go-getter",
    "dynamic professional",
    "delve",
    "cutting-edge",
    "cutting edge",
    "seamless",
    "seamlessly",
    "robust and scalable",
    "in today's fast-paced",
    "fast-paced world",
    "i am writing to express",
    "hard-working",
    "team player",
    "detail-oriented",
    "thrilled",
    "game-changer",
    "game changer",
    "revolutionize",
    "unlock",
    "elevate",
    "tapestry",
    "testament",
]
DASHES = {"\u2014": ", ", "\u2013": "-"}  # em dash -> comma, en dash -> hyphen
GRAD_RE = re.compile(r"\b(?:class of|graduat\w*|batch)\s*(?:of\s*)?(?:19|20)\d{2}\b", re.I)


def clean(text: str) -> str:
    for d, rep in DASHES.items():
        text = text.replace(" " + d + " ", rep).replace(d, rep)
    return re.sub(r"[ \t]{2,}", " ", text)


def problems(text: str) -> list[str]:
    issues = []
    low = text.lower()
    for d in DASHES:
        if d in text:
            issues.append("contains em/en dash")
    for b in BANNED:
        if re.search(r"\b" + re.escape(b) + r"\b", low):
            issues.append(f"banned phrase: {b}")
    if GRAD_RE.search(text):
        issues.append("mentions graduation year")
    return issues
