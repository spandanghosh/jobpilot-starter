"""Answer custom application questions safely.

resolve(label, answers, market) -> (answer or None, reason)

Legal and personal questions are never guessed by loose keyword matching:
- sponsorship / work authorisation: answered from the job's market (India vs abroad), because the
  right answer flips with the country; negated wording ("do you NOT require...") is left to you
- citizenship, criminal record, salary history and similar: always left to you
- equal-opportunity questions (gender, race, veteran, disability...): only from your own config
- "years of experience with <skill>": left to you (your total years would be a false answer)
Everything else falls back to the keyword -> answer map in config `answers:`.
None means "don't fill"; if the field is required the job goes to your review list with the reason.
"""

from __future__ import annotations

import re

HOME_COUNTRY = "india"
COUNTRIES = (
    "india",
    "germany",
    "netherlands",
    "united kingdom",
    "uk",
    "ireland",
    "australia",
    "united states",
    "usa",
    "us",
    "canada",
    "singapore",
    "uae",
    "united arab emirates",
    "europe",
    "eu",
    "eea",
)

_NEGATION = re.compile(r"\b(not|without|never|no longer)\b")
_SPONSOR = re.compile(r"sponsor|sponorship|sponser")  # forms do misspell it
_AUTH = re.compile(
    r"authori[sz]ed to work|right to work|eligible to work|legally (permitted|allowed|able) to work|"
    r"work authori[sz]ation|permission to work"
)
_ALWAYS_MANUAL = re.compile(
    r"citizen|criminal|convict|felony|salary history|current salary|security clearance|"
    r"background check|relative|related to anyone|non-compete|terminated|dismissed|"
    r"why (are|did) you (leaving|leave|looking to leave)|reason for leaving|"
    r"employment agreement|post-employment|restrictive covenant|non-solicit|garden leave"
)
_EEO = re.compile(
    r"identify as\?|gender|sex\b|race|ethnic|veteran|disab|sexual orientation|pronoun|transgender|hispanic|latino"
)
_YEARS = re.compile(r"years? of (\w+ )?experience")
_YEARS_SPECIFIC = re.compile(
    r"years? of (\w+ )?experience (with|in|using|on|working with)\b|"
    r"experience (with|in|using)\b.*\byears?\b|how many years .* (with|in|using)\b"
)


ALIASES = {
    "uk": "united kingdom",
    "britain": "united kingdom",
    "great britain": "united kingdom",
    "england": "united kingdom",
    "us": "united states",
    "usa": "united states",
    "america": "united states",
    "u.s.": "united states",
    "uae": "united arab emirates",
    "holland": "netherlands",
}
REGIONS = {"eu", "eea", "europe", "european union", "schengen"}
EU_EEA = {
    "germany",
    "netherlands",
    "ireland",
    "france",
    "spain",
    "italy",
    "portugal",
    "belgium",
    "austria",
    "sweden",
    "denmark",
    "finland",
    "poland",
    "czechia",
    "greece",
    "luxembourg",
    "norway",
    "iceland",
    "liechtenstein",
    "estonia",
    "latvia",
    "lithuania",
    "slovakia",
    "slovenia",
    "croatia",
    "hungary",
    "romania",
    "bulgaria",
    "malta",
    "cyprus",
}


def canon(country: str) -> str:
    c = (country or "").strip().lower()
    return ALIASES.get(c, c)


# "us" and "eu" are also ordinary words ("work with us"): count them as places only when written
# as the abbreviation (US, U.S., EU) or after "the"/"in".
_SHORT_PLACES = {"us": r"\bU\.?S\.?A?\b|\b(?:the|in) us\b", "eu": r"\bEU\b|\b(?:the|in) eu\b"}


def _named_country(label: str, raw: str | None = None) -> str | None:
    raw = raw if raw is not None else label
    low = label.lower()
    for c in sorted(set(COUNTRIES) | set(ALIASES) | REGIONS, key=len, reverse=True):
        if c in _SHORT_PLACES:
            if re.search(_SHORT_PLACES[c], raw) or re.search(_SHORT_PLACES[c], low):
                return canon(c)
            continue
        if re.search(rf"(?<![a-z]){re.escape(c)}(?![a-z])", low):
            return canon(c)
    return None


def _covers_home(named: str, home: str) -> bool | None:
    """True if the named country/region includes the home country, False if not, None if unsure."""
    if named in REGIONS:
        return True if home in EU_EEA else (False if home else None)
    return named == home


def resolve(label: str, answers: dict, market: str, home: str = HOME_COUNTRY) -> tuple[str | None, str]:
    low = re.sub(r"\s+", " ", (label or "").lower()).strip()
    home = canon(home or HOME_COUNTRY)
    in_india = canon(market or home) == home  # "in_india" = the job is in the user's home country

    if _ALWAYS_MANUAL.search(low):
        return None, "personal/legal question: answer yourself"
    if _SPONSOR.search(low):
        if _NEGATION.search(low):
            return None, "negated sponsorship wording: answer yourself"
        country = _named_country(low, label)
        if country:
            covered = _covers_home(country, home)
            if covered is None:
                return None, "country in the question is unclear: answer yourself"
            needs = not covered
        else:
            needs = not in_india
        return ("Yes" if needs else "No"), "sponsorship (by market)"
    if _AUTH.search(low):
        if _NEGATION.search(low):
            return None, "negated authorisation wording: answer yourself"
        country = _named_country(low, label)
        if country:
            covered = _covers_home(country, home)
            if covered is None:
                return None, "country in the question is unclear: answer yourself"
            authorised = covered
        else:
            authorised = in_india
        return ("Yes" if authorised else "No"), "work authorisation (by market)"
    if _EEO.search(low):
        for k, v in answers.items():
            if _EEO.search(k) and k in low:
                return v, "equal-opportunity answer from your config"
        return None, "equal-opportunity question not configured"
    if _YEARS.search(low):
        if _YEARS_SPECIFIC.search(low):
            return None, "skill-specific years question: answer yourself"
        for k, v in answers.items():
            if _YEARS.search(k):
                return v, "total years of experience"
        return None, "years of experience not configured"
    for k, v in answers.items():
        k_low = k.lower()
        if _SPONSOR.search(k_low) or _AUTH.search(k_low) or _EEO.search(k_low) or _YEARS.search(k_low):
            continue  # handled by the safe rules above, never by loose matching
        if k_low in low:
            return v, f"config answer '{k}'"
    return None, "no configured answer"


# --- page inspection (runs in the browser) --------------------------------------------------------
UNFILLED_REQUIRED_JS = r"""
() => {
  const labelFor = (el) => {
    const lab = el.id && document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
    const fs = el.closest('fieldset');
    const legend = fs && fs.querySelector('legend');
    return ((legend && legend.innerText) || (lab && lab.innerText) || el.getAttribute('aria-label')
            || el.name || el.id || 'unlabelled field').trim().replace(/\s+/g, ' ').slice(0, 80);
  };
  const isReq = (el) => {
    if (el.required || el.getAttribute('aria-required') === 'true') return true;
    if (el.closest('[aria-required="true"]')) return true;
    const fs = el.closest('fieldset');
    const legend = fs && fs.querySelector('legend');
    if (legend && /\*/.test(legend.innerText)) return true;
    const lab = el.id && document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
    return !!(lab && /\*/.test(lab.innerText));
  };
  const visible = (el) => !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
  const missing = [];
  const groups = {};
  document.querySelectorAll('input[type=radio], input[type=checkbox]').forEach((el) => {
    if (!isReq(el)) return;
    const key = el.name || el.id;
    groups[key] = groups[key] || { checked: false, label: labelFor(el) };
    if (el.checked) groups[key].checked = true;
  });
  Object.values(groups).forEach((g) => { if (!g.checked) missing.push(g.label); });
  document.querySelectorAll('input, textarea, select').forEach((el) => {
    const t = (el.getAttribute('type') || '').toLowerCase();
    if (['radio', 'checkbox', 'hidden', 'submit', 'button'].includes(t)) return;
    if (!isReq(el) || !visible(el)) return;
    if (t === 'file' ? !(el.files && el.files.length) : !String(el.value || '').trim()) missing.push(labelFor(el));
  });
  return [...new Set(missing)];
}
"""

ALLOWED_HOSTS = {
    "greenhouse": {"boards.greenhouse.io", "job-boards.greenhouse.io", "job-boards.eu.greenhouse.io"},
    "lever": {"jobs.lever.co", "jobs.eu.lever.co"},
    "ashby": {"jobs.ashbyhq.com"},
}


def host_allowed(url: str, ats: str) -> bool:
    from urllib.parse import urlparse

    p = urlparse(url or "")
    return p.scheme == "https" and (p.hostname or "").lower() in ALLOWED_HOSTS.get(ats, set())


# --- facts about you (identity + knowledge bank + the job) ------------------------------------------
_FACTS = [
    (r"preferred (first )?name|nick ?name|first name|given name", "first_name"),
    (r"last name|surname|family name", "last_name"),
    (r"^\s*(full |legal )?name\b", "full_name"),
    (r"e-?mail", "email"),
    (r"phone|mobile|contact number|telephone", "phone"),
    (r"linkedin", "linkedin"),
    (
        r"github|(link to|url (of|for)|your) (your )?(portfolio|personal (web)?site|website)|"
        r"^\s*(portfolio|personal website|website)( url| link)?\s*\*?\s*$",
        "website",
    ),
    (r"(current|most recent|present|latest) (employer|company)|employer name|company name", "current_employer"),
    (r"(current|most recent|present|latest) (job )?(title|role|position|designation)", "current_title"),
    (
        r"(current|your) (location|city)|location \(city\)|city of residence|"
        r"where are you (currently )?(based|located|living)|^\s*(location|city)\s*\*?\s*$",
        "location",
    ),
    (r"(current )?country of residence|which country (do you|are you) (live|living|reside|based)", "country"),
    (r"notice period", "notice"),
    (r"^\s*(country|country code|phone country)\s*\*?\s*$", "country"),
]
_MOTIVATION = re.compile(
    r"why (do you|are you|would you|this|our|join|apply)|appeals? to you|what (excites|draws|interests|attracts) you|"
    r"motivat|why .*(interested|interest in)|cover letter|tell us (a bit )?about (yourself|why)"
)


def facts_answer(label: str, facts: dict | None) -> tuple[str | None, str]:
    """Plain facts about you, by question label. Never legal or equal-opportunity questions."""
    if not facts:
        return None, ""
    low = re.sub(r"\s+", " ", (label or "").lower()).strip()
    if _ALWAYS_MANUAL.search(low) or _SPONSOR.search(low) or _AUTH.search(low) or _EEO.search(low):
        return None, ""
    if _MOTIVATION.search(low) and facts.get("pitch"):
        return facts["pitch"], "short answer written from your CV facts"
    for pattern, key in _FACTS:
        if re.search(pattern, low) and facts.get(key):
            return str(facts[key]), f"fact: {key}"
    return None, ""


def build_facts(identity: dict, bank: dict | None, job, cv: dict | None) -> dict:
    """Everything here is already true and yours: contact details, your latest role from the bank, and a
    two-sentence pitch made only from the job title/company and the tailored CV's own first bullet."""
    ident = identity or {}
    bank = bank or {}
    exp = (bank.get("experience") or [{}])[0]
    first, last = str(ident.get("first_name", "")).strip(), str(ident.get("last_name", "")).strip()
    contact = bank.get("contact") or {}
    lead = ((cv or {}).get("bullets") or [""])[0].strip().rstrip(".")
    pitch = ""
    if lead and job is not None:
        pitch = f"I'm applying for the {job.title} role at {job.company}. Relevant work from my CV: {lead}."
        pitch = pitch[:600]
    return {
        "first_name": first,
        "last_name": last,
        "full_name": f"{first} {last}".strip(),
        "email": ident.get("email", ""),
        "phone": ident.get("phone", ""),
        "linkedin": ident.get("linkedin", ""),
        "website": contact.get("github", "") or ident.get("website", ""),
        "current_employer": ident.get("current_company") or exp.get("company", ""),
        "current_title": exp.get("title", ""),
        "country": ident.get("country", "")
        or (
            (contact.get("location", "") or ident.get("location", "")).split(",")[-1].strip()
            if "," in (contact.get("location", "") or ident.get("location", ""))
            else ""
        ),
        "location": contact.get("location", "") or ident.get("location", ""),
        "notice": f"{ident['notice_period_days']} days" if ident.get("notice_period_days") else "",
        "pitch": pitch,
    }


CONSENT = re.compile(
    r"acknowledg|consent|privacy|personal data|process(es|ing)? (of )?(my |your )?(personal )?data|data protection|"
    r"guideline|terms|read(,)? (reviewed )?(and )?understood|i certify|(information|answers) (provided |i have given )?(is|are) (true|accurate|correct)"
)
NOT_CONSENT = re.compile(
    r"marketing|newsletter|future (job|role|opportunit)|talent (community|pool|network)|text message|sms|whatsapp|"
    r"gender|race|veteran|disab|ethnic|orientation|pronoun|third.part|partner|share my|retain|store my|"
    r"other (roles|positions|opportunit|vacanc)|future (position|vacanc)|keep my (data|details|cv|resume)"
)
