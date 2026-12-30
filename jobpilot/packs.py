"""Profession packs: the vocabulary and scoring rules for one kind of work (packs/<name>.yaml).

The engine has no built-in profession. A pack says which JD phrases map to which skill tags,
which requirements count against a profile, which titles and domains get a boost, how CVs are
angled, and how skills are grouped. Profiles choose a pack by name; `software` is the default.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
PACK_DIR = ROOT / "packs"
REQUIRED = ("synonyms", "angles", "default_angle", "skill_labels", "skill_order")


class PackError(Exception):
    pass


@lru_cache(maxsize=16)
def load_pack(name: str = "software", pack_dir: str | None = None) -> dict:
    base = Path(pack_dir) if pack_dir else PACK_DIR
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", name or ""):
        raise PackError(f"invalid pack name {name!r}")
    path = base / f"{name}.yaml"
    if not path.exists():
        available = ", ".join(sorted(p.stem for p in base.glob("*.yaml"))) or "none"
        raise PackError(f"pack '{name}' not found (available: {available})")
    try:
        p = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as e:
        raise PackError(f"pack '{name}' is not valid YAML: {e}") from e
    missing = [k for k in REQUIRED if k not in p]
    if missing:
        raise PackError(f"pack '{name}' is missing: {', '.join(missing)}")
    p.setdefault("off_profile", {})
    p.setdefault("off_domain", [])
    p.setdefault("off_domain_penalty", 18)
    p.setdefault("title_boosts", [])
    p.setdefault("senior_pattern", r"\b(senior|sr\.?)\b")
    p.setdefault("senior_penalty", 4)
    p.setdefault("domain_boosts", [])
    p.setdefault("outreach_roles", ["hiring manager", "recruiter", "talent acquisition"])
    if p["default_angle"] not in p["skill_order"]:
        raise PackError(f"pack '{name}': default_angle must have a skill_order entry")
    for angle in p["angles"]:
        if angle not in p["skill_order"]:
            raise PackError(f"pack '{name}': angle '{angle}' needs a skill_order entry")
    p["_title_res"] = [(re.compile(b["pattern"]), b["points"], b.get("reason", "")) for b in p["title_boosts"]]
    p["_senior_re"] = re.compile(p["senior_pattern"])
    return p


def available_packs(pack_dir: str | None = None) -> list[str]:
    base = Path(pack_dir) if pack_dir else PACK_DIR
    return sorted(p.stem for p in base.glob("*.yaml"))
