"""Knowledge-bank checks. The bank (me/bank.yaml) is the only source of CV facts, so it must be
true. check_bank flags structural problems and, given the CV's text, any bullet whose numbers or
names can't be found in it (the usual signs of an invented metric or tool)."""

from __future__ import annotations

import re
from pathlib import Path

_NUM = re.compile(r"\d+(?:[.,]\d+)?%?")
_CAP = re.compile(r"\b[A-Z][A-Za-z0-9.+#-]{1,}\b")
_COMMON = {
    "Built",
    "Designed",
    "Led",
    "Owned",
    "Worked",
    "Delivered",
    "Contributed",
    "Contribute",
    "Part",
    "Researched",
    "Hardened",
    "Managed",
    "Created",
    "Developed",
    "Improved",
    "Reduced",
    "Increased",
    "Implemented",
    "The",
    "A",
    "An",
    "In",
    "On",
    "For",
    "With",
    "And",
    "To",
    "Of",
    "As",
    "At",
    "By",
    "From",
    "My",
    "I",
}


def _norm(t: str) -> str:
    return re.sub(r"\s+", " ", t).lower()


def check_bank(bank: dict, cv_path: Path | None = None) -> list[str]:
    problems = []
    if not bank.get("experience"):
        problems.append("no experience entries")
    cv = _norm(cv_path.read_text(encoding="utf-8", errors="replace")) if cv_path else ""
    for sec in ("experience", "projects"):
        for item in bank.get(sec) or []:
            who = item.get("company") or item.get("name") or "?"
            for b in item.get("bullets") or []:
                text = str(b.get("text", ""))
                if not b.get("tags"):
                    problems.append(f"{who}: bullet has no tags (it will never be matched): {text[:60]}")
                if len(text) > 330:
                    problems.append(f"{who}: bullet longer than 330 characters (hurts the one-page fit): {text[:60]}")
                if not cv:
                    continue
                for n in _NUM.findall(text):
                    if n.lower() not in cv:
                        problems.append(f"{who}: number '{n}' not found in your CV: {text[:60]}")
                for c in _CAP.findall(text):
                    if c not in _COMMON and c.lower() not in cv:
                        problems.append(f"{who}: '{c}' not found in your CV: {text[:60]}")
    return problems
