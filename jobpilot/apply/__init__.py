"""Fill (and optionally submit) simple ATS application forms with Playwright.

Safety rules baked in:
- Only Greenhouse, Lever and Ashby hosted forms. Workday/LinkedIn/Naukri are never automated.
- auto_submit is OFF by default: the form is filled, screenshotted and left for you (Tier B).
- Any CAPTCHA, login wall, or required question without a configured answer stops the attempt
  and moves the job to your review queue. Nothing is guessed.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

from .. import trace

log = logging.getLogger(__name__)

FIELD_MAP = {  # selector fragments per ATS -> identity key
    "greenhouse": {
        "first_name": "#first_name",
        "last_name": "#last_name",
        "email": "#email",
        "phone": "#phone",
        "resume": "input[type=file][id*=resume], input[type=file]",
    },
    "lever": {
        "name": "input[name=name]",
        "email": "input[name=email]",
        "phone": "input[name=phone]",
        "current_company": "input[name=org]",
        "linkedin": "input[name='urls[LinkedIn]']",
        "resume": "input[type=file][name=resume]",
    },
    "ashby": {
        "name": "input[name=_systemfield_name]",
        "email": "input[name=_systemfield_email]",
        "phone": "input[type=tel]",
        "resume": "input[type=file]",
    },
}
SUBMIT = {
    "greenhouse": "button:has-text('Submit application'), button:has-text('Submit'), button[type=submit]",
    "lever": "button#btn-submit, button[type=submit]:has-text('Submit')",
    "ashby": "button:has-text('Submit Application'), button[type=submit]",
}
# Bot checks are judged by what is VISIBLE, not by script names in the page source: Greenhouse and
# Ashby load an invisible, score-based reCAPTCHA on nearly every form, which needs no human action.
# Only an interactive challenge (a visible "I'm not a robot" box or a picture puzzle) stops the bot.
CHALLENGE_JS = r"""
() => {
  const vis = (e) => {
    const r = e.getBoundingClientRect(); const s = getComputedStyle(e);
    return r.width > 30 && r.height > 30 && s.visibility !== 'hidden' && s.display !== 'none' && s.opacity !== '0';
  };
  const html = document.documentElement.outerHTML.toLowerCase();
  const out = { scripts: ['recaptcha', 'hcaptcha', 'turnstile'].filter((k) => html.includes(k)),
                invisible: !!document.querySelector('.grecaptcha-badge'), interactive: [], soft: [] };
  for (const f of document.querySelectorAll('iframe')) {
    const src = (f.src || '').toLowerCase();
    if (!src) continue;
    if (src.includes('recaptcha') && src.includes('anchor')) {
      if (src.includes('size=invisible')) out.invisible = true;
      else if (vis(f)) out.interactive.push('recaptcha checkbox');
    } else if (src.includes('recaptcha') && src.includes('bframe')) {
      if (vis(f)) out.interactive.push('recaptcha picture challenge');
    } else if (src.includes('hcaptcha')) {
      if (vis(f) && !src.includes('size=invisible')) out.interactive.push('hcaptcha'); else out.invisible = true;
    } else if (src.includes('challenges.cloudflare.com')) {
      if (vis(f)) out.soft.push('turnstile');
    }
  }
  const text = (document.body ? document.body.innerText : '').toLowerCase();
  const visInput = (e) => { const r = e.getBoundingClientRect(); const st = getComputedStyle(e);
    return r.width > 20 && r.height > 10 && st.visibility !== 'hidden' && st.display !== 'none'; };
  const codeBox = [...document.querySelectorAll('input')].some((i) => visInput(i) &&
      /code|otp|verif/.test((i.name || '') + ' ' + (i.id || '') + ' ' + (i.getAttribute('aria-label') || '') + ' ' + (i.placeholder || '')));
  if (codeBox && /(verification code|enter the code|code (we|was) sent|sent a code|check your email)/.test(text)) {
    out.interactive.push('email verification code');
  }
  return out;
}
"""


class Result:
    def __init__(self, status: str, note: str = "", screenshot: str = "", clicked: bool = False):
        self.status, self.note, self.screenshot = status, note, screenshot
        self.clicked = clicked  # Submit was pressed: never fall back or retry (no double submit)

    def __repr__(self):
        return f"Result({self.status!r}, {self.note!r})"


def _identity_value(key: str, ident: dict) -> str:
    if key == "name":
        return f"{ident['first_name']} {ident['last_name']}"
    return str(ident.get(key, ""))


_SET_SELECT_JS = """(el, ans) => {
  const a = ans.trim().toLowerCase();
  const opts = [...el.options].filter(o => !o.disabled && o.value !== '');
  const pick = opts.find(o => o.text.trim().toLowerCase() === a)
            || opts.find(o => o.text.trim().toLowerCase().startsWith(a))
            || opts.find(o => o.text.trim().toLowerCase().includes(a));
  if (!pick) return false;
  el.value = pick.value; el.dispatchEvent(new Event('change', { bubbles: true })); return true;
}"""


_PICK_OPTION_JS = r"""
(ans) => {  // index of the option that matches the answer; -1 if none (never the first one by default)
  const norm = (t) => (t || '').toLowerCase().replace(/\s+/g, ' ').trim();
  const a = norm(ans), city = norm(ans.split(',')[0]);
  const opts = [...document.querySelectorAll('[role="option"]')].map((o) => norm(o.innerText));
  const esc = (t) => t.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const tests = [(o) => o === a, (o) => new RegExp('^' + esc(a) + '\\b').test(o)];
  if (ans.includes(',') && city.length > 2) tests.push((o) => o.startsWith(city + ','));
  for (const t of tests) { const i = opts.findIndex(t); if (i >= 0) return i; }
  return -1;
}
"""


def _set_value(page, el, ans: str) -> bool:
    """Put an answer into any kind of field: native select, typeahead/combobox, textarea or input."""
    tag = el.evaluate("e => e.tagName.toLowerCase()")
    if tag == "select":
        return bool(el.evaluate(_SET_SELECT_JS, ans))
    role = (el.get_attribute("role") or "").lower()
    auto = (el.get_attribute("aria-autocomplete") or "").lower()
    if role == "combobox" or auto in ("list", "both"):
        typed = ans.split(",")[0].strip()[:40]
        el.click()
        el.fill(typed)
        page.wait_for_timeout(900)
        idx = page.evaluate(_PICK_OPTION_JS, ans)
        if idx is None or idx < 0:
            el.fill("")
            page.keyboard.press("Escape")
            return False  # never guess: no option that matches the answer
        page.query_selector_all('[role="option"]')[idx].click()
        page.wait_for_timeout(400)
        shown = el.evaluate(
            """e => { let b = e; for (let i = 0; i < 5 && b.parentElement; i++) b = b.parentElement;
                     return b.innerText || ''; }"""
        )
        return typed.split()[0].lower() in (shown or "").lower()
    el.fill(ans)
    return True


def _label_text(page, el) -> str:
    return page.evaluate(
        """(e) => {
          const byFor = e.id && document.querySelector(`label[for="${CSS.escape(e.id)}"]`);
          const lab = byFor || e.closest('label');
          const fs = e.closest('fieldset, [role=radiogroup], [role=group]');
          const legend = fs && (fs.querySelector('legend') || fs.querySelector('[id$=label], label'));
          return ((lab && lab.innerText) || (legend && legend.innerText) || e.getAttribute('aria-label') || '').trim();
        }""",
        el,
    )


def _fill_choice_groups(page, answers: dict, market: str, home: str, facts: dict | None, unresolved: dict) -> None:
    """Radio groups whose question the safe rules can answer (e.g. a legal Yes/No by country)."""
    from .answers import facts_answer, resolve

    groups = (
        page.evaluate(
            """() => {
          const seen = {}; const out = [];
          for (const r of document.querySelectorAll('input[type=radio]')) {
            const key = r.name || r.id; if (!key || seen[key]) continue; seen[key] = 1;
            const fs = r.closest('fieldset, [role=radiogroup], [role=group]');
            const q = fs && (fs.querySelector('legend') || fs.querySelector('label, [id$=label]'));
            if (q) out.push({ name: key, question: q.innerText.trim() });
          }
          return out;
        }"""
        )
        or []
    )
    for g in groups:
        question = re.sub(r"\s+", " ", g["question"])
        ans, why = facts_answer(question, facts)
        if ans is None:
            ans, why = resolve(question, answers, market, home)
        if ans is None:
            unresolved[question[:80]] = why
            continue
        ok = page.evaluate(
            """([name, ans]) => {
              const a = ans.trim().toLowerCase();
              for (const r of document.querySelectorAll(`input[type=radio][name="${CSS.escape(name)}"]`)) {
                const lab = (r.id && document.querySelector(`label[for="${CSS.escape(r.id)}"]`)) || r.closest('label');
                const t = ((lab && lab.innerText) || r.value || '').trim().toLowerCase();
                if (t === a || t.startsWith(a + ' ') || t.startsWith(a + ',')) { r.click(); return true; }
              }
              return false;
            }""",
            [g["name"], ans],
        )
        if not ok:
            unresolved[question[:80]] = f"no option matching '{ans}'"


def _tick_consents(page) -> int:
    """Required acknowledgement/consent boxes only (data processing, privacy, terms, 'information is
    accurate'). Never equal-opportunity, marketing or future-jobs boxes. Opt-in: apply.auto_acknowledge."""
    from .answers import CONSENT, NOT_CONSENT
    from .questions import _FACT_NOT_ACK

    ticked = 0
    for cb in page.query_selector_all("input[type=checkbox]"):
        try:
            if cb.is_checked() or cb.evaluate("e => !!e.closest('li.application-question')"):
                continue  # boxes inside a Lever question card are answered by the question rules
            text = re.sub(r"\s+", " ", _label_text(page, cb)).lower()
            required = (
                cb.evaluate(
                    "e => e.required || e.getAttribute('aria-required') === 'true' || !!e.closest('[aria-required=true]')"
                )
                or "*" in text
            )
            if required and CONSENT.search(text) and not NOT_CONSENT.search(text) and not _FACT_NOT_ACK.search(text):
                cb.check()
                ticked += 1
        except Exception:  # noqa: BLE001
            log.debug("could not inspect a checkbox")
    return ticked


def _fill_custom_questions(
    page,
    answers: dict,
    market: str = "india",
    home: str = "india",
    facts: dict | None = None,
    acknowledge: bool = False,
) -> list[str]:
    """Fill every question the safe rules can answer truthfully (facts about you, rules by country,
    your configured answers), then list every REQUIRED field still empty so nothing is submitted
    half-done. Checkboxes are only ticked when they are required consents and acknowledge is on."""
    from .answers import UNFILLED_REQUIRED_JS, facts_answer, resolve

    unresolved: dict[str, str] = {}
    for lab in page.query_selector_all("label"):
        text = re.sub(r"\s+", " ", (lab.inner_text() or "")).strip()
        if not text:
            continue
        target_id = lab.get_attribute("for")
        # ids on real ATS forms often start with a digit ("31933", UUIDs), which is invalid after "#":
        # match by attribute instead, which accepts any id
        el = (
            page.query_selector(f'[id="{target_id}"]')
            if target_id and re.fullmatch(r"[\w:.-]+", target_id)
            else lab.query_selector("input, textarea, select")
        )
        if el is None:
            continue
        typ = (el.get_attribute("type") or "").lower()
        if typ in ("file", "hidden", "checkbox", "radio"):
            continue
        try:
            if el.input_value():
                continue
        except Exception:  # noqa: BLE001
            log.debug("could not read value for %s", text[:40])
        ans, why = facts_answer(text, facts)
        if ans is None:
            ans, why = resolve(text, answers, market, home)
        if ans is None:
            unresolved[text[:80]] = why
            continue
        try:
            if not _set_value(page, el, ans):
                unresolved[text[:80]] = f"no option matching '{ans[:30]}'"
        except Exception:  # noqa: BLE001
            unresolved[text[:80]] = "could not set the answer"
    _fill_choice_groups(page, answers, market, home, facts, unresolved)
    if acknowledge:
        _tick_consents(page)
    missing = page.evaluate(UNFILLED_REQUIRED_JS) or []
    out = []
    for m in missing:
        reason = next((w for t, w in unresolved.items() if t.startswith(m[:30]) or m.startswith(t[:30])), "")
        out.append(f"{m} ({reason})" if reason else m)
    return out


CONFIRM_PHRASES = (
    "application submitted",
    "received your application",
    "thanks for applying",
    "thank you for applying",
    "application has been received",
    "successfully submitted",
    "thank you for your application",
    "we have received your application",
)
_CONFIRM_JS = """(phrases) => {
  const t = document.body ? document.body.innerText.toLowerCase() : '';
  return phrases.filter(p => t.includes(p));
}"""
_FORM_JS = "() => !!document.querySelector('form input[type=file], form textarea, form input[type=email]')"
_INVALID_JS = """() => [...document.querySelectorAll('[aria-invalid=\"true\"], .field-error, .error-message, .error')]
  .filter(e => (e.offsetWidth || e.offsetHeight)).length"""


def _confirmed(page, before_url: str, before_phrases: list[str]) -> tuple[bool, str]:
    """Success needs evidence that appeared AFTER clicking submit: a new confirmation phrase, or the
    form gone with a confirmation phrase present. A phrase already on the page beforehand doesn't count."""
    for _ in range(8):
        page.wait_for_timeout(1000)
        now = page.evaluate(_CONFIRM_JS, list(CONFIRM_PHRASES))
        new = [p for p in now if p not in before_phrases]
        form_gone = not page.evaluate(_FORM_JS)
        if new or (now and (form_gone or page.url != before_url)):
            return True, f"confirmation: '{(new or now)[0]}'"
    if page.evaluate(_INVALID_JS):
        return False, "validation errors after submit: the form rejected some answers"
    return False, "submitted but no confirmation seen, check screenshot"


def find_submit(page, ats: str):
    """The first VISIBLE submit button. Lever pages carry a hidden duplicate first in page order, and
    clicking that one waits 30 s and fails (Onehouse)."""
    buttons = []
    for sel in SUBMIT[ats].split(", "):  # in priority order: the form's own button before generic ones
        try:
            buttons += [b for b in page.query_selector_all(sel) if b not in buttons]
        except Exception as e:  # noqa: BLE001
            log.debug("submit selector %s failed: %s", sel, e)
    for b in buttons:
        try:
            if b.is_visible() and b.is_enabled():
                return b
        except Exception as e:  # noqa: BLE001 - detached while we looked
            log.debug("submit candidate gone: %s", e)
    for b in buttons:  # below the fold: scroll, then look again
        try:
            b.scroll_into_view_if_needed(timeout=3000)
            if b.is_visible() and b.is_enabled():
                return b
        except Exception as e:  # noqa: BLE001
            log.debug("submit candidate not scrollable: %s", e)
    return None


def click_submit(btn) -> tuple[bool, str]:
    """(clicked, problem). A trial click first checks the button can be pressed WITHOUT pressing it, so
    "not clickable" really means nothing was sent. The real click then doesn't wait for the page to
    navigate: a slow upload after a real click must never look like "never clicked"."""
    try:
        btn.scroll_into_view_if_needed(timeout=5000)
        btn.click(trial=True, timeout=10000)
    except Exception as e:  # noqa: BLE001
        return False, f"submit button not clickable (hidden or covered): {type(e).__name__}"
    try:
        btn.click(no_wait_after=True, timeout=10000)
    except Exception as e:  # noqa: BLE001 - it may have gone through: treat as pressed
        return True, f"submitted? the click raised {type(e).__name__}: check your inbox before applying again"
    return True, ""


def _open_form(page, job) -> None:
    url = job.url
    if job.ats == "lever" and not url.rstrip("/").endswith("/apply"):
        url = url.rstrip("/") + "/apply"
    page.goto(url, wait_until="domcontentloaded", timeout=45000)
    page.wait_for_timeout(1500)
    if job.ats == "ashby":
        tab = page.query_selector("a:has-text('Application'), button:has-text('Apply')")
        if tab:
            tab.click()
            page.wait_for_timeout(1200)


_FILE_LABELS_JS = r"""
() => [...document.querySelectorAll('input[type=file]')].map((el) => {
  const lab = el.id && document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
  let box = el.parentElement, text = (lab && lab.innerText) || el.getAttribute('aria-label') || el.name || el.id || '';
  for (let i = 0; i < 4 && box && text.length < 4; i++, box = box.parentElement) text = box.innerText || text;
  for (let i = 0; i < 6 && box && !/resume|résumé|\bcv\b|curriculum|cover|autofill/i.test(text); i++, box = box.parentElement)
    text = box.innerText || text;
  return (text || '').replace(/\s+/g, ' ').slice(0, 120);
})
"""
_MISSING_MARKUP_JS = r"""
() => {  // the employer's form markup (no candidate data) for required fields still empty, to debug the filler
  const out = [];
  document.querySelectorAll('input, select, textarea').forEach((el) => {
    const t = (el.getAttribute('type') || '').toLowerCase();
    if (['hidden', 'submit', 'button', 'file'].includes(t)) return;
    const req = el.required || el.getAttribute('aria-required') === 'true';
    if (!req || (t === 'checkbox' || t === 'radio' ? el.checked : String(el.value || '').trim())) return;
    const box = el.closest('.field, .select, [class*=question], [class*=field], div') || el;
    out.push(box.outerHTML.replace(/<svg[\s\S]*?<\/svg>/g, '<svg/>').replace(/\s+/g, ' ').slice(0, 600));
  });
  return out.slice(0, 8);
}
"""
_RESUME = re.compile(r"resum|résumé|\bcv\b|curriculum", re.I)
_NOT_RESUME = re.compile(r"autofill|auto-fill|cover letter|transcript|portfolio", re.I)


def _resume_indexes(labels: list[str]) -> list[int]:
    """Which file inputs are really the CV field. Ashby puts an 'autofill from resume' box first;
    filling that one leaves the real Resume field empty."""
    hits = [i for i, t in enumerate(labels) if _RESUME.search(t) and not _NOT_RESUME.search(t)]
    return hits or [i for i, t in enumerate(labels) if not _NOT_RESUME.search(t)][:1]


def _resume_inputs(page) -> list:
    try:
        labels = page.evaluate(_FILE_LABELS_JS) or []
        inputs = page.query_selector_all("input[type=file]")
    except Exception:  # noqa: BLE001
        return []
    return [inputs[i] for i in _resume_indexes(labels) if i < len(inputs)]


def _fill_identity(page, job, ident: dict, cv_path: str | None) -> list[str]:
    found = []
    for key, sel in FIELD_MAP[job.ats].items():
        el = page.query_selector(sel)
        if el is None:
            continue
        found.append(key)
        if key == "resume":
            if cv_path:
                for target in _resume_inputs(page) or [el]:
                    target.set_input_files(cv_path)
        else:
            el.fill(_identity_value(key, ident))
    page.wait_for_timeout(800)
    return found


def challenge(page) -> dict:
    try:
        return page.evaluate(CHALLENGE_JS) or {}
    except Exception:  # noqa: BLE001
        return {}


def apply_job(job, cv_path: str, cfg: dict, browser, keep_open: bool = False) -> Result:
    from ..config import home_token
    from .answers import host_allowed

    if job.ats not in FIELD_MAP:
        return Result("needs_review", f"{job.ats} forms are not automated")
    if not host_allowed(job.url, job.ats):
        return Result("needs_review", f"{job.ats}: host not on the allow-list, submit yourself")
    shots = Path(cfg["apply"]["screenshot_dir"])
    shots.mkdir(parents=True, exist_ok=True)
    shot = str(shots / f"{job.id}.png")
    ident, answers = cfg["identity"], cfg["answers"]
    if cfg.get("_ctx") is not None and job.ats in ("greenhouse", "ashby", "lever"):
        from .schema import apply_with_schema

        try:
            res = apply_with_schema(job, cv_path, cfg, browser, cfg["_ctx"], shot)
        except Exception as e:  # noqa: BLE001 - raised before any Submit click (clicks are caught inside)
            if getattr(job, "_submit_pressed", False):  # guard: never report a pressed Submit as "before submit"
                return Result("needs_review", f"submitted? error after Submit: {type(e).__name__}", shot, clicked=True)
            log.info("schema apply failed for %s before submit: %s", job.company, e)
            return Result("needs_review", f"form fill error before submit: {type(e).__name__}: {str(e)[:100]}", shot)
        if res is not None:
            return res
        trace.event(job, "form", "no schema", "published question list not readable: matching labels on the page")
    page = browser.new_page()
    try:
        _open_form(page, job)
        ch = challenge(page)
        if ch.get("interactive") and cfg["apply"]["stop_on_captcha"]:
            page.screenshot(path=shot, full_page=True)
            return Result("needs_review", "captcha challenge shown: " + ", ".join(ch["interactive"]), shot)
        found = _fill_identity(page, job, ident, cv_path)
        if not found:
            page.screenshot(path=shot, full_page=True)
            return Result("needs_review", f"no application form on the page ({page.url[:90]})", shot)
        home = home_token(cfg)
        missing = _fill_custom_questions(
            page, answers, job.market or home, home, cfg.get("_facts"), bool(cfg["apply"].get("auto_acknowledge"))
        )
        trace.event(
            job,
            "form",
            "read",
            f"{job.ats}, label matching: {len(found)} contact/CV fields, {len(missing)} required left empty",
            ats=job.ats,
            fields_found=found,
            missing=len(missing),
        )
        page.screenshot(path=shot, full_page=True)
        if missing:
            return Result("needs_review", "unanswered required: " + " | ".join(missing[:4]), shot)
        if not cfg["apply"]["auto_submit"]:
            return Result("needs_review", "filled, waiting for your submit (auto_submit off)", shot)
        btn = find_submit(page, job.ats)
        if btn is None:
            return Result("needs_review", "submit button not found", shot)
        before_url = page.url
        before_phrases = page.evaluate(_CONFIRM_JS, list(CONFIRM_PHRASES))
        job._submit_pressed = True  # noqa: SLF001 - read by the pipeline's browser-restart path
        clicked, problem = click_submit(btn)
        if not clicked:
            job._submit_pressed = False  # noqa: SLF001 - the trial click showed nothing was sent
            return Result("needs_review", problem, shot)
        trace.event(job, "submit", "clicked")
        if problem:
            return Result("needs_review", problem, shot, clicked=True)
        try:  # from here on the job is never retried automatically (no double submit)
            ok, why = _confirmed(page, before_url, before_phrases)
            page.screenshot(path=shot, full_page=True)
            if not ok:
                after = challenge(page)
                if after.get("interactive"):
                    return Result(
                        "needs_review",
                        "submitted? captcha challenge shown after submit: " + ", ".join(after["interactive"]),
                        shot,
                        clicked=True,
                    )
        except Exception as e:  # noqa: BLE001 - the page navigates away after a successful submit
            return Result(
                "needs_review", f"submitted, confirmation unreadable ({type(e).__name__})", shot, clicked=True
            )
        return Result("applied" if ok else "needs_review", why, shot, clicked=True)
    except Exception as e:  # noqa: BLE001
        try:
            page.screenshot(path=shot, full_page=True)
        except Exception as shot_err:  # noqa: BLE001
            log.debug("screenshot after failure also failed: %s", shot_err)
        return Result("failed", f"{type(e).__name__}: {str(e)[:120]}", shot)
    finally:
        if not keep_open:
            try:
                page.close()
            except Exception as e:  # noqa: BLE001 - a dead browser must not hide a Submit that happened
                log.debug("page close failed: %s", e)


def probe_job(job, cfg: dict, browser) -> dict:
    """Open a real application form and report what's on it, WITHOUT uploading or submitting:
    bot checks (scripts vs visible challenges), which identity fields exist, which required
    questions the safe answer rules can't fill, and whether a submit button is present."""
    from ..config import home_token
    from .answers import host_allowed

    out = {"company": job.company, "title": job.title, "url": job.url, "ats": job.ats}
    if job.ats not in FIELD_MAP or not host_allowed(job.url, job.ats):
        return {**out, "error": "not an automated form host"}
    page = browser.new_page()
    try:
        _open_form(page, job)
        out["challenge"] = challenge(page)
        out["fields_found"] = _fill_identity(page, job, cfg.get("identity") or {}, None)
        home = home_token(cfg)
        out["missing_required"] = _fill_custom_questions(
            page,
            cfg.get("answers") or {},
            job.market or home,
            home,
            cfg.get("_facts"),
            bool(cfg["apply"].get("auto_acknowledge")),
        )
        out["submit_button"] = page.query_selector(SUBMIT[job.ats]) is not None
        file_labels = page.evaluate(_FILE_LABELS_JS) or []
        out["resume_target"] = [file_labels[k] for k in _resume_indexes(file_labels)]
        out["markup"] = page.evaluate(_MISSING_MARKUP_JS)
    except Exception as e:  # noqa: BLE001
        out["error"] = f"{type(e).__name__}: {str(e)[:120]}"
    finally:
        page.close()
    return out
