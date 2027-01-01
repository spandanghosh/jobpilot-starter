"""jobpilot command line (thin: parse args, build context, call pipeline).

  jobpilot run [--dry-run] [--all]   fetch -> select -> tailor -> apply
  jobpilot digest [--with-outreach]  nightly digest (+ cold email drafts)
  jobpilot doctor                    check config, profile, browser, database, network
  jobpilot review [--limit N]        open queued forms prefilled; you press submit
  jobpilot mark <id> <status> [note]
  jobpilot validate-companies
  jobpilot export

Exit codes: 0 ok, 1 completed with contained errors, 2 fatal (config / nothing could run).
"""

from __future__ import annotations

import argparse
import os
import logging
import re
import sys
from pathlib import Path

from .config import ConfigError, identity_ready, load_config, load_profile, merge
from . import trace
from .config import ROOT
from .pipeline import Ctx, job_from_row, nightly, run, run_profiles
from .report import RunReport
from .tracker import Tracker

log = logging.getLogger("jobpilot")


def _ctx(args, mode: str) -> Ctx:
    cfg, profile = load_config(), load_profile()
    return Ctx(
        cfg=cfg,
        profile=profile,
        tracker=Tracker(cfg["paths"]["db"]),
        report=RunReport(mode),
        dry_run=getattr(args, "dry_run", False),
        take_all=getattr(args, "all", False),
    )


def _finish(ctx: Ctx) -> int:
    ctx.report.write(ctx.cfg["paths"]["out"])
    ctx.tracker.add_run(ctx.report)
    print(ctx.report.summary_line())
    for s in ctx.report.stages:
        for n in s.notes[:30]:
            print(f"  ({s.name}) {n}")
        for e in s.errors[:50]:
            print(f"  [{s.name}] {e['item']}: {e['error']} {e['at']}".rstrip())
    if ctx.report.fatal:
        return 2
    return 1 if any(s.errors for s in ctx.report.stages if s.name not in ("fetch",)) else 0


def cmd_run(args) -> int:
    from . import updates

    from .profiles import load_profiles

    ctx = _ctx(args, "dry-run" if args.dry_run else "run")
    trace.start(ctx.cfg["paths"]["out"], trace.contact_values(ctx.cfg.get("identity") or {}))
    try:
        perrors: list[str] = []
        profiles = load_profiles(ctx.cfg, ROOT, only=getattr(args, "profile", None), errors=perrors)
        if perrors:
            st = ctx.report.stage("profiles")
            for e in perrors:
                st.error(e.split(":", 1)[0], e)
        if len(profiles) == 1 and profiles[0].name == "default":
            run(ctx)
        else:
            run_profiles(ctx, profiles)
    finally:
        # the update is written even if a stage blew up, so you always hear about the run
        try:
            if args.dry_run:
                title, md = updates.test_run_update(ctx.tracker, ctx.report, ctx.cfg)
            else:
                title, md = updates.run_update(ctx.tracker, ctx.report, ctx.cfg)
            updates.write(ctx.cfg["paths"]["out"], title, md)
        except Exception as e:  # noqa: BLE001
            log.error("could not build the run update: %s", e)
        _write_trace_summary(ctx)
    return _finish(ctx)


def _write_trace_summary(ctx: Ctx) -> None:
    """Job-by-job trace at the top of the GitHub Actions run summary (out/trace.md as well)."""
    import os

    try:
        fetched = sum(s.ok for s in ctx.report.stages if s.name == "fetch")
        errors = sum(len(s.errors) for s in ctx.report.stages)
        md = trace.render_summary(
            trace.current().events,
            ctx.report.mode,
            ctx.report.started,
            slot=os.environ.get("JOBPILOT_SLOT", ""),
            schedule=os.environ.get("JOBPILOT_SCHEDULE", ""),
            totals={"fetched": fetched, "stage errors": errors},
        )
        out = Path(ctx.cfg["paths"]["out"])
        out.mkdir(parents=True, exist_ok=True)
        (out / "trace.md").write_text(md, encoding="utf-8")
        trace.write_summary(md)
    except Exception as e:  # noqa: BLE001 - the summary must never fail the run
        log.error("could not write the run trace summary: %s", e)


_LEVER_DUMP_JS = r"""
() => {  // employer form markup only: nothing about the candidate is on the page at this point
  const clip = (h, n) => h.replace(/<svg[\s\S]*?<\/svg>/g, '<svg/>').replace(/\s+/g, ' ').slice(0, n);
  const vis = (e) => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
  return {
    url: location.href, title: document.title, forms: document.querySelectorAll('form').length,
    cards: [...document.querySelectorAll('.application-question, [class*=custom-question], li.application-question')]
      .filter((e) => e.querySelector('[name^="cards["]')).slice(0, 4).map((e) => clip(e.outerHTML, 1500)),
    templates: [...document.querySelectorAll('input[name$="[baseTemplate]"]')].slice(0, 2).map((e) => (e.value || '').slice(0, 1500)),
    buttons: [...document.querySelectorAll('button, input[type=submit]')].map((b) =>
      `${b.tagName} id=${b.id} type=${b.type} visible=${vis(b)} text=${(b.innerText || b.value || '').trim().slice(0, 40)}`).slice(0, 8),
    body: document.querySelectorAll('input[name=email]').length ? '' : clip(document.body.innerText || '', 400),
  };
}
"""


def cmd_inspect(args) -> int:
    """Print what each application form really asks (labels, types, required, choices). No typing, no upload."""
    import json as _json

    import yaml as _yaml
    from playwright.sync_api import sync_playwright

    from .apply import _open_form
    from .apply.inspect import container_html, greenhouse_questions, greenhouse_ref, open_combobox_choices, page_fields

    cfg = load_config()
    tr = Tracker(cfg["paths"]["db"])
    slugs = {}
    for f in Path("data").glob("*_companies.yaml"):
        for c in (_yaml.safe_load(f.read_text()) or {}).get("companies", []) or []:
            slugs[c.get("name")] = c.get("slug")
    only = [c.strip().lower() for c in (args.company or os.environ.get("INSPECT_COMPANY", "")).split(",") if c.strip()]
    q_all = "SELECT * FROM jobs WHERE ats IN ('greenhouse','lever','ashby') ORDER BY updated DESC"
    q_open = (
        "SELECT * FROM jobs WHERE status IN ('needs_review','new','queued') "
        "AND ats IN ('greenhouse','lever','ashby') ORDER BY updated DESC"
    )
    rows = tr.db.execute(q_all if only else q_open).fetchall()
    if only:
        rows = [r for r in rows if r["company"].lower() in only]
    per_company: dict = {}
    picked = []
    for r in rows:  # spread across companies: each one's form is mostly the same template
        if per_company.get(r["company"], 0) < 2:
            per_company[r["company"]] = per_company.get(r["company"], 0) + 1
            picked.append(r)
    report = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        for r in picked[: args.limit]:
            j = job_from_row(r)
            entry = {"company": j.company, "title": j.title, "url": j.url, "ats": j.ats}
            ref = greenhouse_ref(j.url, slugs, j.company) if j.ats == "greenhouse" else None
            if ref:
                try:
                    entry["api_questions"] = greenhouse_questions(*ref)
                    entry["hosted_url"] = f"https://job-boards.greenhouse.io/{ref[0]}/jobs/{ref[1]}"
                except Exception as e:  # noqa: BLE001
                    entry["api_error"] = str(e)[:120]
            page = browser.new_page()
            gql = []
            page.on("response", lambda resp, gql=gql: gql.append(resp) if "non-user-graphql" in resp.url else None)
            try:
                if entry.get("hosted_url"):
                    j.url = entry["hosted_url"]
                _open_form(page, j)
                fields = page_fields(page)
                if j.ats == "lever":
                    entry["lever"] = page.evaluate(_LEVER_DUMP_JS)
                for f in fields:
                    if f["role"] == "combobox" and f["required"] and f["id"]:
                        f["choices"] = open_combobox_choices(page, f["id"])
                entry["page_fields"] = fields
                for resp in gql:
                    body = None
                    try:
                        body = resp.json()
                    except Exception as e:  # noqa: BLE001 - not every response is JSON
                        log.debug("non-JSON graphql response: %s", e)
                    form = (((body or {}).get("data") or {}).get("jobPosting") or {}).get("applicationForm") or {}
                    for sec in form.get("sections") or []:
                        for fe in sec.get("fieldEntries") or []:
                            fd = fe.get("field") or {}
                            entry.setdefault("ashby_fields", []).append(
                                {
                                    "title": fd.get("title", ""),
                                    "type": fd.get("type", ""),
                                    "path": fd.get("path", ""),
                                    "required": fe.get("isRequired"),
                                    "choices": [v.get("label", "") for v in (fd.get("selectableValues") or [])][:20],
                                }
                            )
                seen_types = set()
                for q in entry.get("ashby_fields", []):
                    if q["type"] in ("Boolean", "Date", "ValueSelect", "MultiValueSelect", "Location", "Phone") and (
                        q["type"] not in seen_types
                    ):
                        seen_types.add(q["type"])
                        q["markup"] = container_html(page, q["title"])
                if j.ats == "greenhouse":
                    for f in entry.get("page_fields", []):
                        if f["role"] == "combobox" and f["id"] and f["id"].startswith("question_"):
                            el = page.query_selector(f'[id="{f["id"]}"]')
                            if el:
                                el.click()
                                page.wait_for_timeout(500)
                                entry["gh_open_select"] = page.evaluate(
                                    "(id) => { const e = document.getElementById(id); let b = e;"
                                    " for (let i = 0; i < 6; i++) b = b.parentElement; return b.outerHTML; }",
                                    f["id"],
                                )[:2500]
                                page.keyboard.press("Escape")
                            break
            except Exception as e:  # noqa: BLE001
                entry["page_error"] = f"{type(e).__name__}: {str(e)[:120]}"
            finally:
                page.close()
            report.append(entry)
            print(f"=== {j.company} | {j.title} | {j.ats} | {entry.get('hosted_url') or j.url}")
            for q in entry.get("api_questions", []):
                print(
                    f"  API {'REQ' if q['required'] else 'opt'} {q['type']:<22} {q['name']:<28} {q['label'][:110]}"
                    + (f"  choices={q['choices'][:12]}" if q["choices"] else "")
                )
            for q in entry.get("ashby_fields", []):
                if q.get("markup"):
                    print(f"  MARKUP {q['type']}: {q['markup']}")
            lv = entry.get("lever") or {}
            if lv:
                print(f"  LEVER final_url={lv.get('url')} title={lv.get('title')!r} forms={lv.get('forms')}")
                for c in lv.get("cards", []):
                    print("  LEVER_CARD " + c)
                for t in lv.get("templates", []):
                    print("  LEVER_TEMPLATE " + t)
                for b in lv.get("buttons", []):
                    print("  LEVER_BUTTON " + b)
                if lv.get("body"):
                    print("  LEVER_BODY " + lv["body"])
            if entry.get("gh_open_select"):
                print("  GH_OPEN_SELECT: " + re.sub(r"\\s+", " ", entry["gh_open_select"]))
            for q in entry.get("ashby_fields", []):
                print(
                    f"  ASHBY {'REQ' if q['required'] else 'opt'} {q['type']:<14} {q['path'][:40]:<40} {q['title'][:110]}"
                    + (f"  choices={q['choices'][:12]}" if q["choices"] else "")
                )
            for f in entry.get("page_fields", []):
                if f["visible"] or f["required"]:
                    print(
                        f"  DOM {'REQ' if f['required'] else 'opt'} {f['type']:<9} {f['role']:<8} id={f['id'][:26]:<26} "
                        f"{f['label'][:110]!r} ph={f['placeholder'][:20]!r}"
                        + (f"  choices={f['choices'][:12]}" if f["choices"] else "")
                    )
            if entry.get("page_error") or entry.get("api_error"):
                print(f"  ERROR {entry.get('page_error') or ''} {entry.get('api_error') or ''}")
        browser.close()
    out = Path(cfg["paths"]["out"])
    out.mkdir(parents=True, exist_ok=True)
    (out / "inspect.json").write_text(_json.dumps(report, indent=1))
    return 0


def cmd_rehearse(args) -> int:
    """Fill real forms exactly like a run would, but upload nothing and never press Submit."""
    from playwright.sync_api import sync_playwright

    from .apply.answers import build_facts
    from .apply.schema import apply_with_schema, build_context

    cfg = load_config()
    tr = Tracker(cfg["paths"]["db"])
    bank = load_profile()
    rows = tr.db.execute(
        "SELECT * FROM jobs WHERE status IN ('needs_review','new','queued') AND ats IN ('greenhouse','ashby','lever') "
        "ORDER BY score DESC"
    ).fetchall()
    only = [c.strip().lower() for c in os.environ.get("INSPECT_COMPANY", "").split(",") if c.strip()]
    if only:
        rows = [r for r in rows if r["company"].lower() in only]
    per: dict = {}
    picked = []
    for r in rows:
        if per.get(r["company"], 0) < 2:
            per[r["company"]] = per.get(r["company"], 0) + 1
            picked.append(r)
    counts: dict = {}
    shots = Path(cfg["apply"]["screenshot_dir"])
    shots.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        for r in picked[: args.limit]:
            j = job_from_row(r)
            lead = [b["text"] for b in (bank.get("experience") or [{}])[0].get("bullets", [])[:3]]
            facts = build_facts(cfg.get("identity") or {}, bank, j, {"bullets": lead})
            c = build_context(cfg, bank, j, {"bullets": lead}, facts)
            try:
                res = apply_with_schema(j, "", cfg, browser, c, str(shots / f"rehearse_{j.id}.png"))
            except Exception as e:  # noqa: BLE001
                res = None
                note = f"error {type(e).__name__}: {str(e)[:150]}"
            else:
                note = "no schema" if res is None else f"{res.status}: {res.note}"
            kind = note.split(":")[0].split(" |")[0]
            counts[kind] = counts.get(kind, 0) + 1
            print(f"=== {j.company} | {j.title[:60]} | {j.market}")
            for part in note.split(" | ")[:1] + note.split(" | ")[1:]:
                for item in part.split(" ; "):
                    print(f"    {item[:200]}")
        browser.close()
    print("rehearsal summary:", counts)
    return 0


def cmd_probe(args) -> int:
    """Open real application forms (no upload, no submit) and report what blocks automation."""
    import json as _json

    from playwright.sync_api import sync_playwright

    from .apply import FIELD_MAP, probe_job

    cfg = load_config()
    tr = Tracker(cfg["paths"]["db"])
    rows = [
        r
        for r in tr.db.execute(
            "SELECT * FROM jobs WHERE status IN ('needs_review','new','queued') "
            "AND ats IN ('greenhouse','lever','ashby') ORDER BY updated DESC"
        ).fetchall()
    ]
    rows = rows[: args.limit]
    results = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        for r in rows:
            j = job_from_row(r)
            if j.ats in FIELD_MAP:
                from .apply.answers import build_facts

                bank = load_profile()
                lead = [b["text"] for b in (bank.get("experience") or [{}])[0].get("bullets", [])[:1]]
                res = probe_job(
                    j, {**cfg, "_facts": build_facts(cfg.get("identity") or {}, bank, j, {"bullets": lead})}, browser
                )
                results.append(res)
                ch = res.get("challenge") or {}
                print(
                    f"{j.company[:14]:<14} {j.ats:<10} scripts={','.join(ch.get('scripts', [])) or '-':<18} "
                    f"invisible={ch.get('invisible')!s:<5} interactive={','.join(ch.get('interactive', [])) or 'none':<12} "
                    f"fields={len(res.get('fields_found', []))} missing={len(res.get('missing_required', []))} "
                    f"submit={res.get('submit_button')} {res.get('error', '')}"
                )
                for m in res.get("missing_required", [])[:6]:
                    print(f"      required, not auto-answered: {m}")
                print(f"      CV would go into: {res.get('resume_target')}")
                for h in res.get("markup", [])[:8]:
                    print(f"      markup: {h}")
        browser.close()
    out = Path(cfg["paths"]["out"])
    out.mkdir(parents=True, exist_ok=True)
    (out / "probe.json").write_text(_json.dumps(results, indent=1))
    blocked = sum(1 for r in results if (r.get("challenge") or {}).get("interactive"))
    print(
        f"probed {len(results)} forms: {blocked} show an interactive challenge, "
        f"{sum(1 for r in results if r.get('missing_required'))} have required questions left for you"
    )
    return 0


def cmd_weekly(args) -> int:
    from . import weekly

    cfg = load_config()
    title, _ = weekly.run(Tracker(cfg["paths"]["db"]), cfg["paths"]["out"])
    print(title)
    return 0


def cmd_profiles(args) -> int:
    """List profiles and check them (header, pack, keys). Exit 2 if any is broken."""
    from .profiles import load_profiles

    cfg = load_config()
    try:
        profiles = load_profiles(cfg, ROOT)
    except ConfigError as e:
        print(f"FAIL {e}")
        return 2
    for p in profiles:
        t = p.cfg["targeting"]
        print(
            f"{p.name:<24} pack={p.pack['name']:<11} cap={p.daily_cap:<3} auto_submit={p.cfg['apply']['auto_submit']!s:<5} "
            f"home={p.cfg['home']['country']} abroad={len(p.cfg['international']['markets'])} titles={len(t.get('titles_include') or [])}"
        )
        for w in p.warnings:
            print(f"   WARN {w}")
    return 0


def cmd_intake(args) -> int:
    """Read a submitted issue form (body from $FORM_BODY, never from the command line) and write me/.
    Writes the reply to --reply (plain words, no personal values). Exit 0 saved, 3 refused."""
    from . import intake

    body = os.environ.get("FORM_BODY", "")
    reply = Path(args.reply)
    try:
        out = intake.handle(args.kind, body, ROOT)
    except intake.IntakeError as e:
        fix = (
            "\n\nTo fix it: open **Issues → New issue**, pick the same form and fill it again (your text is still "
            "above, so you can copy it). Then close this one."
            if getattr(e, "fixable", True)
            else ""
        )
        reply.write_text(f"Nothing was saved: {e}{fix}\n", encoding="utf-8")
        print("refused")
        return 3
    for rel, content in out.files.items():
        if not rel.startswith("me/") or ".." in rel:
            raise SystemExit(f"refusing to write outside me/: {rel}")
        p = ROOT / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    if out.requeue:
        rq = ROOT / "me" / "requeue.txt"
        old = rq.read_text(encoding="utf-8").split() if rq.exists() else []
        rq.write_text("\n".join(dict.fromkeys(old + out.requeue)) + "\n", encoding="utf-8")
    reply.write_text("\n".join(f"- {n}" for n in out.notes) + "\n", encoding="utf-8")
    if out.dry_run:
        Path(args.reply + ".dryrun").write_text("1")
    print("saved: " + ", ".join(sorted(out.files)))
    return 0


def cmd_bank_check(args) -> int:
    """Check the knowledge bank. With --cv, every bullet must be traceable to the CV text:
    each number and capitalised name in a bullet has to appear in the CV."""
    from .bank import check_bank

    problems = check_bank(load_profile(), Path(args.cv) if args.cv else None)
    for p in problems:
        print(p)
    print("bank ok" if not problems else f"{len(problems)} problem(s)")
    return 1 if problems else 0


def cmd_status(args) -> int:
    from . import updates

    cfg = load_config()
    tr = Tracker(cfg["paths"]["db"])
    title, md, alert = updates.status_update(tr, args.slot, cfg)
    updates.write(cfg["paths"]["out"], title, md, name="status")
    marker = Path(cfg["paths"]["out"]) / "status_alert"
    if alert:
        marker.write_text("1")  # the workflow emails a check-in only when something is wrong
    elif marker.exists():
        marker.unlink()
    print(title)
    return 0


def cmd_digest(args) -> int:
    ctx = _ctx(args, "digest")
    from . import trace

    trace.start(None, trace.contact_values(ctx.cfg.get("identity") or {}))  # mask contact values at night too
    print(nightly(ctx, args.with_outreach))
    return _finish(ctx)


def cmd_doctor(args) -> int:
    """Self-check. Each line is PASS/WARN/FAIL with the fix."""
    results: list[tuple[str, str, str]] = []
    try:
        cfg = load_config()
        results.append(("PASS", "config", "loaded"))
        for w in cfg["_warnings"]:
            results.append(("WARN", "config", w))
    except ConfigError as e:
        print(f"FAIL config: {e}")
        return 2
    try:
        p = load_profile()
        n = sum(len(x["bullets"]) for x in p["experience"])
        results.append(("PASS", "profile", f"{len(p['experience'])} roles, {n} bullets"))
    except ConfigError as e:
        results.append(("FAIL", "profile", str(e)))
    ok, why = identity_ready(cfg)
    if cfg["apply"]["auto_submit"] and not ok:
        results.append(("WARN", "identity", f"{why}: auto_submit will be turned off at run time"))
    else:
        results.append(("PASS", "identity", "ready" if ok else "not needed (auto_submit off)"))
    try:
        t = Tracker(cfg["paths"]["db"])
        results.append(("WARN" if t.recovered_from else "PASS", "database", t.recovered_from or "ok"))
        t.close()
    except Exception as e:  # noqa: BLE001
        results.append(("FAIL", "database", f"{type(e).__name__}: {e}"))
    try:
        from .tailor import Renderer

        with Renderer() as r:
            r.pdf("<p>ok</p>")
        results.append(("PASS", "browser", "chromium renders PDFs"))
    except Exception as e:  # noqa: BLE001
        results.append(("FAIL", "browser", f"{e} -> run: python -m playwright install --with-deps chromium"))
    try:
        from .http import get_json

        get_json(
            "https://api.lever.co/v0/postings/leverdemo", params={"mode": "json", "limit": "1"}, retries=1, timeout=10
        )
        results.append(("PASS", "network", "job boards reachable"))
    except Exception as e:  # noqa: BLE001
        results.append(("WARN", "network", f"job boards not reachable here ({e}); fine if CI can reach them"))
    for level, what, msg in results:
        print(f"{level:<4} {what:<9} {msg}")
    return 2 if any(r[0] == "FAIL" for r in results) else 0


def cmd_review(args) -> int:
    from playwright.sync_api import sync_playwright

    from .apply import apply_job

    cfg = load_config()
    tr = Tracker(cfg["paths"]["db"])
    review_cfg = merge(cfg, {"apply": {"auto_submit": False, "headless": False}})
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=False)
        for r in tr.rows("needs_review")[: args.limit]:
            j = job_from_row(r)
            print(f"\n[{r['score']}] {j.company}: {j.title}\n  {j.url}\n  CV: {r['cv_path']}")
            if j.ats in ("greenhouse", "lever", "ashby") and r["cv_path"]:
                print("  prefilled:", apply_job(j, r["cv_path"], review_cfg, browser, keep_open=True).note)
            else:
                browser.new_page().goto(j.url)
            ans = input("  submitted? [y]es / [s]kip / [q]uit: ").strip().lower()
            if ans == "y":
                tr.set_status(j.id, "applied", "submitted by you in review")
            elif ans == "s":
                tr.set_status(j.id, "skipped", "skipped in review")
            for ctx in list(browser.contexts):
                ctx.close()
            if ans == "q":
                break
        browser.close()
    return 0


def cmd_mark(args) -> int:
    Tracker(load_config()["paths"]["db"]).set_status(args.id, args.status, " ".join(args.note))
    return 0


def cmd_validate(args) -> int:
    from .sources import FETCHERS, load_companies

    companies, bad = load_companies(load_config()["paths"]["companies"])
    for b in bad:
        print("INVALID", b)
    broken = 0
    for c in companies:
        try:
            print(f"ok     {c['name']:<18} {c['ats']:<10} {len(FETCHERS[c['ats']](c))} jobs")
        except Exception as e:  # noqa: BLE001
            broken += 1
            print(f"BROKEN {c['name']:<18} {c['ats']:<10} {e}")
    return 1 if broken or bad else 0


def cmd_providers(args) -> int:
    from . import providers

    tr = Tracker(load_config()["paths"]["db"])
    if args.reset:
        if args.reset not in {p.name for p in providers.ALL}:
            print(f"unknown provider {args.reset!r}; one of: " + ", ".join(p.name for p in providers.ALL))
            return 1
        providers.reset(tr, args.reset)
        print(f"{args.reset}: reset to ok")
    for line in providers.status_lines(tr):
        print(line)
    return 0


def cmd_export(args) -> int:
    cfg = load_config()
    print(Tracker(cfg["paths"]["db"]).export_csv(str(Path(cfg["paths"]["out"]) / "tracker.csv")))
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="jobpilot")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--dry-run", action="store_true")
    r.add_argument("--all", action="store_true")
    r.add_argument("--profile", help="run only this profile (by name)")
    d = sub.add_parser("digest")
    d.add_argument("--with-outreach", action="store_true")
    sub.add_parser("doctor")
    sub.add_parser("weekly")
    rh = sub.add_parser("rehearse")
    rh.add_argument("--limit", type=int, default=16)
    ins = sub.add_parser("inspect")
    ins.add_argument("--limit", type=int, default=20)
    ins.add_argument("--company", default="", help="comma-separated company names, any status")
    pr = sub.add_parser("probe")
    pr.add_argument("--limit", type=int, default=15)
    sub.add_parser("profiles")
    it = sub.add_parser("intake", help="read a submitted issue form into me/ (body in $FORM_BODY)")
    it.add_argument("--kind", required=True, choices=["auto", "setup", "answer", "search", "pause", "submit", "add"])
    it.add_argument("--reply", default="out/intake_reply.md")
    bc = sub.add_parser("bank-check")
    bc.add_argument("--cv", help="plain-text copy of your CV to trace every bullet against")
    stt = sub.add_parser("status")
    stt.add_argument("--slot", choices=["night", "morning", "evening"], required=True)
    rv = sub.add_parser("review")
    rv.add_argument("--limit", type=int, default=30)
    m = sub.add_parser("mark")
    m.add_argument("id")
    m.add_argument("status")
    m.add_argument("note", nargs="*")
    sub.add_parser("validate-companies")
    sub.add_parser("export")
    pv = sub.add_parser("providers", help="email finder/verifier health; --reset NAME re-enables one")
    pv.add_argument("--reset", metavar="NAME")
    return ap


COMMANDS = {
    "run": cmd_run,
    "status": cmd_status,
    "weekly": cmd_weekly,
    "probe": cmd_probe,
    "inspect": cmd_inspect,
    "rehearse": cmd_rehearse,
    "profiles": cmd_profiles,
    "bank-check": cmd_bank_check,
    "intake": cmd_intake,
    "digest": cmd_digest,
    "doctor": cmd_doctor,
    "review": cmd_review,
    "mark": cmd_mark,
    "validate-companies": cmd_validate,
    "export": cmd_export,
    "providers": cmd_providers,
}


def main(argv=None) -> int:
    trace.setup_logging()
    args = build_parser().parse_args(argv)
    try:
        return COMMANDS[args.cmd](args)
    except ConfigError as e:
        log.error("configuration problem: %s", e)
        return 2


if __name__ == "__main__":
    sys.exit(main())
