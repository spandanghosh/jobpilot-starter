"""Schema-driven form filling for Greenhouse and Ashby.

Both platforms publish the exact questions of an application form: Greenhouse through its public
board API, Ashby in the data its own page loads. jobpilot reads that schema, answers every question
from a known source (questions.answer), fills each field by its stable id, and submits only when every
required question has an answer. Anything it can't answer truthfully holds the job for you; a question
asking for experience your CV doesn't show marks the job as not a fit.
"""

from __future__ import annotations

import datetime as _dt
import logging
import dataclasses
import re
from collections import Counter
from pathlib import Path

from .. import trace
from ..http import get_json
from .questions import Answer, Context, Question, answer, norm

log = logging.getLogger(__name__)

GH_KINDS = {
    "input_text": "text",
    "textarea": "longtext",
    "multi_value_single_select": "single",
    "multi_value_multi_select": "multi",
    "input_file": "file",
}
ASHBY_KINDS = {
    "String": "text",
    "LongText": "longtext",
    "Email": "email",
    "Phone": "phone",
    "Date": "date",
    "Boolean": "bool",
    "ValueSelect": "single",
    "MultiValueSelect": "multi",
    "Location": "location",
    "File": "file",
    "Number": "number",
}


# ------------------------------------------------------------------------------------------ schemas
def greenhouse_ref(url: str, slug: str | None) -> tuple[str, str] | None:
    m = re.search(r"/jobs/(\d+)", url or "") or re.search(r"gh_jid=(\d+)", url or "")
    return (slug, m.group(1)) if (m and slug) else None


def greenhouse_schema(slug: str, job_id: str, fetch=get_json) -> list[Question]:
    data = fetch(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{job_id}", params={"questions": "true"})
    out: list[Question] = []
    for section in ("questions", "location_questions", "compliance", "demographic_questions"):
        items = (data or {}).get(section) or []
        if isinstance(items, dict):
            items = items.get("questions") or []
        for q in items:
            for f in q.get("fields") or []:
                kind = GH_KINDS.get(f.get("type", ""))
                name = (f.get("name") or "").removesuffix("[]")
                if not kind or not name:
                    continue
                out.append(
                    Question(
                        key=name,
                        label=q.get("label", ""),
                        kind=kind,
                        required=bool(q.get("required")),
                        choices=[v.get("label", "") for v in (f.get("values") or [])],
                        values=[str(v.get("value", "")) for v in (f.get("values") or [])],
                    )
                )
    return out


def ashby_schema(bodies: list[dict]) -> list[Question]:
    for body in bodies:
        form = (((body or {}).get("data") or {}).get("jobPosting") or {}).get("applicationForm") or {}
        out = []
        for sec in form.get("sections") or []:
            for fe in sec.get("fieldEntries") or []:
                fd = fe.get("field") or {}
                kind = ASHBY_KINDS.get(fd.get("type", ""))
                if not kind or not fd.get("path"):
                    continue
                out.append(
                    Question(
                        key=fd["path"],
                        label=fd.get("title", ""),
                        kind=kind,
                        required=bool(fe.get("isRequired")),
                        choices=[v.get("label", "") for v in (fd.get("selectableValues") or [])],
                    )
                )
        if out:
            return out
    return []


LEVER_CARDS_JS = r"""
() => {  // Lever's custom question cards, read from the page (employer markup only)
  const clean = (t) => (t || '').replace(/[\u2731*]/g, ' ').replace(/\s+/g, ' ').trim();
  const out = [];
  for (const li of document.querySelectorAll('li.application-question')) {
    const inputs = [...li.querySelectorAll('[name^="cards["]')].filter((e) => !/baseTemplate/.test(e.name));
    if (!inputs.length) continue;
    const el = inputs[0];
    const label = clean((li.querySelector('.application-label .text') || li.querySelector('.application-label') || {}).innerText);
    const required = !!li.querySelector('.required, .required-field') || inputs.some((e) => e.required);
    let kind = 'text';
    if (el.tagName === 'TEXTAREA') kind = 'longtext';
    else if (el.tagName === 'SELECT') kind = 'single';
    else if (el.type === 'radio') kind = 'single';
    else if (el.type === 'checkbox') kind = inputs.length > 1 ? 'multi' : 'bool';
    const choices = el.tagName === 'SELECT'
      ? [...el.options].map((o) => clean(o.text)).filter((t) => t && !/^select/i.test(t))
      : (kind === 'single' || kind === 'multi') ? inputs.map((e) => clean(e.value)) : [];
    out.push({ key: el.name, label, kind, required, choices });
  }
  const loc = document.querySelector('input[name="location"]');
  if (loc && (loc.required || loc.closest('.required-field')))
    out.push({ key: 'location', label: 'Current location', kind: 'location', required: true, choices: [] });
  return out;
}
"""
LEVER_NO_FORM = re.compile(r"couldn.t find anything here|posting .{0,40}(closed|removed)|404", re.I)


_COOKIE_JS = r"""
() => {  // decline non-essential cookies on a visible consent banner; returns what was clicked
  const words = /^(deny|reject|reject all|decline|necessary only|only necessary|refuse)$/i;
  for (const b of document.querySelectorAll('button, a[role=button]')) {
    const r = b.getBoundingClientRect();
    if (r.width > 0 && r.height > 0 && words.test((b.innerText || '').trim()) && !b.closest('li.application-question')) {
      b.click(); return (b.innerText || '').trim();
    }
  }
  return '';
}
"""


def dismiss_cookies(page) -> str:
    """Decline a cookie banner so it can't cover the form's Submit button (privacy-first choice)."""
    try:
        clicked = page.evaluate(_COOKIE_JS) or ""
        if clicked:  # Lever's banner is a tiny form of its own: let a reload settle before reading the page
            page.wait_for_timeout(500)
            page.wait_for_load_state("domcontentloaded", timeout=10000)
        return clicked
    except Exception as e:  # noqa: BLE001
        log.debug("cookie banner: %s", e)
        return ""


def lever_schema(page) -> list[Question]:
    rows = page.evaluate(LEVER_CARDS_JS) or []
    return [
        Question(key=r["key"], label=r["label"], kind=r["kind"], required=r["required"], choices=r["choices"])
        for r in rows
    ]


def _lever_fill(page, q: Question, a: Answer, cv_path: str) -> bool:
    key = q.key.replace('"', '\\"')
    if q.kind == "location":
        el = page.query_selector('input[name="location"]')
        if el is None:
            return False
        city = str(a.value).split(",")[0].strip()
        el.fill(city)
        page.wait_for_timeout(1500)
        for opt in page.query_selector_all(
            "[class*=dropdown-results] div, [class*=dropdown-location] div, [role=option]"
        ):
            try:
                if opt.is_visible() and norm(opt.inner_text()).startswith(norm(city)):
                    opt.click(timeout=3000)
                    break
            except Exception as e:  # noqa: BLE001
                log.debug("location option not clickable: %s", e)
        chosen = page.query_selector('input[name="selectedLocation"], #selected-location')
        if chosen is not None:  # Lever keeps the picked place in a hidden field: empty means nothing chosen
            return bool((chosen.input_value() or "").strip())
        return bool(el.input_value())
    els = page.query_selector_all(f'[name="{key}"]')
    if not els:
        return False
    el = els[0]
    if q.kind in ("text", "longtext"):
        el.fill(str(a.value))
        return True
    if el.evaluate("e => e.tagName") == "SELECT":
        el.select_option(label=str(a.value), timeout=3000)
        return True
    wanted = a.value if isinstance(a.value, list) else [a.value]
    if q.kind == "bool":
        if str(a.value).lower() in ("yes", "true", "1") and not el.is_checked():
            el.check()
        return True
    hit = 0
    for e in els:
        if norm(e.get_attribute("value") or "") in {norm(str(w)) for w in wanted}:
            e.check()
            hit += 1
    return hit > 0


# ------------------------------------------------------------------------------------------ plan
_PAY_QUESTION = re.compile(
    r"salary|compensation|\bctc\b|\bpay\b|pay (range|expectation)|remuneration|\bpackage\b|\blpa\b|stipend|"
    r"\bwage|earning"
)


def plan(questions: list[Question], ctx: Context) -> tuple[list[tuple[Question, Answer]], list[str], list[str]]:
    """(fills, questions_for_you, not_a_fit_reasons). Optional questions without an answer are left blank."""
    fills, need, nofit = [], [], []
    for q in questions:
        if not q.required and _PAY_QUESTION.search(norm(q.label)):
            continue  # pay (current or expected) is shared only where the form insists: optional ones stay empty
        a = answer(q, ctx)
        if a.ok:
            fills.append((q, a))
        elif a.not_a_fit and q.required:
            nofit.append(a.reason)
        elif q.required and not a.reason.startswith("optional"):
            need.append(a.reason)
    return fills, need, nofit


# ------------------------------------------------------------------------------------------ fillers
_OPT_JS = r"""
([prefix, want, country]) => {  // index of the react-select option whose text matches; -1 if none
  const n = (t) => (t || '').replace(/[*\u00a0]/g, ' ').replace(/\s+/g, ' ').trim().toLowerCase();
  const opts = [...document.querySelectorAll(`[id^="${prefix}"]`)].filter((o) => /-option-\d+$/.test(o.id));
  const w = n(want);
  let i = opts.findIndex((o) => n(o.innerText) === w);
  if (i < 0 && country)
    i = opts.findIndex((o) => n(o.innerText).startsWith(w) && n(o.innerText).includes(n(country)));
  if (i < 0) { const hits = opts.map((o, k) => [k, n(o.innerText)]).filter(([, t]) => t.startsWith(w));
               if (hits.length === 1) i = hits[0][0]; }
  return i < 0 ? -1 : opts[i].id;
}
"""


_SHOWN_JS = r"""
(id) => {  // the text react-select shows as chosen, read from the control around the input
  const el = document.getElementById(id); if (!el) return '';
  let b = el; for (let i = 0; i < 4 && b.parentElement; i++) b = b.parentElement;
  const sv = b.querySelector('[class*=single-value], [class*=singleValue], [class*=multi-value__label]');
  return (sv ? sv.innerText : '').trim();
}
"""


def _react_select(page, key: str, value: str) -> bool:
    """Greenhouse react-select: type, move the highlight onto the exact option, Tab to choose, read back."""
    el = page.query_selector(f'[id="{key}"]')
    if el is None:
        log.info("select %s: no element", key)
        return False
    if el.evaluate("e => e.tagName") == "SELECT":
        from . import _SET_SELECT_JS

        return bool(el.evaluate(_SET_SELECT_JS, value))
    is_loc = key == "candidate-location"
    city = value.split(",")[0].strip()
    country = value.split(",")[-1].strip() if "," in value else ""
    typed = city if (is_loc or key == "country") else value[:40]
    el.click()
    el.fill("")
    page.keyboard.type(typed, delay=25)
    page.wait_for_timeout(1500 if is_loc else 700)
    target = page.evaluate(
        _OPT_JS, [f"react-select-{key}-option-", typed if (is_loc or key == "country") else value, country]
    )
    if not target or target == -1:
        seen = page.eval_on_selector_all(
            f'[id^="react-select-{key}-option-"]', "os => os.map(o => o.innerText.trim()).slice(0, 6)"
        )
        log.info("select %s: no option matching %r among %s", key, typed, seen)
        page.keyboard.press("Escape")
        return False
    for _ in range(40):
        if el.get_attribute("aria-activedescendant") == target:
            break
        page.keyboard.press("ArrowDown")
    else:
        log.info("select %s: could not highlight %s", key, target)
        page.keyboard.press("Escape")
        return False
    page.keyboard.press("Tab")  # react-select: Tab chooses the highlighted option
    page.wait_for_timeout(300)
    shown = page.evaluate(_SHOWN_JS, key)
    want_dial = {
        "india": "+91",
        "united states": "+1",
        "united kingdom": "+44",
        "germany": "+49",
        "netherlands": "+31",
    }.get(norm(typed))
    ok = bool(shown) and (
        norm(shown).startswith(norm(typed))
        or norm(typed) in norm(shown)
        or (key == "country" and want_dial is not None and want_dial in shown)
    )
    if not ok:
        log.info("select %s: chose %s but control shows %r", key, target, shown)
    return ok


def _gh_fill(page, q: Question, a: Answer, cv_path: str) -> bool:
    if a.value == "__CV__" and not cv_path:
        return True  # rehearsal: nothing is uploaded
    if a.value == "__CV__":
        el = page.query_selector('input[type=file][id="resume"]') or page.query_selector("input[type=file]")
        if el is None:
            return False
        el.set_input_files(cv_path)
        return True
    if q.key == "phone":
        ok = True
        if page.query_selector('[id="country"]'):
            country = a.source and _phone_country(a.value)
            ok = bool(country) and _react_select(page, "country", country)
        el = page.query_selector('[id="phone"]')
        if el is None:
            return False
        el.fill(_national(a.value))
        return ok
    if q.key == "location" and page.query_selector('[id="candidate-location"]'):
        return _react_select(page, "candidate-location", str(a.value))
    if q.kind in ("single", "multi"):
        vals = a.value if isinstance(a.value, list) else [a.value]
        if q.kind == "multi" and q.values and not page.query_selector(f'[id="{q.key}"]'):
            for v in vals:  # Greenhouse checkbox group: input#question_N[]_<option value>
                try:
                    vid = q.values[q.choices.index(str(v))]
                except (ValueError, IndexError):
                    return False
                box = page.query_selector(f'input[type=checkbox][id="{q.key}[]_{vid}"]')
                if box is None:
                    return False
                if not box.is_checked():
                    box.check()
                if not box.is_checked():
                    return False
            return True
        return all(_react_select(page, q.key, str(v)) for v in vals)
    el = page.query_selector(f'[id="{q.key}"]') or page.query_selector(f'[name="{q.key}"]')
    if el is None:
        return False
    el.fill(str(a.value))
    return True


_DIAL = {"91": "India", "1": "United States", "44": "United Kingdom", "49": "Germany", "31": "Netherlands"}


def _same_date(shown: str, d: _dt.date) -> bool:
    nums = [int(x) for x in re.findall(r"\d+", shown or "")]
    return d.year in nums and d.day in nums and (d.month in nums or d.strftime("%b").lower() in shown.lower())


def _phone_country(phone: str) -> str:
    m = re.match(r"\s*\+(\d{1,3})", str(phone or ""))
    return _DIAL.get(m.group(1), "") if m else ""


def _national(phone: str) -> str:
    p = str(phone or "").strip()
    m = re.match(r"\+(91|1|44|49|31)[\s-]?(.*)", p)
    return m.group(2).strip() if m else p


def _ashby_box(page, key: str):
    box = page.query_selector(f'[data-field-path="{key}"]')
    if box:
        return box
    lab = page.query_selector(f'label[for="{key}"]')
    if lab:
        h = lab.evaluate_handle("l => l.closest('fieldset, .ashby-application-form-field-entry') || l.parentElement")
        return h.as_element()
    return None


def _click_text(box, text: str, selector: str) -> bool:
    want = norm(text)
    for el in box.query_selector_all(selector):
        if norm(el.inner_text()) == want:
            el.click()
            return True
    return False


def _ashby_fill(page, q: Question, a: Answer, cv_path: str) -> bool:  # noqa: C901
    if a.value == "__CV__" and not cv_path:
        return True  # rehearsal: nothing is uploaded
    if a.value == "__CV__":
        el = page.query_selector('input[type=file][id="_systemfield_resume"]')
        if el is None:
            from . import _resume_inputs

            found = _resume_inputs(page)
            el = found[0] if found else None
        if el is None:
            return False
        el.set_input_files(cv_path)
        page.wait_for_timeout(1500)
        return True
    box = _ashby_box(page, q.key)
    if q.kind in ("text", "longtext", "email", "phone", "number"):
        el = page.query_selector(f'[id="{q.key}"]') or (box and box.query_selector("input, textarea"))
        if el is None:
            return False
        el.fill(str(a.value))
        return True
    if box is None:
        return False
    if q.kind == "bool":
        return _click_text(box, str(a.value), "button, label, [role=radio]")
    if q.kind == "single":
        if _click_text(box, str(a.value), "label"):
            return True
        combo = box.query_selector("[role=combobox], select")
        return bool(combo) and _combo_pick(page, combo, str(a.value))
    if q.kind == "multi":
        vals = a.value if isinstance(a.value, list) else [a.value]
        return all(_click_text(box, str(v), "label") for v in vals)
    if q.kind == "location":
        combo = box.query_selector("[role=combobox], input")
        return bool(combo) and _combo_pick(page, combo, str(a.value), prefix_only=True)
    if q.kind == "date":
        el = box.query_selector("input")
        if el is None:
            return False
        d = _dt.date.fromisoformat(str(a.value))
        for fmt in ("%m/%d/%Y", "%Y-%m-%d", "%d/%m/%Y"):
            el.click()
            el.fill(d.strftime(fmt))
            page.keyboard.press("Tab")  # never Enter: it can submit the form
            page.wait_for_timeout(600)
            el = box.query_selector("input") or el
            if _same_date(el.input_value(), d):  # the picker kept (re-rendered) the date
                return True
        return False
    return False


def _combo_pick(page, combo, value: str, prefix_only: bool = False) -> bool:
    if _combo_pick_once(page, combo, value, prefix_only):
        return True
    aka = {"Bengaluru": "Bangalore", "Bangalore": "Bengaluru", "Gurugram": "Gurgaon", "Mumbai": "Bombay"}
    city = value.split(",")[0].strip()
    return prefix_only and city in aka and _combo_pick_once(page, combo, value.replace(city, aka[city]), True)


def _combo_pick_once(page, combo, value: str, prefix_only: bool = False) -> bool:
    city = value.split(",")[0].strip()
    combo.click()
    combo.fill("")
    page.keyboard.type(city if prefix_only else value[:40], delay=60)  # real keystrokes start the search
    page.wait_for_timeout(2500 if prefix_only else 800)
    want = norm(city if prefix_only else value)
    opts = page.query_selector_all(
        '[role=option], [role=listbox] li, [class*="option"]:not(select):not(option), [class*="Option"], '
        '[class*="suggestion"], [class*="result"] li'
    )
    for o in opts:
        t = norm(o.inner_text())
        if t == want or (prefix_only and t.startswith(want)):
            o.click()
            page.wait_for_timeout(400)
            return True
    around = combo.evaluate(
        r"""e => { let b = e; for (let i = 0; i < 5 && b.parentElement; i++) b = b.parentElement;
               return b.outerHTML.replace(/<svg[\s\S]*?<\/svg>/g, '').replace(/class="[^"]*"/g, '')
                                 .replace(/\s+/g, ' ').slice(0, 1400); }"""
    )
    log.info(
        "combo %r: no option among %s | around input: %s", want, [norm(o.inner_text())[:40] for o in opts[:6]], around
    )
    page.keyboard.press("Escape")
    return False


_AFTER_SUBMIT_JS = r"""
() => {
  const vis = (e) => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
  const errs = [...document.querySelectorAll('[role=alert], [class*=error], [class*=Error], [aria-invalid=true]')]
    .filter(vis).map((e) => (e.innerText || e.getAttribute('aria-label') || e.id || '').trim()).filter(Boolean);
  return { url: location.href, text: (document.body.innerText || '').replace(/\s+/g, ' ').slice(0, 700),
           errors: [...new Set(errs)].slice(0, 8) };
}
"""


def after_submit_report(page) -> str:
    """What the page shows after Submit (emails, phone numbers and codes masked), for the run log."""
    from . import challenge

    try:
        info = page.evaluate(_AFTER_SUBMIT_JS)
        ch = challenge(page)
    except Exception as e:  # noqa: BLE001
        return f"after-submit page unreadable: {type(e).__name__}"

    return trace.current().mask(
        f"url={info['url'][:120]} challenge={ch} errors={info['errors']} text={info['text'][:500]}"
    )


def fill_leftover_selects(page, ctx: Context, done: set) -> list[str]:
    """Required Greenhouse dropdowns on the page but not in the published question list (e.g. equal-
    opportunity questions). Answered by the same rules; EEO gets the 'decline to say' option."""
    out = []
    for el in page.query_selector_all('input[role=combobox][aria-required="true"]'):
        key = el.get_attribute("id") or ""
        if not key or key in ("country", "candidate-location") or page.evaluate(_SHOWN_JS, key):
            continue
        label = page.evaluate(
            "(id) => { const e = document.getElementById(id); const l = e.getAttribute('aria-labelledby');"
            " const n = l && document.getElementById(l.split(' ')[0]); return n ? n.innerText : ''; }",
            key,
        )
        if not label or norm(label)[:40] in done:
            continue
        el.click()
        page.wait_for_timeout(500)
        choices = page.eval_on_selector_all(
            f'[id^="react-select-{key}-option-"]', "os => os.map(o => o.innerText.trim())"
        )
        page.keyboard.press("Escape")
        a = answer(Question(key, label, "single", True, choices), ctx)
        if a.ok and _react_select(page, key, str(a.value)):
            done.add(norm(label)[:40])
            out.append(f"{label[:60]} = {a.value} [{a.source}]")
    return out


def fill_all(page, ats: str, fills: list[tuple[Question, Answer]], cv_path: str) -> list[str]:
    """Fill every planned answer; return the labels that could not be set on the page."""
    failed = []
    filler = {"greenhouse": _gh_fill, "lever": _lever_fill}.get(ats, _ashby_fill)
    order = sorted(fills, key=lambda qa: 0 if qa[1].value == "__CV__" else 1)  # Ashby autofills from the CV
    for q, a in order:
        try:
            ok = filler(page, q, a, cv_path)
        except Exception as e:  # noqa: BLE001
            log.info("fill failed for %s: %s", q.label[:60], e)
            ok = False
        if not ok and q.required:
            shown = "" if a.source == "your contact details" else f" (could not set '{str(a.value)[:30]}')"
            failed.append(f"{q.label[:80]}{shown or ' (could not set)'}")
    return failed


def answer_log(fills: list[tuple[Question, Answer]]) -> str:
    """What was answered and from where, for the run report (contact values left out)."""
    rows = []
    for q, a in fills:
        if a.source == "your contact details" or a.value == "__CV__":
            continue
        rows.append(f"{q.label[:70]} = {str(a.value)[:80]} [{a.source}]")
    return " ; ".join(rows)


def save_answers(path: Path, job_id: str, fills: list[tuple[Question, Answer]]) -> None:
    import json

    path.mkdir(parents=True, exist_ok=True)
    data = [
        {"q": q.label, "a": a.value if a.value != "__CV__" else "CV", "source": a.source}
        for q, a in fills
        if a.source != "your contact details"
    ]
    (path / f"{job_id}.answers.json").write_text(json.dumps(data, indent=1, default=str))


# ------------------------------------------------------------------------------------------ context
def _bank_text(bank: dict) -> str:
    parts = []
    for e in bank.get("experience") or []:
        parts.append(str(e.get("title", "")))
        parts += [str(b.get("text", b) if isinstance(b, dict) else b) for b in e.get("bullets") or []]
    for v in (bank.get("skills") or {}).values():
        parts += [str(x) for x in (v if isinstance(v, list) else [v])]
    for p in bank.get("projects") or []:
        parts.append(str(p))
    return " ".join(parts).lower()


def build_context(cfg: dict, bank: dict, job, cv: dict | None, facts: dict) -> Context:
    from ..config import home_token

    ident = cfg.get("identity") or {}
    by_text = {}
    for e in bank.get("experience") or []:
        for b in e.get("bullets") or []:
            t = b.get("text", "") if isinstance(b, dict) else str(b)
            by_text[t.strip()] = e.get("company", "")
    tailored = []
    for b in (cv or {}).get("bullets") or []:
        t = (b.get("text", "") if isinstance(b, dict) else str(b)).strip()
        if t and t in by_text:  # never credit a bullet to a guessed employer
            tailored.append((by_text[t], t))
    if not tailored:
        tailored = [(c, t) for t, c in by_text.items()]
    home = home_token(cfg)
    ap = cfg.get("apply") or {}
    return Context(
        facts=facts,
        answers=cfg.get("answers") or {},
        user=cfg.get("questions") or [],
        market=job.market or home,
        home=home,
        company=job.company,
        bank_text=_bank_text(bank),
        employers=[e.get("company", "") for e in bank.get("experience") or []],
        education=bank.get("education") or [],
        notice_days=int(ident.get("notice_period_days") or 30),
        years=str(ident.get("years_experience") or ""),
        auto_ack=bool(ap.get("auto_acknowledge")),
        default_yes=bool(ap.get("default_yes") or cfg.get("default_yes")),
        extra_start_days_abroad=int(ap.get("extra_start_days_abroad") or 0),
        bullets=tailored,
    )


def company_slugs(root: Path = Path("data")) -> dict:
    import yaml

    out = {}
    for f in root.glob("*_companies.yaml"):
        for c in (yaml.safe_load(f.read_text()) or {}).get("companies", []) or []:
            if c.get("name") and c.get("slug"):
                out[c["name"]] = c["slug"]
    return out


# ------------------------------------------------------------------------------------------ apply
def _trace_form(job, questions: list[Question], fills, need: list[str], nofit: list[str]) -> None:
    """'form read' event: ATS, how many questions, how many answered and from which sources."""
    tracer = trace.current()
    for _q, a in fills:  # contact values never appear in the trace, even as an answer
        if a.source == "your contact details":
            for v in a.value if isinstance(a.value, list) else [a.value]:
                tracer.secret(v)
    sources = dict(Counter(a.source or "?" for _q, a in fills).most_common())
    required = sum(1 for q in questions if q.required)
    detail = (
        f"{job.ats}, {len(questions)} questions ({required} required), {len(fills)} answered"
        + (" from " + ", ".join(f"{k} {v}" for k, v in sources.items()) if sources else "")
        + (f"; {len(need)} need you" if need else "")
        + (f"; {len(nofit)} not a fit" if nofit else "")
    )
    trace.event(
        job,
        "form",
        "read",
        detail,
        ats=job.ats,
        questions=len(questions),
        required=required,
        answered=len(fills),
        sources=sources,
        need_you=need[:6],
        not_a_fit=nofit[:3],
    )


def apply_with_schema(job, cv_path: str, cfg: dict, browser, ctx: Context, shot: str):
    """Returns a Result, or None when no schema could be read (the caller falls back to label matching)."""
    from . import _CONFIRM_JS, CONFIRM_PHRASES, Result, _confirmed, _open_form, challenge, click_submit, find_submit
    from .answers import UNFILLED_REQUIRED_JS

    questions: list[Question] = []
    form_job = job
    if job.ats == "greenhouse":
        ref = greenhouse_ref(job.url, company_slugs().get(job.company))
        if not ref:
            return None
        try:
            questions = greenhouse_schema(*ref)
        except Exception as e:  # noqa: BLE001
            log.info("greenhouse questions API failed for %s: %s", job.company, e)
            return None
        # the hosted form, same employer. A copy: the job's id comes from its URL, and the outcome must be
        # stored under the original id (changing it in place left the real row "queued" forever)
        form_job = dataclasses.replace(job, url=f"https://job-boards.greenhouse.io/{ref[0]}/jobs/{ref[1]}")
    page = browser.new_page()

    responses: list = []
    page.on("response", lambda resp: responses.append(resp) if "non-user-graphql" in resp.url else None)

    def parsed() -> list:
        out = []
        for resp in list(responses):
            body = None
            try:
                body = resp.json()
            except Exception as e:  # noqa: BLE001
                log.debug("graphql body not JSON: %s", e)
            if body:
                out.append(body)
        return out

    try:
        _open_form(page, form_job)
        if job.ats == "ashby":
            for _ in range(16):
                questions = ashby_schema(parsed())
                if questions:
                    break
                page.wait_for_timeout(500)
        if job.ats == "greenhouse" and not page.query_selector('[id="first_name"]'):
            # some companies show no form on the hosted page (it redirects to their careers site)
            slug, jid = ref
            page.goto(f"https://job-boards.greenhouse.io/embed/job_app?for={slug}&token={jid}", timeout=45000)
            page.wait_for_selector('[id="first_name"]', timeout=15000)
        if job.ats == "lever":
            if not page.query_selector('input[name="email"]'):
                body = (page.title() or "") + " " + (page.evaluate("() => document.body.innerText.slice(0, 400)") or "")
                why = "posting closed" if LEVER_NO_FORM.search(body) else "hosted elsewhere or not loaded"
                page.screenshot(path=shot, full_page=True)
                return Result("needs_review", f"no application form on the page ({why})", shot)
            dismiss_cookies(page)
            questions = lever_schema(page)  # may be empty: the contact fields are then the whole form
        if not questions and job.ats != "lever":
            return None
        ch = challenge(page)
        if ch.get("interactive") and cfg["apply"]["stop_on_captcha"]:
            page.screenshot(path=shot, full_page=True)
            return Result("needs_review", "captcha challenge shown: " + ", ".join(ch["interactive"]), shot)
        fills, need, nofit = plan(questions, ctx)
        _trace_form(job, questions, fills, need, nofit)
        if nofit:
            return Result("skipped", "not a fit: " + " | ".join(nofit[:3]))
        if need:
            return Result("needs_review", "needs your answer: " + " | ".join(need[:6]))
        if job.ats == "lever":  # contact details and CV only once the bot knows it will apply
            from . import _fill_identity, _tick_consents

            facts = ctx.facts or {}
            ident = dict(cfg["identity"])
            ident.setdefault("current_company", facts.get("current_employer", ""))
            ident.setdefault("linkedin", facts.get("linkedin", ""))
            _fill_identity(page, job, ident, cv_path)
            if ctx.auto_ack:
                _tick_consents(page)
        failed = fill_all(page, job.ats, fills, cv_path)
        extra = []
        if job.ats == "greenhouse":
            extra = fill_leftover_selects(page, ctx, {norm(q.label)[:40] for q, a in fills})
        trace.event(
            job,
            "fill",
            "ok" if not failed else "partial",
            f"{len(fills) - len(failed)}/{len(fills)}"
            + (f", +{len(extra)} outside the published list" if extra else "")
            + (f"; could not set: {' | '.join(failed[:4])}" if failed else ""),
            set=len(fills) - len(failed),
            planned=len(fills),
            extra=len(extra),
        )
        if extra:
            log.info("answered questions outside the published list: %s", " ; ".join(extra))
        if ctx.auto_ack:  # required consent boxes outside the question list (Twilio GDPR)
            for box in page.query_selector_all(
                'input[type=checkbox][id^="gdpr_"][required], input[type=checkbox][id^="gdpr_"][aria-required="true"]'
            ):
                if not box.is_checked():
                    box.check()
        try:
            save_answers(Path(cfg["apply"]["screenshot_dir"]).parent / "answers", job.id, fills)
        except OSError as e:
            log.info("could not save answers for %s: %s", job.id, e)
        page.wait_for_timeout(500)
        done = {norm(q.label)[:40] for q, a in fills} | {norm(x.split(" = ")[0])[:40] for x in extra}
        done.discard("")  # an unlabelled question must not hide every empty required field
        left = [
            m
            for m in (page.evaluate(UNFILLED_REQUIRED_JS) or [])
            if "unlabelled" not in m.lower()
            and norm(m)[:40] not in done
            and not any(norm(m).startswith(d) for d in done)
        ]
        if not cv_path:  # rehearsal: the CV box stays empty on purpose
            left = [m for m in left if not re.search(r"resum|\bcv\b|attach", m.lower())]
        page.screenshot(path=shot, full_page=True)
        if failed or left:
            return Result("needs_review", "form fill incomplete: " + " | ".join((failed + left)[:5]), shot)
        if not cfg["apply"]["auto_submit"] or not cv_path:
            return Result("needs_review", f"filled, not submitted | answers: {answer_log(fills)}"[:900], shot)
        btn = find_submit(page, job.ats)
        if btn is None:
            return Result("needs_review", "submit button not found", shot)
        before_url = page.url
        before = page.evaluate(_CONFIRM_JS, list(CONFIRM_PHRASES))
        job._submit_pressed = True  # noqa: SLF001 - read by the pipeline's browser-restart path
        clicked, problem = click_submit(btn)
        if not clicked:
            job._submit_pressed = False  # noqa: SLF001 - the trial click showed nothing was sent
            return Result("needs_review", problem, shot)
        if problem:
            trace.event(job, "submit", "clicked")
            return Result("needs_review", problem, shot, clicked=True)
        # from here on the job is never retried automatically (no double submit)
        trace.event(job, "submit", "clicked")
        try:
            ok, why = _confirmed(page, before_url, before)
            page.screenshot(path=shot, full_page=True)
            log.info("after submit %s | %s: %s", job.company, job.title[:50], after_submit_report(page))
            if not ok and job.ats == "greenhouse":
                from . import code_relay

                if code_relay.code_requested(page):
                    trace.event(job, "code", "requested", "the employer emailed a security code")
                    if not code_relay.available():
                        trace.event(job, "code", "not received", "relay unavailable (no GITHUB_TOKEN)")
                        return Result("needs_review", "security code emailed; relay unavailable", shot, clicked=True)
                    code = code_relay.request_code(job.id, job.company)
                    if code:
                        trace.current().secret(code)
                    trace.event(job, "code", "received" if code else "not received", "" if code else "timed out")
                    if not code or not code_relay.enter_code(page, code):
                        if code:
                            trace.event(job, "code", "not entered", "no code field found")
                        return Result("needs_review", "security code emailed; not received in time", shot, clicked=True)
                    trace.event(job, "code", "entered")
                    again = find_submit(page, job.ats)
                    if again is None:
                        return Result("needs_review", "security code entered; no resubmit button", shot, clicked=True)
                    before_url, before = page.url, page.evaluate(_CONFIRM_JS, list(CONFIRM_PHRASES))
                    if click_submit(again) != (True, ""):
                        return Result(
                            "needs_review", "submitted? security code entered; resubmit unclear", shot, clicked=True
                        )
                    ok, why = _confirmed(page, before_url, before)
                    page.screenshot(path=shot, full_page=True)
                    log.info("after code %s: %s", job.company, after_submit_report(page))
                    why = f"security code entered | {why}"
            if not ok and challenge(page).get("interactive"):
                return Result("needs_review", "submitted? captcha challenge shown after submit", shot, clicked=True)
        except Exception as e:  # noqa: BLE001 - the page navigates away after a successful submit
            return Result(
                "needs_review", f"submitted, confirmation unreadable ({type(e).__name__})", shot, clicked=True
            )
        note = f"{why} | answers: {answer_log(fills)}"[:900]
        return Result("applied" if ok else "needs_review", ("" if ok else "submitted? ") + note, shot, clicked=True)
    finally:
        try:
            page.close()
        except Exception as e:  # noqa: BLE001 - a dead browser must not hide a Submit that happened
            log.debug("page close failed: %s", e)
