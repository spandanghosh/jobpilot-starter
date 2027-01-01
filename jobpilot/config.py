"""Load and validate config + profile. Missing optional keys fall back to safe defaults
(and are reported); missing essentials raise ConfigError with a message that says what to fix."""

from __future__ import annotations

import copy
import logging
from pathlib import Path

import yaml

log = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parent.parent


class ConfigError(Exception):
    """Configuration is unusable. The message says which key/file to fix."""


DEFAULTS: dict = {
    "daily_application_cap": 25,
    "apply": {
        "auto_submit": False,
        "auto_acknowledge": False,
        "headless": True,
        "screenshot_dir": "out/screenshots",
        "stop_on_captcha": True,
    },
    "identity": {},
    "answers": {},
    "targeting": {
        "min_score": 55,
        "titles_include": ["software engineer", "ai engineer"],
        "titles_exclude": ["staff", "principal", "director", "manager", "intern"],
        "max_years_required": 4,
        "allow_senior_if_years_le": 4,
    },
    "home": {"country": "India", "cities": ["bengaluru", "bangalore", "remote"], "min_ctc_lpa": 0, "min_salary": None},
    "exclusions": {"companies": [], "domains": []},
    "international": {"enabled": False, "markets": []},
    "international_text_signals": {"positive": [], "negative": []},
    "outreach": {
        "per_night_max": 5,
        "hunter_api_key_env": "HUNTER_API_KEY",  # pragma: allowlist secret (env var name)
        "sender_name": "",
        "no_email_companies": ["Celonis"],
        "company_domains": {},
    },
    "llm": {"enabled_if_env": "ANTHROPIC_API_KEY", "model": "claude-sonnet-5-5", "max_bullets_rewritten": 6},
    "paths": {
        "db": "data/jobpilot.sqlite",
        "out": "out",
        "companies": "data/target_companies.yaml",
        "inbox": "data/inbox.jsonl",
    },
}


def merge(a: dict, b: dict | None) -> dict:
    """Deep merge: values in b win; nested dicts merge; lists replace."""
    out = copy.deepcopy(a)
    for k, v in (b or {}).items():
        out[k] = merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def _read_yaml(path: Path, required: bool) -> dict:
    if not path.exists():
        if required:
            raise ConfigError(f"missing file: {path}")
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as e:
        raise ConfigError(f"{path.name} is not valid YAML: {e}") from e
    if not isinstance(data, dict):
        raise ConfigError(f"{path.name} must be a mapping at the top level")
    return data


def normalise_home(cfg: dict, *layers: dict) -> dict:
    """`india:` (older configs) is read as the home market; `home:` wins if both exist.
    cfg['india'] stays as an alias so older code paths keep working."""
    for layer in layers:
        if isinstance((layer or {}).get("india"), dict) and "home" not in (layer or {}):
            cfg["home"] = merge(cfg["home"], {"country": "India", **layer["india"]})
    cfg["home"].setdefault("country", "India")
    cfg["india"] = cfg["home"]
    return cfg


def home_token(cfg: dict) -> str:
    """The market label used for jobs in the user's home country (e.g. 'india', 'ireland')."""
    return str((cfg.get("home") or {}).get("country", "India")).strip().lower()


def _validate_config(cfg: dict) -> list[str]:
    warnings = []
    cap = cfg.get("daily_application_cap")
    if not isinstance(cap, int) or cap < 0:
        raise ConfigError("daily_application_cap must be a non-negative integer")
    if not isinstance(cfg["targeting"].get("min_score"), (int, float)):
        raise ConfigError("targeting.min_score must be a number")
    for i, m in enumerate(cfg["international"].get("markets") or []):
        if not isinstance(m, dict) or "country" not in m:
            raise ConfigError(f"international.markets[{i}] needs a 'country'")
        m.setdefault("cities", [])
        m.setdefault("priority", 9)
        floor = m.get("min_salary")
        if floor and not {"currency", "annual"} <= set(floor):
            raise ConfigError(f"{m['country']}: min_salary needs currency and annual")
    if not cfg["identity"]:
        warnings.append("identity is empty: forms cannot be filled (set it in config.local.yaml)")
    return warnings


def load_config(root: Path = ROOT) -> dict:
    base = _read_yaml(root / "config.yaml", required=True)
    me = _read_yaml(root / "me" / "identity.yaml", required=False)  # browser-editable, in your private repo
    local = _read_yaml(root / "config.local.yaml", required=False)  # from a secret / local file; wins
    cfg = merge(merge(merge(DEFAULTS, base), me), local)
    # your saved answers add up: the secret's first (it wins on the same question), then the forms'
    both = [q for layer in (local, me, base) for q in ((layer or {}).get("questions") or []) if isinstance(q, dict)]
    if both:
        cfg["questions"] = both
    cfg = normalise_home(cfg, base, me, local)
    cfg["_warnings"] = _validate_config(cfg)
    for k, v in cfg["paths"].items():
        cfg["paths"][k] = str((root / v).resolve())
    cfg["apply"]["screenshot_dir"] = str((root / cfg["apply"]["screenshot_dir"]).resolve())
    for m in cfg["international"]["markets"]:
        if m.get("sponsor_register"):
            m["sponsor_register"] = str((root / m["sponsor_register"]).resolve())
    for w in cfg["_warnings"]:
        log.warning("config: %s", w)
    return cfg


def _normalise_bullets(section: list, where: str) -> None:
    for item in section:
        if not isinstance(item, dict) or not isinstance(item.get("bullets"), list):
            raise ConfigError(f"profile {where}: each entry needs a 'bullets' list")
        for b in item["bullets"]:
            if not isinstance(b, dict) or not str(b.get("text", "")).strip():
                raise ConfigError(f"profile {where} ({item.get('company') or item.get('name')}): bullet without text")
            b.setdefault("tags", [])
            b.setdefault("weight", 5)
            b.setdefault("id", b["text"][:24])


def load_profile(root: Path = ROOT) -> dict:
    candidates = [root / "profile" / "master_profile.yaml", root / "me" / "bank.yaml"]
    real = next((c for c in candidates if c.exists()), None)
    path = real or root / "profile" / "master_profile.example.yaml"
    if real is None:
        log.warning("using the EXAMPLE knowledge bank; create me/bank.yaml (or ask Claude: 'import my CV')")
    p = _read_yaml(path, required=True)
    for key in ("name", "contact", "experience", "skills", "education"):
        if key not in p:
            raise ConfigError(f"profile is missing '{key}'")
    for key in ("headline_by_track", "summary_by_track"):
        p.setdefault(key, {})
        for track in ("genai", "backend"):
            p[key].setdefault(track, next(iter(p[key].values()), ""))
    p.setdefault("projects", [])
    p.setdefault("outreach", {})
    _normalise_bullets(p["experience"], "experience")
    _normalise_bullets(p["projects"], "projects")
    if not p["experience"]:
        raise ConfigError("profile needs at least one experience entry")
    return p


PLACEHOLDER_MARKERS = (
    "example.com",
    "example.org",
    "xxxx",
    "your_",
    "your name",
    "currentco",
    "0000000",
    "alex example",
    "your-handle",
)


def identity_ready(cfg: dict) -> tuple[bool, str]:
    ident = cfg.get("identity") or {}
    full = f"{ident.get('first_name', '')} {ident.get('last_name', '')}".strip().lower()
    if full in ("alex example", "your name"):
        return False, "identity is still the example (Alex Example)"
    for key in ("first_name", "last_name", "email", "phone"):
        val = str(ident.get(key, "")).strip().lower()
        if not val or any(m in val for m in PLACEHOLDER_MARKERS):
            return False, f"identity.{key} is missing or a placeholder"
    return True, ""
