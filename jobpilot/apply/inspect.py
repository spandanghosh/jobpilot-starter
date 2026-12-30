"""Form inspector: what every application form really asks, so answers are built from evidence.

Prints, per job, each field's real label, type, required flag and choices. Greenhouse publishes its
questions (labels, field names, options) through the public board API; for other forms the label is
read from the field's own container. Nothing is uploaded, typed into or submitted.
"""

from __future__ import annotations

import re

from ..http import get_json

FIELDS_JS = r"""
() => {
  const vis = (el) => !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
  const clean = (t) => (t || '').replace(/\s+/g, ' ').trim();
  const labelOf = (el) => {
    const byFor = el.id && document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
    if (byFor) return clean(byFor.innerText);
    const lb = el.getAttribute('aria-labelledby');
    if (lb) { const t = lb.split(/\s+/).map((i) => document.getElementById(i)).filter(Boolean)
                          .map((n) => n.innerText).join(' '); if (clean(t)) return clean(t); }
    if (el.getAttribute('aria-label')) return clean(el.getAttribute('aria-label'));
    let box = el.parentElement;
    for (let i = 0; i < 7 && box; i++, box = box.parentElement) {
      const lab = box.querySelector('label, legend, [class*=title], [class*=label], [class*=question]');
      if (lab && !lab.contains(el) && clean(lab.innerText)) return clean(lab.innerText);
    }
    return '';
  };
  const out = []; const seen = new Set();
  document.querySelectorAll('input, select, textarea').forEach((el) => {
    const t = (el.getAttribute('type') || el.tagName).toLowerCase();
    if (['hidden', 'submit', 'button'].includes(t)) return;
    const key = (t === 'radio' || t === 'checkbox') && el.name ? 'g:' + el.name : 'e:' + (el.id || out.length);
    if (seen.has(key)) return; seen.add(key);
    const req = el.required || el.getAttribute('aria-required') === 'true' || !!el.closest('[aria-required="true"]');
    let choices = [];
    if (el.tagName === 'SELECT') choices = [...el.options].map((o) => clean(o.text)).filter(Boolean);
    if ((t === 'radio' || t === 'checkbox') && el.name)
      choices = [...document.querySelectorAll(`input[name="${CSS.escape(el.name)}"]`)].map((r) => {
        const l = r.id && document.querySelector(`label[for="${CSS.escape(r.id)}"]`);
        return clean((l && l.innerText) || (r.closest('label') || {}).innerText || r.value);
      });
    out.push({ label: labelOf(el).slice(0, 160), type: t, role: el.getAttribute('role') || '',
               required: req, visible: vis(el), id: el.id || '', name: el.name || '',
               placeholder: el.getAttribute('placeholder') || '', choices: choices.slice(0, 25) });
  });
  return out;
}
"""


def greenhouse_ref(url: str, slug_by_company: dict, company: str) -> tuple[str, str] | None:
    m = re.search(r"/jobs/(\d+)", url or "") or re.search(r"gh_jid=(\d+)", url or "")
    slug = slug_by_company.get(company)
    return (slug, m.group(1)) if (m and slug) else None


def greenhouse_questions(slug: str, job_id: str, fetch=get_json) -> list[dict]:
    """Every question on a Greenhouse application, with field names and option labels."""
    data = fetch(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{job_id}", params={"questions": "true"})
    out = []
    for section in ("questions", "location_questions", "compliance", "demographic_questions"):
        items = (data or {}).get(section) or []
        if isinstance(items, dict):
            items = items.get("questions") or []
        for q in items:
            for f in q.get("fields") or [{}]:
                out.append(
                    {
                        "section": section,
                        "label": q.get("label", ""),
                        "required": bool(q.get("required")),
                        "name": f.get("name", ""),
                        "type": f.get("type", ""),
                        "choices": [v.get("label", "") for v in (f.get("values") or [])][:25],
                    }
                )
    return out


def page_fields(page) -> list[dict]:
    return page.evaluate(FIELDS_JS) or []


def open_combobox_choices(page, el_id: str) -> list[str]:
    """Open a typeahead/react-select just to read its options, then close it without choosing."""
    try:
        el = page.query_selector(f'[id="{el_id}"]')
        if el is None:
            return []
        el.click()
        page.wait_for_timeout(600)
        opts = page.eval_on_selector_all('[role="option"]', "os => os.map(o => o.innerText.trim()).slice(0, 25)")
        page.keyboard.press("Escape")
        page.wait_for_timeout(200)
        return opts
    except Exception:  # noqa: BLE001
        return []


CONTAINER_JS = r"""
(title) => {  // the field container that holds the question with this title (Ashby: label not linked to input)
  const clean = (t) => (t || '').replace(/\s+/g, ' ').trim().toLowerCase();
  const want = clean(title).slice(0, 60);
  const cands = [...document.querySelectorAll('label, legend, p, span, div, h3, h4')]
    .filter((n) => n.children.length <= 3 && clean(n.innerText).startsWith(want) && clean(n.innerText).length < want.length + 80);
  for (const lab of cands) {
    let box = lab.parentElement;
    for (let i = 0; i < 6 && box; i++, box = box.parentElement)
      if (box.querySelector('input, textarea, button, [role=combobox], [role=radio], [role=checkbox]')) return box;
  }
  return null;
}
"""


def container_html(page, title: str) -> str:
    try:
        h = page.evaluate(
            f"(t) => {{ const f = {CONTAINER_JS.strip()}; const b = f(t); return b ? b.outerHTML : ''; }}", title
        )
    except Exception as e:  # noqa: BLE001
        return f"error: {e}"[:200]
    return re.sub(r"<svg[\s\S]*?</svg>", "<svg/>", re.sub(r"\s+", " ", h or ""))[:1800]
