"""Job-search profiles: one Markdown file per search, in me/profiles/<name>.md.

    ---
    name: ai-engineer-india
    active: true
    pack: software              # packs/<pack>.yaml: vocabulary + scoring rules
    daily_cap: 15               # this profile's share of the global daily cap
    auto_submit: false          # true = Greenhouse/Lever/Ashby forms submit by themselves
    titles_include: [ai engineer, software engineer]
    titles_exclude: [staff, principal, manager]
    max_years_required: 4
    home: {country: India, cities: [bengaluru, remote], min_ctc_lpa: 25}
    markets: [{country: Germany, priority: 1, cities: [berlin], min_salary: {currency: EUR, annual: 48109}}]
    signals: {positive: [visa sponsorship], negative: [no sponsorship]}
    exclusions: {companies: [my current employer]}
    companies: data/target_companies.yaml
    ---
    Free text: what you want and why. Kept with the profile for you and for Claude.

Every key is optional except `name` (defaults to the file name). Unknown keys are reported, not
silently ignored, so a typo like `titles_inclde` doesn't quietly do nothing.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .config import ConfigError, merge, normalise_home
from .packs import PackError, load_pack

log = logging.getLogger(__name__)

KNOWN_KEYS = {
    "name",
    "active",
    "pack",
    "daily_cap",
    "auto_submit",
    "min_score",
    "titles_include",
    "titles_exclude",
    "max_years_required",
    "allow_senior_if_years_le",
    "home",
    "markets",
    "signals",
    "exclusions",
    "companies",
    "description",
}
_FRONT = re.compile(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", re.S)


@dataclass
class Profile:
    name: str
    path: str
    cfg: dict  # full engine config with this profile's settings applied
    pack: dict
    notes: str = ""
    daily_cap: int = 0
    active: bool = True
    warnings: list[str] = field(default_factory=list)


def parse_markdown(text: str) -> tuple[dict, str]:
    m = _FRONT.match(text.lstrip("\ufeff"))
    if not m:
        raise ConfigError("profile must start with a '---' YAML header and end it with '---'")
    try:
        meta = yaml.safe_load(m.group(1)) or {}
    except yaml.YAMLError as e:
        raise ConfigError(f"profile header is not valid YAML: {e}") from e
    if not isinstance(meta, dict):
        raise ConfigError("profile header must be key: value pairs")
    return meta, m.group(2).strip()


def _overlay(meta: dict) -> dict:
    """Translate profile keys into the engine's config shape."""
    o: dict = {"targeting": {}}
    for k in ("titles_include", "titles_exclude", "max_years_required", "allow_senior_if_years_le", "min_score"):
        if k in meta:
            o["targeting"][k] = meta[k]
    if "home" in meta:
        o["home"] = meta["home"]
    if "markets" in meta:
        o["international"] = {"enabled": bool(meta["markets"]), "markets": meta["markets"] or []}
    if "signals" in meta:
        o["international_text_signals"] = meta["signals"]
    if "exclusions" in meta:
        o["exclusions"] = meta["exclusions"]
    if meta.get("auto_submit") is False:  # a profile may turn auto-submit OFF, never on (that's global)
        o["apply"] = {"auto_submit": False}
    if "companies" in meta:
        o["paths"] = {"companies": meta["companies"]}
    return o


def load_profile_file(path: Path, base_cfg: dict, root: Path) -> Profile:
    meta, notes = parse_markdown(path.read_text(encoding="utf-8"))
    warnings = [f"unknown key '{k}' (ignored)" for k in meta if k not in KNOWN_KEYS]
    name = str(meta.get("name") or path.stem)
    if name == "default":
        raise ConfigError(f"{path.name}: 'default' is reserved, pick another name")
    if meta.get("auto_submit") is True:
        warnings.append("auto_submit: true in a profile is ignored; turn it on in me/identity.yaml")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,60}", name):
        raise ConfigError(f"{path.name}: name must be letters, digits, '.', '_' or '-'")
    overlay = _overlay(meta)
    # exclusions add to the global ones instead of replacing them
    if "exclusions" in overlay:
        g = base_cfg.get("exclusions", {})
        overlay["exclusions"] = {
            "companies": list(g.get("companies", [])) + list(overlay["exclusions"].get("companies") or []),
            "domains": list(g.get("domains", [])) + list(overlay["exclusions"].get("domains") or []),
        }
    cfg = merge(base_cfg, overlay)
    cfg = normalise_home(cfg, overlay)
    if "paths" in overlay:
        cfg["paths"]["companies"] = str((root / overlay["paths"]["companies"]).resolve())
    for m in cfg["international"].get("markets") or []:
        if not isinstance(m, dict) or "country" not in m:
            raise ConfigError(f"{path.name}: every market needs a 'country'")
        m.setdefault("cities", [])
        m.setdefault("priority", 9)
        if m.get("sponsor_register") and not Path(m["sponsor_register"]).is_absolute():
            m["sponsor_register"] = str((root / m["sponsor_register"]).resolve())
    try:
        pack = load_pack(str(meta.get("pack", "software")))
    except PackError as e:
        raise ConfigError(f"{path.name}: {e}") from e
    cap = meta.get("daily_cap", base_cfg["daily_application_cap"])
    if not isinstance(cap, int) or cap < 0:
        raise ConfigError(f"{path.name}: daily_cap must be a non-negative integer")
    if not cfg["targeting"].get("titles_include"):
        warnings.append("titles_include is empty: no job titles will match")
    return Profile(
        name=name,
        path=str(path),
        cfg=cfg,
        pack=pack,
        notes=notes,
        daily_cap=min(cap, base_cfg["daily_application_cap"]),
        active=bool(meta.get("active", True)),
        warnings=warnings,
    )


def load_profiles(
    base_cfg: dict, root: Path, only: str | None = None, errors: list[str] | None = None
) -> list[Profile]:
    """Active profiles from me/profiles/*.md. Without any profile files, one 'default' profile is
    built from config.yaml / config.local.yaml, so older setups keep working unchanged."""
    pdir = root / "me" / "profiles"
    files = sorted(pdir.glob("*.md")) if pdir.is_dir() else []
    files = [f for f in files if not f.name.startswith(("_", "."))]
    if not files:
        return [
            Profile(
                name="default",
                path="config.yaml",
                cfg=base_cfg,
                pack=load_pack("software"),
                daily_cap=base_cfg["daily_application_cap"],
            )
        ]
    profiles, names = [], set()
    for f in files:
        try:
            p = load_profile_file(f, base_cfg, root)
        except ConfigError as e:  # one broken file must not stop the other searches
            if errors is None:
                raise
            errors.append(f"{f.name}: {e}")
            log.error("profile %s skipped: %s", f.name, e)
            continue
        if p.name in names:
            raise ConfigError(f"two profiles are named '{p.name}'")
        names.add(p.name)
        for w in p.warnings:
            log.warning("profile %s: %s", p.name, w)
        if only and p.name != only:
            continue
        if p.active or only:
            profiles.append(p)
    if only and not profiles:
        raise ConfigError(f"no profile named '{only}' (have: {', '.join(sorted(names))})")
    if files and not profiles and not only and errors:
        raise ConfigError("no valid profile: " + "; ".join(errors))
    return profiles
