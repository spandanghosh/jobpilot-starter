#!/usr/bin/env python3
"""Leak gate for the shareable template: fail if any of the owner's personal details appear in a tree.

Terms come from the owner's own personal files (never printed): names, emails, phone digits,
employers, schools, LinkedIn/GitHub handles. usage: leak_check.py <exported-dir> [<source-repo>]
Exit 1 and list file:line (term masked) when anything is found.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import yaml

PERSONAL = ["me/identity.yaml", "config.local.yaml", "profile/master_profile.yaml", "me/bank.yaml"]
SKIP_SUFFIX = {".png", ".jpg", ".pdf", ".ico", ".gz", ".zip"}


def _strings(node, out: list) -> None:
    if isinstance(node, dict):
        for v in node.values():
            _strings(v, out)
    elif isinstance(node, list):
        for v in node:
            _strings(v, out)
    elif isinstance(node, (str, int)) and not isinstance(node, bool):
        out.append(str(node))


def terms(src: Path) -> set[str]:
    found: set[str] = set()
    for rel in PERSONAL + [str(p.relative_to(src)) for p in (src / "me" / "profiles").glob("*.md")]:
        p = src / rel
        if not p.exists():
            continue
        text = p.read_text(encoding="utf-8", errors="ignore")
        data = []
        try:
            for doc in yaml.safe_load_all(text.split("\n---", 2)[0] if rel.endswith(".md") else text):
                _strings(doc, data)
        except yaml.YAMLError:
            data = [text]
        ident = yaml.safe_load((src / "me/identity.yaml").read_text()) if (src / "me/identity.yaml").exists() else {}
        for s in data:
            s = s.strip()
            for e in re.findall(r"[\w.+-]+@[\w-]+\.[\w.]+", s):
                found.add(e.lower())
            digits = re.sub(r"\D", "", s)
            if len(digits) >= 10 and re.fullmatch(r"[+\d\s()-]{10,}", s):
                found.add(digits[-10:])
            for h in re.findall(r"(?:linkedin\.com/in/|github\.com/)([\w-]{3,})", s, re.I):
                found.add(h.lower())
        _ = ident
    # names, employers, schools from the CV bank / config identity
    for rel in ("profile/master_profile.yaml", "me/bank.yaml", "config.local.yaml"):
        p = src / rel
        if not p.exists():
            continue
        d = yaml.safe_load(p.read_text()) or {}
        ident = d.get("identity") or d.get("contact") or {}
        for k in ("name", "first_name", "last_name", "full_name"):
            v = str(ident.get(k) or d.get(k) or "").strip()
            for part in v.split():
                if len(part) >= 4:
                    found.add(part.lower())
        for e in d.get("experience") or []:
            c = str(e.get("company") or "").split("(")[0].strip()
            if len(c) >= 3:
                found.add(c.lower())
        for e in d.get("education") or []:
            c = str(e.get("school") or e.get("institution") or "").split(",")[0].strip()
            if len(c) >= 3:
                found.add(c.lower())
    # the shipped placeholders (examples/) are not personal: a fresh copy's me/ starts as them
    sample = " ".join(p.read_text(encoding="utf-8", errors="ignore") for p in (src / "examples").rglob("*") if p.is_file())
    sample_l, sample_d = sample.lower(), re.sub(r"\D", "", sample)
    found = {t for t in found if not (t.lower() in sample_l or (t.isdigit() and t in sample_d))}
    return {t for t in found if len(t) >= 3}


def scan(tree: Path, words: set[str]) -> list[str]:
    hits = []
    pats = [(w, re.compile(rf"(?<![\w]){re.escape(w)}(?![\w])", re.I)) for w in words]
    for f in tree.rglob("*"):
        if not f.is_file() or ".git" in f.parts or f.suffix.lower() in SKIP_SUFFIX:
            continue
        text = f.read_text(encoding="utf-8", errors="ignore")
        digits_text = re.sub(r"\D", "", text)
        for n, line in enumerate(text.splitlines(), 1):
            for w, pat in pats:
                if pat.search(line):
                    hits.append(f"{f.relative_to(tree)}:{n}: personal term {w[:2]}***")
        for w in words:
            if w.isdigit() and w in digits_text:
                hits.append(f"{f.relative_to(tree)}: phone number digits")
    return hits


def main() -> int:
    tree = Path(sys.argv[1])
    src = Path(sys.argv[2]) if len(sys.argv) > 2 else Path(__file__).resolve().parents[1]
    words = terms(src)
    if not words:
        print("leak check: no personal files found to derive terms from (nothing to compare)")
        return 0
    hits = scan(tree, words)
    if hits:
        print("LEAK CHECK FAILED: personal details found:\n  " + "\n  ".join(hits[:50]))
        return 1
    print(f"leak check passed ({len(words)} personal terms checked)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
