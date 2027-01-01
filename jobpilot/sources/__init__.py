"""Job sources. Each board fetcher returns list[Job] from a public, unauthenticated job-board
API. Failure isolation: a broken board is reported and skipped; a malformed posting is skipped
without losing the rest of that board; a bad inbox line is skipped with a warning."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Callable

from ..http import FetchError, get_json
from ..models import Job, html_to_text

log = logging.getLogger(__name__)


def _parse_each(items, parse: Callable[[dict], Job], board: str, bad: list) -> list[Job]:
    out = []
    for raw in items or []:
        try:
            job = parse(raw)
        except Exception as e:  # noqa: BLE001  one malformed posting must not drop the board
            bad.append(f"{board}: skipped malformed posting ({type(e).__name__})")
            continue
        if job.url and job.title:
            out.append(job)
    return out


def greenhouse(company: dict, bad: list | None = None, fetch=get_json) -> list[Job]:
    data = fetch(f"https://boards-api.greenhouse.io/v1/boards/{company['slug']}/jobs", params={"content": "true"})

    def parse(j):
        return Job(
            company=company["name"],
            title=j.get("title", ""),
            url=j.get("absolute_url", ""),
            location=(j.get("location") or {}).get("name", ""),
            description=html_to_text(j.get("content", "")),
            source="greenhouse",
            ats="greenhouse",
            posted_at=j.get("updated_at", ""),
            company_sponsor=company.get("sponsor"),
        )

    return _parse_each((data or {}).get("jobs"), parse, company["name"], bad if bad is not None else [])


def lever(company: dict, bad: list | None = None, fetch=get_json) -> list[Job]:
    host = "api.eu.lever.co" if company.get("region") == "eu" else "api.lever.co"
    data = fetch(f"https://{host}/v0/postings/{company['slug']}", params={"mode": "json"})
    if not isinstance(data, list):
        raise FetchError(company["slug"], "unexpected Lever response shape")

    def parse(j):
        cats = j.get("categories") or {}
        desc = j.get("descriptionPlain") or html_to_text(j.get("description", ""))
        for lst in j.get("lists") or []:
            desc += "\n" + lst.get("text", "") + "\n" + html_to_text(lst.get("content", ""))
        sal = j.get("salaryRange") or {}
        return Job(
            company=company["name"],
            title=j.get("text", ""),
            url=j.get("hostedUrl", ""),
            location=cats.get("location", "") or ", ".join(cats.get("allLocations") or []),
            description=desc,
            source="lever",
            ats="lever",
            posted_at=str(j.get("createdAt", "")),
            salary_min=sal.get("min"),
            salary_max=sal.get("max"),
            salary_currency=sal.get("currency", ""),
            company_sponsor=company.get("sponsor"),
        )

    return _parse_each(data, parse, company["name"], bad if bad is not None else [])


def ashby(company: dict, bad: list | None = None, fetch=get_json) -> list[Job]:
    data = fetch(
        f"https://api.ashbyhq.com/posting-api/job-board/{company['slug']}", params={"includeCompensation": "true"}
    )

    def parse(j):
        locs = [j.get("location", "")] + [s.get("location", "") for s in j.get("secondaryLocations") or []]
        if j.get("isRemote"):
            locs.append("Remote")
        return Job(
            company=company["name"],
            title=j.get("title", ""),
            url=j.get("jobUrl", ""),
            location=", ".join(loc for loc in locs if loc),
            description=j.get("descriptionPlain") or html_to_text(j.get("descriptionHtml", "")),
            source="ashby",
            ats="ashby",
            posted_at=j.get("publishedAt", ""),
            company_sponsor=company.get("sponsor"),
        )

    return _parse_each((data or {}).get("jobs"), parse, company["name"], bad if bad is not None else [])


NETWORK_BREAKER = 3  # consecutive network-level failures before the remaining boards are skipped
FETCHERS = {"greenhouse": greenhouse, "lever": lever, "ashby": ashby}


def detect_ats(url: str) -> str:
    """ATS from the parsed hostname only (a substring check would let '?greenhouse.io' spoof it)."""
    from urllib.parse import urlparse

    host = (urlparse(url or "").hostname or "").lower()
    for suffix, name in [
        ("greenhouse.io", "greenhouse"),
        ("lever.co", "lever"),
        ("ashbyhq.com", "ashby"),
        ("myworkdayjobs.com", "workday"),
        ("linkedin.com", "linkedin"),
        ("naukri.com", "naukri"),
    ]:
        if host == suffix or host.endswith("." + suffix):
            return name
    if host.startswith("indeed.") or ".indeed." in host:
        return "indeed"
    return "other"


def inbox(path: str, bad: list | None = None) -> list[Job]:
    """Jobs appended as JSON lines by you or a Claude scheduled task (Indeed / LinkedIn / Naukri)."""
    bad = bad if bad is not None else []
    p = Path(path)
    if not p.exists():
        return []
    out = []
    for n, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        try:
            d = json.loads(line)
            if not isinstance(d, dict):
                raise ValueError("not an object")
            known = {k: d[k] for k in Job.__dataclass_fields__ if k in d}
            job = Job(**known)
        except (ValueError, TypeError) as e:
            bad.append(f"inbox line {n}: {type(e).__name__}")
            continue
        if not job.url or not job.title:
            bad.append(f"inbox line {n}: missing url or title")
            continue
        job.source = job.source or "inbox"
        job.ats = detect_ats(job.url)  # never trust an 'ats' value written into the inbox
        out.append(job)
    return out


def load_companies(path: str) -> tuple[list[dict], list[str]]:
    """Fallback: unreadable or malformed company file -> empty list + reason (run continues on inbox)."""
    import yaml

    try:
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as e:
        return [], [f"companies file unusable: {type(e).__name__}"]
    good, bad = [], []
    for c in data.get("companies") or []:
        if isinstance(c, dict) and c.get("name") and c.get("slug") and c.get("ats") in FETCHERS:
            good.append(c)
        else:
            bad.append(f"companies: skipped invalid entry {str(c)[:60]}")
    return good, bad


def fetch_all(
    companies: list[dict], inbox_path: str, fetchers: dict | None = None
) -> tuple[list[Job], dict, list[str]]:
    fetchers = fetchers or FETCHERS
    jobs, health, warnings = [], {}, []
    network_streak = 0
    for c in companies:
        if network_streak >= NETWORK_BREAKER:
            health[c["name"]] = "error: skipped (network appears down)"
            continue
        try:
            got = fetchers[c["ats"]](c, warnings)
            jobs.extend(got)
            health[c["name"]] = f"ok ({len(got)})"
            network_streak = 0
        except FetchError as e:
            health[c["name"]] = f"error: {e.reason}" + (" (transient)" if e.transient else "")
            network_streak = network_streak + 1 if e.reason.startswith("network") else 0
        except Exception as e:  # noqa: BLE001  unexpected parser bug: isolate to this board
            health[c["name"]] = f"error: {type(e).__name__}"
            log.exception("board %s crashed", c["name"])
    jobs.extend(inbox(inbox_path, warnings))
    mine = Path(inbox_path).resolve().parent.parent / "me" / "inbox.jsonl"  # the "Add a job I found" form
    if mine.exists() and mine.resolve() != Path(inbox_path).resolve():
        jobs.extend(inbox(str(mine), warnings))
    return jobs, health, warnings
