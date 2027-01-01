"""The run, as independent stages. Each stage catches errors per item, records them in the
RunReport, and hands the next stage whatever survived. Only a broken configuration is fatal.

  fetch   -> boards + inbox            (broken board: skipped, reported)
  select  -> dedupe, filter, score     (bad posting: skipped, reported)
  tailor  -> one-page CV per job       (no browser: jobs queued for later; CV too long: needs_review)
  apply   -> Tier A forms              (crash: browser relaunched once; then needs_review)
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass, field
from datetime import date
import os
import re
from pathlib import Path

from . import digest, outreach, tailor, trace
from .config import ROOT, identity_ready
from .filters import apply_filters
from .models import Job
from .report import RunReport
from .scorer import assign_tier, score
from .sources import fetch_all, load_companies
from .tracker import Tracker

log = logging.getLogger(__name__)
FORM_ATS = ("greenhouse", "lever", "ashby")


@dataclass
class Ctx:
    cfg: dict
    profile: dict
    tracker: Tracker
    report: RunReport
    dry_run: bool = False
    take_all: bool = False
    fetchers: dict | None = None  # injectable for tests
    pack: dict | None = None  # profession pack (None = software)
    profile_name: str = "default"
    profile_cap: int | None = None  # this profile's share of the daily cap
    browser_factory: object = None  # injectable for tests
    profile_hash: str | None = None  # sha256 of the profile file: a change re-scores its filtered rows once
    matches: list[Job] = field(default_factory=list)
    cvs: list[tuple[Job, dict]] = field(default_factory=list)


# statuses that mean a job is taken (by this or another profile); "new" = backlog, "filtered" = this
# profile's rejection only, so another profile may still pick it
CLAIMED = {"queued", "applied", "needs_review", "interview", "offer", "rejected", "skipped", "failed"}


def _stage(ctx: Ctx, base: str):
    return ctx.report.stage(base if ctx.profile_name == "default" else f"{base}:{ctx.profile_name}")


def profile_file_hash(path: str | Path) -> str | None:
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return None


def _rescore_due(ctx: Ctx) -> bool:
    """True when this profile's file changed since its rejections were written: its 'filtered' rows
    in today's fetch are then scored again, once (the new hash is stored at the end of select)."""
    if not ctx.profile_hash:
        return False
    return ctx.tracker.meta_get(f"profile_hash:{ctx.profile_name}") != ctx.profile_hash


def _cap(ctx: Ctx) -> int:
    return (
        ctx.cfg["daily_application_cap"]
        if ctx.profile_cap is None
        else min(ctx.profile_cap, ctx.cfg["daily_application_cap"])
    )


def _remaining(ctx: Ctx) -> int:
    global_left = ctx.cfg["daily_application_cap"] - ctx.tracker.applied_today()
    if os.environ.get("JOBPILOT_SLOT") == "night":  # keep room for the evening run (jobs you answer by day)
        global_left -= int(ctx.cfg.get("evening_reserve", 10))
    if ctx.profile_name == "default":
        return max(0, global_left)
    return max(0, min(global_left, _cap(ctx) - ctx.tracker.applied_today(ctx.profile_name)))


# ---------------- stages ----------------
def stage_fetch(ctx: Ctx, company_files: list[str] | None = None) -> list[Job]:
    st = ctx.report.stage("fetch")
    companies, bad, keys = [], [], set()
    for path in company_files or [ctx.cfg["paths"]["companies"]]:
        got, why = load_companies(path)
        bad.extend(why)
        for c in got:
            k = (c["ats"], c["slug"].lower())
            if k not in keys:
                keys.add(k)
                companies.append(c)
    st.notes.extend(bad)
    jobs, health, warnings = fetch_all(companies, ctx.cfg["paths"]["inbox"], ctx.fetchers)
    st.notes.extend(warnings[:30])
    for board, status in health.items():
        if status.startswith("error"):
            st.error(board, status)
    st.ok = len(jobs)
    if companies and all(s.startswith("error") for s in health.values()):
        st.notes.append("every board failed: check network / proxy; continuing with inbox only")
    out = Path(ctx.cfg["paths"]["out"])
    out.mkdir(parents=True, exist_ok=True)
    (out / "last_run_health.json").write_text(json.dumps(health, indent=1))
    return jobs


def stage_select(ctx: Ctx, jobs: list[Job]) -> list[Job]:
    st = _stage(ctx, "select")
    cfg, tr = ctx.cfg, ctx.tracker
    seen: set[str] = set()
    seen_roles: set[str] = set()
    fresh: list[Job] = []
    rescore = _rescore_due(ctx)
    rescored = 0
    # your own answers live under `questions:` (and older setups under `answers:`)
    answers = json.dumps([cfg.get("answers") or {}, cfg.get("questions") or []], sort_keys=True, default=str)
    requeued = tr.requeue_on_answers_change(hashlib.sha256(answers.encode()).hexdigest()[:16])
    rq = ROOT / "me" / "requeue.txt"  # written by the "Answer a question" form
    if rq.exists():
        requeued += tr.requeue_ids(
            [x for x in rq.read_text(encoding="utf-8").split() if re.fullmatch(r"[0-9a-f]{16}", x)]
        )
    if requeued:
        st.notes.append(f"your answers changed: {requeued} job(s) held for an answer get another try")
    funnel = {"handled before": 0, "rejected before": 0, "filters": 0, "score too low": 0, "duplicate role": 0}
    for j in jobs:
        try:
            if j.id in seen:
                st.skipped += 1
                continue
            prev, owner = tr.status_and_owner(j.id)
            mine = owner in ("", ctx.profile_name)
            if prev in CLAIMED:  # handled before, by this or another profile
                funnel["handled before"] += 1
                st.skipped += 1
                continue
            if prev == "filtered" and mine and not rescore:  # this profile already said no: final until
                funnel["rejected before"] += 1
                st.skipped += 1  # the profile file changes (then re-scored once), or another profile
                continue
            seen.add(j.id)
            j.profile = ctx.profile_name
            again = prev == "filtered" and mine  # re-scoring after a profile change
            rescored += again
            record = prev is None or (prev in ("new", "filtered") and mine)  # may we write a rejection?
            keep, why = apply_filters(j, cfg)
            if not keep:
                if record:
                    tr.upsert(j, "filtered", why)
                funnel["filters"] += 1
                st.skipped += 1
                continue
            score(j, ctx.profile, cfg, ctx.pack)
            if j.score < cfg["targeting"]["min_score"]:
                if record:
                    tr.upsert(j, "filtered", f"score {j.score} < {cfg['targeting']['min_score']}")
                funnel["score too low"] += 1
                st.skipped += 1
                continue
            assign_tier(j)
            role = role_key(j)
            if role in seen_roles or tr.role_seen(j.company, j.title):
                if record:
                    tr.upsert(j, "filtered", "duplicate role (same company and title)")
                funnel["duplicate role"] += 1
                st.skipped += 1
                continue
            seen_roles.add(role)
            fresh.append(j)
        except Exception as e:  # noqa: BLE001
            st.error(f"{j.company}: {j.title}", e)
    # backlog not present in today's fetch: re-evaluate with the current rules
    fetched_ids = {j.id for j in jobs}
    # boards that loaded today (a board that failed adds nothing here). Only jobs that came from one of
    # these boards can be judged closed: an inbox or LinkedIn job at the same company can't.
    loaded_boards = {(j.company, j.source) for j in jobs if j.source in ("greenhouse", "lever", "ashby")}
    for r in tr.rows("backlog"):
        if r["id"] in seen or r["id"] in fetched_ids:
            continue
        j = job_from_row(r)
        owner = (r["profile"] if "profile" in r.keys() else "") or ""
        mine = owner in ("", ctx.profile_name)  # only the owning profile may drop a backlog job
        if mine and j.source == j.ats and (j.company, j.source) in loaded_boards:
            tr.upsert(j, "filtered", "posting closed (no longer on the company's job board)")
            funnel["closed"] = funnel.get("closed", 0) + 1
            continue
        if not j.description and not mine:
            continue
        if not j.description:
            tr.upsert(j, "filtered", "stale backlog without description")
            continue
        try:
            keep, why = apply_filters(j, cfg)
            if keep:
                score(j, ctx.profile, cfg, ctx.pack)
                assign_tier(j)
            if not keep or j.score < cfg["targeting"]["min_score"]:
                if mine:
                    tr.upsert(j, "filtered", why or f"score {j.score} < {cfg['targeting']['min_score']}")
                continue
            j.profile = ctx.profile_name
            role = role_key(j)
            if role in seen_roles or tr.role_seen(j.company, j.title):
                if mine:
                    tr.upsert(j, "filtered", "duplicate role (same company and title)")
                continue
            seen_roles.add(role)
            fresh.append(j)
        except Exception as e:  # noqa: BLE001
            st.error(f"backlog {j.company}: {j.title}", e)
    if rescore:
        ctx.tracker.meta_set(f"profile_hash:{ctx.profile_name}", ctx.profile_hash or "")
        st.notes.append(f"profile changed: re-scored {rescored} previously filtered job(s)")
    fresh.sort(key=lambda j: -j.score)
    # Many near-identical applications to one company look like spam to its recruiters: at most
    # `per_company_30d` submitted applications per company in 30 days, and 2 attempts per company a run.
    limit = int(cfg.get("per_company_30d") or 3)
    # limits the companies publish on their forms (submit attempts count: they may have gone through)
    stated = {"openai": (5, 180), "elevenlabs": (2, 90)} | {
        k.lower(): tuple(v) for k, v in (cfg.get("company_limits") or {}).items()
    }
    by_company: dict[str, int] = {}
    spread = []
    for j in fresh:
        done = tr.company_applied_since(j.company, 30)
        n = by_company.get(j.company, 0)
        if done + n >= limit or n >= 2:
            continue
        cap = stated.get(j.company.lower())
        if cap and tr.company_applied_since(j.company, cap[1]) + n >= cap[0] - 1:  # keep one for you
            continue
        if tr.challenged_since(j.company, 14) or tr.form_broken_since(j.company, 14):
            continue
        by_company[j.company] = n + 1
        spread.append(j)
    held = [j for j in fresh if j not in spread]
    fresh = spread
    per_run = max(1, _cap(ctx) // 2)
    remaining = _remaining(ctx)
    batch = fresh[: min(len(fresh) if ctx.take_all else per_run, remaining)]
    for j in fresh[len(batch) :]:
        tr.upsert(j, "new", "backlog: over today's cap, picked up next run")
    for j in held:
        tr.upsert(j, "new", f"backlog: company limit ({limit} per 30 days, 2 per run)")
    st.ok = len(batch)
    st.notes.append(f"{len(fresh)} matches, {len(batch)} this run, {remaining} left in today's cap")
    st.notes.append(
        f"of {len(jobs)} fetched: "
        + ", ".join(f"{v} {k}" for k, v in funnel.items() if v)
        + f", {len(held)} held by company limits"
    )
    for j in batch:
        st.notes.append(f"picked: {j.score:>5} {j.tier} | {j.company} | {j.title} | {j.market or j.location}")
        trace.event(
            j,
            "picked",
            "ok",
            f"score {j.score}, tier {j.tier}, {j.market or j.location or 'no market'}, {j.ats or 'portal'}",
            score=j.score,
            tier=j.tier,
            market=j.market or j.location,
            ats=j.ats,
        )
    ctx.matches = batch
    return batch


def stage_tailor(ctx: Ctx, batch: list[Job]) -> list[tuple[Job, dict]]:
    st = _stage(ctx, "tailor")
    out_dir = Path(ctx.cfg["paths"]["out"]) / "cvs" / date.today().isoformat()
    if ctx.profile_name != "default":
        out_dir = out_dir / ctx.profile_name
    results = []
    try:
        with tailor.Renderer() as rnd:
            for j in batch:
                try:
                    with trace.working_on(j):
                        cv = tailor.build_cv(j, ctx.profile, ctx.cfg, rnd, out_dir, ctx.pack)
                except tailor.CVTooLong as e:
                    ctx.tracker.upsert(j, "needs_review", f"cv: {e}")
                    st.error(f"{j.company}: {j.title}", e)
                    trace.event(j, "outcome", "needs_review", f"CV too long: {trace.short_error(e)}", stage="cv")
                    continue
                except Exception as e:  # noqa: BLE001
                    ctx.tracker.upsert(j, "failed", f"cv: {type(e).__name__}")
                    st.error(f"{j.company}: {j.title}", e)
                    trace.event(j, "outcome", "failed", trace.short_error(e), stage="cv")
                    continue
                ctx.tracker.upsert(j, "queued", "cv ready; lint: " + (", ".join(cv["lint"]) or "clean"), cv["path"])
                trace.event(j, "cv", "ok", "lint: " + (", ".join(cv["lint"]) or "clean"))
                ctx.tracker.save_cv(j.id, cv)
                results.append((j, cv))
                st.ok += 1
    except tailor.RenderUnavailable as e:
        # fallback: keep the jobs for the next run instead of losing them
        st.error("renderer", e)
        st.notes.append("Chromium unavailable: jobs kept as backlog; run `playwright install chromium`")
        for j in batch:
            ctx.tracker.upsert(j, "new", "backlog: CV renderer unavailable")
            trace.event(j, "outcome", "new", f"CV renderer unavailable: {trace.short_error(e)}", stage="cv")
    ctx.cvs = results
    return results


def _outcome(ctx: Ctx, j: Job, status: str, note: str, stage: str = "", clicked: bool = False) -> None:
    """Record the job's outcome in the tracker (full note) and the trace (first line of an error)."""
    ctx.tracker.record_outcome(j.id, status, note, clicked=clicked)
    shown = trace.short_error(note) if status == "failed" else note
    trace.event(j, "outcome", status, shown, **({"stage": stage} if stage else {}))


def stage_apply(ctx: Ctx, cvs: list[tuple[Job, dict]]) -> None:
    st = _stage(ctx, "apply")
    tr, cfg = ctx.tracker, ctx.cfg
    if cfg["apply"]["auto_submit"]:
        ok, why = identity_ready(cfg)
        if not ok:
            cfg["apply"]["auto_submit"] = False
            st.notes.append(f"auto_submit turned off for this run: {why}")
    if ctx.dry_run:
        for j, _cv in cvs:
            _outcome(ctx, j, "needs_review", "dry run: CV ready, form not opened", "apply")
        st.skipped = len(cvs)
        return
    form_jobs = []
    for j, cv in cvs:
        if j.tier == "B" or j.ats not in FORM_ATS:
            why = "tier B" if j.tier == "B" else "not a Greenhouse/Lever/Ashby form"
            _outcome(
                ctx, j, "needs_review", f"{j.ats or 'portal'} ({why}): submit yourself with the tailored CV", "apply"
            )
            st.skipped += 1
        else:
            form_jobs.append((j, cv))
    if not form_jobs:
        return
    from .apply import apply_job

    with BrowserSession(cfg, ctx.browser_factory) as session:
        if session.error:
            st.error("browser", session.error)
            for j, _cv in form_jobs:
                _outcome(ctx, j, "needs_review", f"browser unavailable ({session.error}): submit yourself", "apply")
            return
        for j, cv in form_jobs:
            if _remaining(ctx) <= 0:
                tr.set_status(j.id, "new", "backlog: daily cap reached")  # not an attempt
                trace.event(j, "outcome", "new", "daily cap reached: back to the backlog", stage="apply")
                continue
            from .apply.answers import build_facts

            from .apply.schema import build_context

            facts = build_facts(cfg.get("identity") or {}, ctx.profile, j, cv)
            job_cfg = {**cfg, "_facts": facts, "_ctx": build_context(cfg, ctx.profile, j, cv, facts)}
            tracer = trace.current()
            for k in trace.CONTACT_KEYS:
                tracer.secret(facts.get(k) if isinstance(facts.get(k), str) else "")
            with trace.working_on(j):
                try:
                    res = apply_job(j, cv["path"], job_cfg, session.browser)
                except Exception as e:  # noqa: BLE001  browser died: relaunch once and retry this job
                    if getattr(j, "_submit_pressed", False):  # Submit was pressed: never a second time
                        _outcome(
                            ctx,
                            j,
                            "needs_review",
                            f"submitted? browser died after Submit: {trace.short_error(e)}",
                            "apply",
                            clicked=True,
                        )
                        session.restart()
                        continue
                    st.notes.append(f"browser restarted after {type(e).__name__}")
                    trace.event(j, "browser", "restarted", trace.short_error(e))
                    if not session.restart():
                        st.error(f"{j.company}: {j.title}", e)
                        _outcome(ctx, j, "needs_review", f"browser crashed: {trace.short_error(e)}", "apply")
                        continue
                    res = apply_job(j, cv["path"], job_cfg, session.browser)
            _outcome(ctx, j, res.status, res.note, "apply", clicked=getattr(res, "clicked", False))
            if res.status == "applied":
                st.ok += 1
                _publish_cv_now(ctx, j, cv)
            elif res.status == "failed":
                st.error(f"{j.company}: {j.title}", res.note)


class BrowserSession:
    """Owns the Playwright browser for the apply stage; can restart it once."""

    def __init__(self, cfg: dict, factory=None):
        self.cfg, self.factory, self.browser, self.error, self._pw, self._restarts = cfg, factory, None, "", None, 0

    def _start(self):
        if self.factory:
            self.browser = self.factory()
            return
        from playwright.sync_api import sync_playwright

        self._pw = self._pw or sync_playwright().start()
        self.browser = self._pw.chromium.launch(headless=self.cfg["apply"]["headless"])

    def __enter__(self):
        try:
            self._start()
        except Exception as e:  # noqa: BLE001
            self.error = f"{type(e).__name__}: {str(e)[:160]}"
        return self

    def restart(self) -> bool:
        if self._restarts >= 1:
            return False
        self._restarts += 1
        try:
            if self.browser:
                self.browser.close()
        except Exception:  # noqa: BLE001
            log.debug("closing crashed browser failed")
        try:
            self._start()
            return True
        except Exception:  # noqa: BLE001
            return False

    def __exit__(self, *exc):
        for closer in (getattr(self.browser, "close", None), getattr(self._pw, "stop", None)):
            if closer:
                try:
                    closer()
                except Exception:  # noqa: BLE001
                    log.debug("browser shutdown step failed")


# ---------------- entry points ----------------
def run_profiles(ctx: Ctx, profiles: list) -> RunReport:
    """Fetch once (all profiles' company lists), then select -> tailor -> apply per profile.
    Profiles run in file order; a job taken by one profile is skipped by the next."""
    jobs = stage_fetch(ctx, [p.cfg["paths"]["companies"] for p in profiles])
    for p in profiles:
        sub = Ctx(
            cfg=p.cfg,
            profile=ctx.profile,
            tracker=ctx.tracker,
            report=ctx.report,
            dry_run=ctx.dry_run,
            take_all=ctx.take_all,
            fetchers=ctx.fetchers,
            pack=p.pack,
            profile_name=p.name,
            profile_cap=p.daily_cap,
            browser_factory=ctx.browser_factory,
            profile_hash=profile_file_hash(p.path) if p.path else None,
        )
        try:
            batch = stage_select(sub, jobs)
            cvs = stage_tailor(sub, batch) if batch else []
            stage_apply(sub, cvs)
        except Exception as e:  # noqa: BLE001  one broken profile must not stop the others
            ctx.report.stage(f"profile:{p.name}").error(p.name, e)
    if ctx.tracker.recovered_from:
        ctx.report.stages[0].notes.append(f"tracker recovered: {ctx.tracker.recovered_from}")
    ctx.tracker.export_csv(str(Path(ctx.cfg["paths"]["out"]) / "tracker.csv"))
    return ctx.report


def run(ctx: Ctx) -> RunReport:
    jobs = stage_fetch(ctx)
    batch = stage_select(ctx, jobs)
    cvs = stage_tailor(ctx, batch) if batch else []
    stage_apply(ctx, cvs)
    if ctx.tracker.recovered_from:
        ctx.report.stages[0].notes.append(f"tracker recovered: {ctx.tracker.recovered_from}")
    ctx.tracker.export_csv(str(Path(ctx.cfg["paths"]["out"]) / "tracker.csv"))
    return ctx.report


def nightly(ctx: Ctx, with_outreach: bool) -> str:
    """Digest + the next morning's outreach list. CV links are published first so each email can
    name the exact tailored CV to attach. out/outreach.json is read at 10:00 IST by a Claude session
    that turns ready items into Gmail drafts; nothing is sent from here."""
    cv_links = _publish_cvs(ctx)
    st = ctx.report.stage("outreach")
    drafts = []
    if with_outreach:
        try:
            items = outreach.plan(ctx.tracker, ctx.profile, ctx.cfg, notes=st.notes)
            outreach.write(items, Path(ctx.cfg["paths"]["out"]))
            from . import cvlinks

            if cvlinks.available():  # hand-off to the 10:00 IST drafts session
                import json as _json

                cvlinks.put_file("outreach-latest.json", _json.dumps(items, indent=1, default=str).encode())
            drafts = outreach.as_digest_drafts(items)
            st.ok = len(items)
            ready = sum(1 for i in items if i["ready"])
            st.notes.append(f"{len(items)} email(s) planned, {ready} ready, {len(items) - ready} need you")
        except Exception as e:  # noqa: BLE001  the digest must still go out
            st.error("outreach", e)
    dg = ctx.report.stage("digest")
    index_url = _update_cv_index(ctx)  # after the uploads above: the release page lists every CV
    path = digest.write(
        ctx.tracker, drafts, Path(ctx.cfg["paths"]["out"]), ctx.report, cv_links=cv_links, cv_index_url=index_url
    )
    dg.ok = 1
    send_daily_email(ctx)
    return path


def _publish_cvs(ctx: Ctx) -> dict:
    """Upload the PDF CV of every job applied to today and every job that needs you (once each)."""
    from . import cvlinks

    if not cvlinks.available():
        return {}
    today = date.today().isoformat()
    rows = [
        r
        for r in ctx.tracker.rows("applied_on", (today,)) + ctx.tracker.rows("needs_review")
        if r["cv_html"] and not (r["cv_url"] if "cv_url" in r.keys() else "")
    ]
    links: dict = {}
    if rows:
        try:
            from .tailor import Renderer

            with Renderer() as rend:
                links = cvlinks.publish(rows, rend.pdf)
        except Exception as e:  # noqa: BLE001 - the email still goes out, with "CV: not available"
            ctx.report.stage("digest").error("CV links", f"{type(e).__name__}: {e}")
    for job_id, url in links.items():
        ctx.tracker.set_cv_url(job_id, url)
    return links


def _publish_cv_now(ctx: Ctx, j: Job, cv: dict) -> None:
    """Upload an applied job's CV straight away, so its link exists from the moment it was sent."""
    from . import cvlinks

    if not cvlinks.available() or not cv.get("path"):
        return
    try:
        url = cvlinks.publish_now(j, cv["path"])
    except Exception as e:  # noqa: BLE001 - the nightly run uploads it instead
        log.info("CV upload at apply time failed for %s: %s", j.company, type(e).__name__)
        return
    if url:
        ctx.tracker.set_cv_url(j.id, url)


def _update_cv_index(ctx: Ctx) -> str:
    """Rewrite the cv-library release page as a table of every uploaded CV; returns its url
    (or the last known one when GitHub can't be reached, "" if never published)."""
    from . import cvlinks

    last = ctx.tracker.meta_get("cv_index_url") or ""
    if not cvlinks.available():
        return last
    try:
        url = cvlinks.update_index(ctx.tracker.cv_rows())
    except Exception as e:  # noqa: BLE001 - the email still goes out
        ctx.report.stage("digest").error("CV index", f"{type(e).__name__}: {e}")
        return last
    if url and url != last:
        ctx.tracker.meta_set("cv_index_url", url)
    return url


def send_daily_email(ctx: Ctx, env=None, smtp_factory=None) -> None:
    from . import notify

    st = ctx.report.stage("email")
    try:
        errors = digest._report_errors(ctx.report, ctx.tracker)
        subject, text, body = notify.build_daily_email(ctx.tracker, run_errors=errors)
        out = Path(ctx.cfg["paths"]["out"])
        out.mkdir(parents=True, exist_ok=True)
        (out / "email_subject.txt").write_text(subject + "\n", encoding="utf-8")  # reused as the issue title
        ok, why = notify.send_email(
            subject, text, body, env=env if env is not None else __import__("os").environ, smtp_factory=smtp_factory
        )
    except Exception as e:  # noqa: BLE001  the email must never take the nightly run down
        st.error("daily email", e)
        return
    if ok:
        st.ok = 1
        st.notes.append(why)
    elif why.startswith("email not configured"):
        st.notes.append(why + "; the nightly GitHub issue is the fallback")
    else:
        st.error("daily email", why)


# ---------------- helpers ----------------
def role_key(j: Job) -> str:
    import re

    norm = re.sub(r"[^a-z0-9]+", " ", j.title.lower()).strip()
    return f"{j.company.strip().lower()}|{norm}"


def job_from_row(r) -> Job:
    keys = r.keys()
    sponsor = r["company_sponsor"] if "company_sponsor" in keys else None
    j = Job(
        company=r["company"],
        title=r["title"],
        url=r["url"],
        location=r["location"] or "",
        ats=r["ats"] or "",
        source=r["source"] or "",
        market=r["market"] or "",
        description=(r["description"] if "description" in keys else "") or "",
        company_sponsor=None if sponsor is None else bool(sponsor),
        profile=(r["profile"] if "profile" in keys else "") or "",
    )
    j.score, j.tier = r["score"] or 0, r["tier"] or ""
    return j


def cv_bullets(cv_path: str | None) -> list[str]:
    import re

    if not cv_path:
        return []
    html_path = Path(cv_path).with_suffix(".html")
    if not html_path.exists():
        return []
    return [re.sub("<[^>]+>", "", b) for b in re.findall(r"<li>(.*?)</li>", html_path.read_text(encoding="utf-8"))]
