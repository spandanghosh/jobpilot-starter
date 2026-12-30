"""Pick and order true bullets for a job, optionally reword them to mirror the JD,
then render a one-page PDF. Nothing is ever invented."""

from __future__ import annotations

import io
import json
import logging
import os
import re
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape
from pypdf import PdfReader

from . import lint
from .models import Job
from .packs import load_pack
from .scorer import jd_tags, track_for

log = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parent.parent
ENV = Environment(loader=FileSystemLoader(ROOT / "templates"), autoescape=select_autoescape(["html"]))

# max bullets per role, in profile order; trimmed further until the page fits
START_CAPS = [4, 2, 1, 1]
MIN_CAPS = [3, 2, 0, 0]


def _bullet_score(b: dict, want: dict[str, int]) -> float:
    return b.get("weight", 5) + 4 * sum(min(want.get(t, 0), 3) for t in b["tags"])


def _rank_skills(profile: dict, want: dict[str, int], track: str, pack: dict) -> list[tuple[str, list[str]]]:
    """Skill groups in the pack's order for this angle; within a group, skills the JD mentions first.
    Groups the profile defines but the pack doesn't know are appended, so nothing is silently dropped."""
    order = list(pack["skill_order"].get(track) or pack["skill_order"][pack["default_angle"]])
    labels = pack["skill_labels"]
    text_want = " ".join(want)
    out = []
    for key in order:
        items = profile["skills"].get(key) or []
        if not items:
            continue
        items = sorted(items, key=lambda s: -(s.lower().split()[0] in text_want))
        out.append((labels.get(key, key.replace("_", " ").title()), items))
    known = set(order) | set(pack["skill_order"].get(pack["default_angle"], []))
    for key, items in profile["skills"].items():
        if key not in known and key not in {k for o in pack["skill_order"].values() for k in o} and items:
            out.append((labels.get(key, key.replace("_", " ").title()), list(items)))
    return out


# ---------------- optional LLM rewording, with a fact guard ----------------
_NUM_RE = re.compile(r"\d+(?:\.\d+)?")
_CAP_RE = re.compile(r"\b[A-Z][A-Za-z0-9.+#-]{1,}\b")


def _safe(original: str, rewritten: str, allowed_terms: set[str]) -> bool:
    if set(_NUM_RE.findall(rewritten)) - set(_NUM_RE.findall(original)):
        return False  # new numbers = invented metrics
    orig_caps = set(_CAP_RE.findall(original))
    for tok in _CAP_RE.findall(rewritten):
        if tok not in orig_caps and tok.lower() not in allowed_terms and not rewritten.startswith(tok):
            return False  # new proper noun / tool name
    return bool(lint.problems(rewritten)) is False and len(rewritten) <= len(original) * 1.15


def llm_reword(bullets: list[str], job: Job, cfg: dict, allowed_terms: set[str]) -> list[str]:
    if not os.environ.get(cfg["llm"]["enabled_if_env"]):
        return bullets
    try:
        import anthropic
    except ImportError:
        return bullets
    client = anthropic.Anthropic()
    prompt = (
        "Reword each CV bullet so it uses the job description's vocabulary where the meaning is "
        "identical. Rules: keep every fact, add no facts, no new numbers, no new tools or company "
        "names, no em dashes, no buzzwords, same length or shorter, past or present tense as given. "
        "Return a JSON list of strings, same order and count.\n\n"
        f"JOB TITLE: {job.title}\nJOB DESCRIPTION (excerpt):\n{job.description[:3500]}\n\n"
        f"BULLETS:\n{json.dumps(bullets, ensure_ascii=False)}"
    )
    try:
        msg = client.messages.create(
            model=cfg["llm"]["model"],
            max_tokens=1500,
            messages=[{"role": "user", "content": prompt}],
        )
        text = msg.content[0].text
        new = json.loads(text[text.find("[") : text.rfind("]") + 1])
    except Exception as e:  # noqa: BLE001
        log.warning("LLM reword skipped: %s", e)
        return bullets
    if len(new) != len(bullets):
        return bullets
    return [n if isinstance(n, str) and _safe(o, n, allowed_terms) else o for o, n in zip(bullets, new, strict=True)]


# ---------------- render ----------------
def _html(profile, headline, summary, roles, projects, skills, fs):
    return ENV.get_template("cv.html.j2").render(
        p=profile,
        headline=headline,
        summary=summary,
        roles=roles,
        projects=projects,
        skills=skills,
        fs=fs,
    )


def _pages(pdf_bytes: bytes) -> int:
    return len(PdfReader(io.BytesIO(pdf_bytes)).pages)


class RenderUnavailable(Exception):
    """Chromium could not start (not installed, missing system libs). Pipeline falls back."""


class CVTooLong(Exception):
    """Even the leanest selection overflows one page. Pipeline marks the job for review."""


class Renderer:
    """Keeps one headless Chromium open for a whole batch; restarts it once if it crashes."""

    def __enter__(self):
        try:
            from playwright.sync_api import sync_playwright

            self._pw = sync_playwright().start()
            self._launch()
        except Exception as e:  # noqa: BLE001
            raise RenderUnavailable(f"{type(e).__name__}: {str(e)[:160]}") from e
        return self

    def _launch(self):
        self._browser = self._pw.chromium.launch()
        self._page = self._browser.new_page()

    def pdf(self, html: str) -> bytes:
        try:
            return self._render(html)
        except Exception:  # noqa: BLE001  browser crashed mid-batch: relaunch once, then give up
            try:
                self._browser.close()
            except Exception:  # noqa: BLE001
                log.debug("browser close after crash failed")
            self._launch()
            return self._render(html)

    def _render(self, html: str) -> bytes:
        self._page.set_content(html, wait_until="load")
        return self._page.pdf(format="A4", print_background=True, prefer_css_page_size=True)

    def __exit__(self, *exc):
        for closer in (self._browser.close, self._pw.stop):
            try:
                closer()
            except Exception:  # noqa: BLE001
                log.debug("renderer shutdown step failed")


def build_cv(job: Job, profile: dict, cfg: dict, renderer: Renderer, out_dir: Path, pack: dict | None = None) -> dict:
    pack = pack or load_pack()
    track = track_for(job, pack)
    want = jd_tags(job.title + "\n" + job.description, pack)
    allowed = {w.lower() for vals in profile["skills"].values() for s in vals for w in s.split()}
    allowed |= {e["company"].split()[0].lower() for e in profile["experience"]}

    ranked = []
    for item in profile["experience"]:
        bl = sorted(item["bullets"], key=lambda b: -_bullet_score(b, want))
        ranked.append((item, bl))
    proj = profile.get("projects", [])
    proj_rel = [p for p in proj if any(_bullet_score(b, want) > b.get("weight", 5) for b in p["bullets"])] or proj

    n = len(ranked)
    caps = (list(START_CAPS) + [1] * n)[:n]
    mins = (list(MIN_CAPS) + [0] * n)[:n]
    show_projects = True
    reworded_cache: dict[str, str] = {}

    def assemble():
        roles = []
        for (item, bl), cap in zip(ranked, caps, strict=True):
            if cap <= 0:
                continue
            chosen = bl[:cap]
            texts = [lint.clean(" ".join(b["text"].split())) for b in chosen]
            roles.append(
                {
                    **{k: item.get(k, "") for k in ("company", "title", "location", "dates")},
                    "bullets": texts,
                }
            )
        projects = []
        if show_projects:
            for p in proj_rel[:1]:
                projects.append(
                    {
                        "name": p["name"],
                        "subtitle": p.get("subtitle", ""),
                        "bullets": [lint.clean(" ".join(b["text"].split())) for b in p["bullets"][:1]],
                    }
                )
        return roles, projects

    roles, projects = assemble()
    # one LLM pass over the most important bullets (cached so trimming doesn't re-call)
    top = [b for r in roles[:2] for b in r["bullets"]][: cfg["llm"]["max_bullets_rewritten"]]
    for o, n in zip(top, llm_reword(top, job, cfg, allowed), strict=True):
        reworded_cache[o] = n

    fs = 10.0
    fitted = False
    for _ in range(14):
        roles, projects = assemble()
        for r in roles + projects:
            r["bullets"] = [reworded_cache.get(b, b) for b in r["bullets"]]
        html = _html(
            profile,
            profile["headline_by_track"][track],
            lint.clean(profile["summary_by_track"][track].strip()),
            roles,
            projects,
            _rank_skills(profile, want, track, pack),
            fs,
        )
        pdf = renderer.pdf(html)
        if _pages(pdf) == 1:
            fitted = True
            break
        # shrink order: low-value roles first, then bullets, then projects, then font a little
        for i in range(len(caps) - 1, -1, -1):
            if caps[i] > mins[i]:
                caps[i] -= 1
                break
        else:
            if show_projects and len(proj_rel) and fs <= 9.6:
                show_projects = False
            elif fs > 9.4:
                fs -= 0.3
            else:
                raise CVTooLong("cannot fit on one page; shorten bullets in master_profile.yaml")

    if not fitted:
        raise CVTooLong("still over one page after all trimming steps")
    issues = sorted({p for r in roles + projects for b in r["bullets"] for p in lint.problems(b)})
    safe_company = re.sub(r"[^A-Za-z0-9]+", "_", job.company).strip("_")
    safe_title = re.sub(r"[^A-Za-z0-9]+", "_", job.title).strip("_")[:40]
    out_dir.mkdir(parents=True, exist_ok=True)
    safe_name = re.sub(r"[^A-Za-z0-9]+", "_", profile["name"]).strip("_")
    path = out_dir / f"{safe_name}_CV_{safe_company}_{safe_title}.pdf"
    path.write_bytes(pdf)
    (out_dir / (path.stem + ".html")).write_text(html, encoding="utf-8")
    return {
        "path": str(path),
        "track": track,
        "pages": 1,
        "lint": issues,
        "bullets": [b for r in roles + projects for b in r["bullets"]],
        "html": html,
    }
