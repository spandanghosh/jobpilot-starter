"""No-code setup: GitHub issue forms -> the files in me/.

Each form (.github/ISSUE_TEMPLATE/*.yml) is read here and turned into me/identity.yaml, me/bank.yaml
and me/profiles/<name>.md, so nobody has to edit YAML. Rules enforced in code, not by prompt:

- CV lines are kept WORD FOR WORD (selected and tagged, never rewritten), then checked against the
  pasted CV text with the same check as `bank-check --cv`.
- Legal questions (sponsorship, work authorisation, citizenship, criminal record, equal-opportunity)
  are never saved as answers: the engine answers them by country rules, or you do on the form.
- The bot submits applications only after the "Let the bot submit" form, with its checkbox ticked
  and the exact phrase typed.
- Only whitelisted fields are read; everything goes through yaml.safe_dump.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .apply.answers import _ALWAYS_MANUAL, _AUTH, _EEO, _SPONSOR
from .bank import check_bank

NO_RESPONSE = "_No response_"
KNOWN_LABELS = {
    "First name",
    "Last name",
    "Email",
    "Phone (with country code)",
    "LinkedIn (optional)",
    "City you live in",
    "Your city, if Other",
    "Time zone, if Other",
    "Country, if Other",
    "Kind of work",
    "Job titles you want",
    "Other cities, or 'remote' (optional)",
    "Years of work experience",
    "Notice period (days)",
    "Minimum yearly pay, in your currency (optional)",
    "Your current employer",
    "Your CV (paste the whole text)",
    "Question (copy it from the email)",
    "Your answer",
    "Job id (filled in for you)",
    "Words that rule a job out (optional)",
    "What should jobpilot do?",
    "Should the bot press Submit for you?",
    "Most applications per day",
    "Before you switch it on",
    "Type: I understand",
    "Job link",
    "Job title",
    "Company",
    "Location (optional)",
    "Job description (paste it, optional)",
}
SETUP_MARK = "Made by the setup form."
SUBMIT_PHRASE = "I understand"
MAX_DAILY_CAP = 25

# city shown in the form -> (country, IANA time zone, pay currency, city words the job filter looks for)
CITIES: dict[str, tuple[str, str, str, list[str]]] = {
    "Bengaluru": ("India", "Asia/Kolkata", "INR", ["bengaluru", "bangalore"]),
    "Hyderabad": ("India", "Asia/Kolkata", "INR", ["hyderabad"]),
    "Pune": ("India", "Asia/Kolkata", "INR", ["pune"]),
    "Mumbai": ("India", "Asia/Kolkata", "INR", ["mumbai", "bombay"]),
    "Delhi NCR": ("India", "Asia/Kolkata", "INR", ["delhi", "new delhi", "gurgaon", "gurugram", "noida"]),
    "Chennai": ("India", "Asia/Kolkata", "INR", ["chennai"]),
    "Kolkata": ("India", "Asia/Kolkata", "INR", ["kolkata", "calcutta"]),
    "London": ("United Kingdom", "Europe/London", "GBP", ["london"]),
    "Manchester": ("United Kingdom", "Europe/London", "GBP", ["manchester"]),
    "Dublin": ("Ireland", "Europe/Dublin", "EUR", ["dublin"]),
    "Berlin": ("Germany", "Europe/Berlin", "EUR", ["berlin"]),
    "Munich": ("Germany", "Europe/Berlin", "EUR", ["munich", "münchen"]),
    "Amsterdam": ("Netherlands", "Europe/Amsterdam", "EUR", ["amsterdam"]),
    "Paris": ("France", "Europe/Paris", "EUR", ["paris"]),
    "Warsaw": ("Poland", "Europe/Warsaw", "PLN", ["warsaw", "warszawa"]),
    "Dubai": ("United Arab Emirates", "Asia/Dubai", "AED", ["dubai"]),
    "Singapore": ("Singapore", "Asia/Singapore", "SGD", ["singapore"]),
    "Sydney": ("Australia", "Australia/Sydney", "AUD", ["sydney"]),
    "Toronto": ("Canada", "America/Toronto", "CAD", ["toronto"]),
    "New York": ("United States", "America/New_York", "USD", ["new york", "nyc"]),
    "San Francisco Bay Area": (
        "United States",
        "America/Los_Angeles",
        "USD",
        ["san francisco", "bay area", "palo alto", "mountain view"],
    ),
}
OTHER_CITY = "Other (type it below)"
PACK_FOR = {"Software / AI / data": "software", "Nursing / healthcare": "healthcare"}
EXCLUDE_FOR = {
    "software": ["staff", "principal", "director", "manager", "intern", "vp"],
    "healthcare": ["director of nursing", "manager", "student", "healthcare assistant"],
}

_IMMIGRATION = re.compile(
    r"visa|immigration|nationality|citizen|passport|green card|h-?1b|\bopt\b|\bcpt\b|work permit|residence permit|"
    r"arbeitserlaubnis|aufenthalt|skilled worker|\btn status|itar|export control|\bear\b|\bcaste\b|"
    r"\bresiden(t|cy|ce)\b|right to (live|work|reside)|leave to remain|blue card|settled status|eligib|"
    r"permission to (work|live)|legally|lawfully|criminal|convict|felony|\boffen[cs]e|\barrest|"
    r"background (check|screening)|security clearance|salary history|\bdismiss|\bterminat|disab|veteran|gender|"
    r"pronoun|\brace\b|ethnic|religio|sexual|\bage\b|date of birth|marital|pregnan"
)
# your current pay is yours to share if you choose (it's not a legal question); everything else in
# the engine's "never automatic" list stays out of saved answers
_LEGAL = re.compile(
    (
        "|".join(p.pattern for p in (_SPONSOR, _AUTH, _EEO, _IMMIGRATION))
        + "|"
        + _ALWAYS_MANUAL.pattern.replace("current salary|", "")
    )
    # whole words only, so "embrace", "percentage" or "vice president" aren't taken for legal questions
    .replace("|race|", r"|\brace\b|")
    .replace("|relative|", r"|\brelative\b|")
    .replace("terminated|", r"\bterminated\b|")
)
_BULLET = re.compile(r"^\s*(?:[•●▪◦‣∙·\-\*–—➢➤►▸▹◆◇❖✓✔✦★→]|\d{1,2}[.)]|o(?=\s+[A-Z]))\s+")
_HEADINGS = {
    "experience": r"(work |professional |relevant )?experience|employment( history)?|work history|career history",
    "projects": r"(personal |academic |selected |key )?projects?",
    "education": r"education|academics?|qualifications?",
    "skills": r"(technical |key |core )?skills|technologies|tech stack|tools",
    "summary": r"(professional )?summary|profile|about( me)?|objective",
    "other": r"certifications?|achievements?|awards?|publications?|languages|interests|hobbies|volunteering|"
    r"positions of responsibility|extra.?curricular(s| activities)?|references",
}
_MON = r"((jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s+|(0?[1-9]|1[0-2])[/.-])?"
_DATES = re.compile(
    rf"{_MON}(19|20)\d{{2}}\s*(-|–|—|to)\s*({_MON}(19|20)\d{{2}}|present|current|now|till date|date)",
    re.I,
)
# contact details: an email, a link, or a phone number (a + prefix or 10+ digits; never a "2020 - 2023" date)
_CONTACT = re.compile(
    r"@|linkedin\.com|github\.com|https?://|\+\d[\d\s().-]{7,}\d|\b\d{3}[\s.-]?\d{3}[\s.-]?\d{4}\b|\(\d{3}\)\s?\d{3}",
    re.I,
)
_ROLE = re.compile(
    r"\b(engineer|developer|programmer|architect|scientist|analyst|manager|lead|intern|consultant|designer|"
    r"nurse|specialist|administrator|associate|officer|director|technician|researcher|sde|swe|head|trainee)\b",
    re.I,
)
_PLACE = re.compile(
    r"\b(india|remote|hybrid|on-?site|usa|uk|germany|ireland|"
    + "|".join(
        re.escape(w)
        for v in [
            [
                "bengaluru",
                "bangalore",
                "hyderabad",
                "pune",
                "mumbai",
                "delhi",
                "gurgaon",
                "gurugram",
                "noida",
                "chennai",
                "kolkata",
                "london",
                "dublin",
                "berlin",
                "munich",
                "amsterdam",
                "paris",
                "warsaw",
                "dubai",
                "singapore",
                "sydney",
                "toronto",
                "new york",
                "san francisco",
            ]
        ]
        for w in v
    )
    + r")\b",
    re.I,
)


class IntakeError(ValueError):
    """Something in the form can't be used; the message is shown to the person in plain words."""

    fixable = True  # False: nothing to correct, so the reply doesn't say "fill it again"


class LegalQuestion(IntakeError):
    fixable = False


@dataclass
class Outcome:
    files: dict[str, str] = field(default_factory=dict)  # path under the repo -> new content
    notes: list[str] = field(default_factory=list)  # plain-English lines for the reply (no personal values)
    requeue: list[str] = field(default_factory=list)  # job ids to try again
    dry_run: bool = False


# ------------------------------------------------------------------------------------------ parsing
def parse_form(body: str) -> dict[str, str]:
    """GitHub renders a submitted issue form as '### <label>' sections. Returns label -> value.
    Only the forms' own labels start a field, so a '### ' line inside your pasted CV stays CV text."""
    out: dict[str, str] = {}
    label = None
    lines: list[str] = []
    for line in (body or "").replace("\r\n", "\n").split("\n"):
        m = re.match(r"^###\s+(.+?)\s*$", line)
        if m and m.group(1).strip() in KNOWN_LABELS and m.group(1).strip() not in out:
            if label is not None:
                out[label] = "\n".join(lines).strip()
            label, lines = m.group(1).strip(), []
        elif label is not None:
            lines.append(line)
    if label is not None:
        out[label] = "\n".join(lines).strip()
    return {k: ("" if v == NO_RESPONSE else v) for k, v in out.items()}


def _checked(value: str) -> bool:
    return bool(re.search(r"^- \[[xX]\]", value or "", re.M))


def _plain(value: str, limit: int = 200) -> str:
    """One line of plain text: no markdown, no control characters."""
    v = re.sub(r"[\x00-\x1f\x7f]", " ", str(value or "")).strip()
    return re.sub(r"\s+", " ", v)[:limit]


def _items(value: str, limit: int = 20) -> list[str]:
    parts = re.split(r"[,\n;]+", value or "")
    seen: list[str] = []
    for p in parts:
        p = _plain(p, 60).strip(" .-").lower()
        if p and p not in seen:
            seen.append(p)
    return seen[:limit]


def _number(value: str, what: str, lo: float, hi: float) -> float | None:
    """'30', '30 days', '3 years', '25 LPA', '25 lakh', '60k', '10 a day' -> the number meant."""
    v = (value or "").replace(",", "").strip().lower()
    if not v:
        return None
    m = re.search(r"\d+(\.\d+)?", v)
    if not m:
        raise IntakeError(f"{what} should be a number, like {lo + 1:g}.")
    n = float(m.group(0))
    rest = v[m.end() :]
    if re.match(r"\s*(lpa|lakhs?|lacs?|l\b)", rest):
        n *= 100000
    elif re.match(r"\s*k\b", rest):
        n *= 1000
    if not lo <= n <= hi:
        raise IntakeError(f"{what} should be between {lo:g} and {hi:g}.")
    return n


def is_legal_question(text: str) -> bool:
    """Visa, sponsorship, work permission, citizenship, criminal record, equal-opportunity and the other
    questions that are never answered from your saved answers."""
    return bool(_LEGAL.search((text or "").lower()))


def answer_pattern(question: str) -> str:
    """The saved answer matches THIS question only: its words, in order, nothing more around them."""
    words = re.findall(r"[a-z0-9]+", question.lower())
    return r"^\W*" + r"\W+".join(re.escape(w) for w in words) + r"\W*$"


# ------------------------------------------------------------------------------------------ CV import
def _heading(line: str) -> str | None:
    t = re.sub(r"[^a-z &/.-]", "", line.strip().lower()).strip(" :-&/.")
    if not t or len(t) > 40:
        return None
    for sec, pat in _HEADINGS.items():
        if re.fullmatch(pat, t):
            return sec
    return None


def _tags(text: str, synonyms: dict[str, str]) -> list[str]:
    low = text.lower()
    tags: list[str] = []
    for word, tag in synonyms.items():
        if re.search(rf"(?<![a-z0-9]){re.escape(word.lower())}(?![a-z0-9])", low) and tag not in tags:
            tags.append(tag)
    return tags or ["general"]


def _entry_from_header(header: list[str]) -> dict:
    """'Company, City — Title  Jan 2023 – Present' spread over 1-3 lines -> company/title/dates.
    Every value is a piece of your CV text; anything unclear is left empty rather than guessed."""
    header = [h for h in header if not _CONTACT.search(_DATES.sub(" ", h))]
    joined = " | ".join(header)
    dates = ""
    m = _DATES.search(joined)
    if m:
        dates = m.group(0).strip()
        header = [re.sub(r"\(\s*\)", "", h.replace(m.group(0), "")).strip(" |,-–—") for h in header]
        header = [h for h in header if h]
    pieces = [
        p.strip(" ,") for h in header for p in re.split(r"\s+[|–—-]\s+|\s{2,}|\t|\s+at\s+|,\s+", h) if p.strip(" ,")
    ]
    pieces = [p for p in pieces if not _PLACE.fullmatch(p) and not re.fullmatch(r"[\W\d]+", p)]
    title = next((p for p in pieces if _ROLE.search(p)), "")
    rest = [p for p in pieces if p != title]
    company = rest[0] if rest else ""
    company = re.sub(r",\s*(" + _PLACE.pattern[3:-3] + r").*$", "", company, flags=re.I) if company else ""
    return {"company": _plain(company, 120), "title": _plain(title, 120), "location": "", "dates": _plain(dates, 60)}


def import_cv(cv_text: str, synonyms: dict[str, str]) -> dict:
    """Your CV text -> bank sections. Lines are copied, never reworded."""
    sections: dict[str, list[str]] = {k: [] for k in _HEADINGS}
    current = "preamble"  # name and contact lines before the first heading: never copied anywhere
    sections["preamble"] = []
    for raw in (cv_text or "").replace("\r\n", "\n").split("\n"):
        line = raw.rstrip()
        if not line.strip():
            continue
        sec = _heading(line)
        if sec:
            current = sec
            continue
        sections[current].append(line)

    def entries(lines: list[str]) -> list[dict]:
        out: list[dict] = []
        header: list[str] = []
        marked = any(_BULLET.match(x) for x in lines)
        for raw in lines:
            line = raw.strip()
            inside = bool(header) or bool(out and out[-1]["bullets"])
            # pasted without bullet marks: a sentence inside a job (not its header) is an achievement line
            if not marked and inside and len(line) >= 30 and not _DATES.search(line) and not _CONTACT.search(line):
                if not (header and not out) or len(line) >= 45 or line.endswith("."):
                    line = "- " + line
            if _BULLET.match(line):
                text = _BULLET.sub("", line).strip()
                if not out or header:
                    out.append({**_entry_from_header(header), "bullets": []})
                    header = []
                out[-1]["bullets"].append(text)
            elif (
                out
                and out[-1]["bullets"]
                and not header
                and (line[:1].islower() or (raw[:1].isspace() and not re.search(r"[.!?;:]$", out[-1]["bullets"][-1])))
            ):
                out[-1]["bullets"][-1] += " " + line  # a bullet wrapped onto the next line
            else:
                header.append(line)
        return [e for e in out if e["bullets"]]

    def bullets(entry: dict, prefix: str) -> list[dict]:
        res = []
        for i, t in enumerate(entry.pop("bullets")):
            t = _plain(t, 330)
            if len(t) < 12:
                continue
            res.append({"id": f"{prefix}_{i + 1}", "text": t, "tags": _tags(t, synonyms), "weight": max(4, 9 - i)})
        entry["bullets"] = res
        return res

    experience = entries(sections["experience"])
    for n, e in enumerate(experience):
        bullets(e, f"e{n + 1}")
    experience = [e for e in experience if e["bullets"]]
    unclear = [
        e
        for e in experience
        if not e["company"]
        or not e["title"]
        or e["company"].lower() in ("company", "employer", "organisation", "organization")
    ]
    if unclear:
        first = unclear[0]["bullets"][0]["text"][:60]
        raise IntakeError(
            "I couldn't tell the company and job title for one of your jobs (the one with the line "
            f"'{first}…'). Put them on one line above its achievements, like: "
            "'Company name — Job title   Jan 2021 – Present', then fill the setup form again."
        )
    projects = []
    for n, e in enumerate(entries(sections["projects"])):
        proj = {
            "name": e["company"] or e["title"] or f"Project {n + 1}",
            "subtitle": e["title"],
            "bullets": e["bullets"],
        }
        bullets(proj, f"p{n + 1}")
        if proj["bullets"]:
            projects.append(proj)
    if not experience:
        raise IntakeError(
            "I couldn't find your work experience in the CV text. Check it has a heading such as "
            "'Experience' and that each achievement is on its own line starting with • or -."
        )
    skills: dict[str, list[str]] = {}
    for line in sections["skills"]:
        line = _BULLET.sub("", line)
        if ":" in line:
            k, v = line.split(":", 1)
            key = re.sub(r"[^a-z0-9]+", "_", k.strip().lower()).strip("_")[:30] or "other"
            skills[key] = [_plain(x, 40) for x in re.split(r"[,;|]", v) if x.strip()][:25]
        else:
            skills.setdefault("other", []).extend(_plain(x, 40) for x in re.split(r"[,;|]", line) if x.strip())
    education = []
    edu = [_BULLET.sub("", x).strip() for x in sections["education"]]
    for i in range(0, len(edu), 2):
        education.append(
            {"school": _plain(edu[i], 120), "degree": _plain(edu[i + 1], 120) if i + 1 < len(edu) else "", "detail": ""}
        )
    summary_lines = [x for x in sections["summary"] if not _CONTACT.search(x)]
    summary = _plain(" ".join(summary_lines[:6]), 500)
    return {
        "experience": experience,
        "projects": projects,
        "skills": skills,
        "education": education,
        "summary": summary,
    }


# ------------------------------------------------------------------------------------------ forms
def _read_yaml(root: Path, rel: str) -> dict:
    p = root / rel
    if not p.exists():
        return {}
    data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    return data if isinstance(data, dict) else {}


def _dump(data: dict, header: str) -> str:
    return header + yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=110)


def _identity(root: Path) -> dict:
    data = _read_yaml(root, "me/identity.yaml")
    if not data:
        data = _read_yaml(root, "examples/me/identity.yaml")
        data["identity"] = {}
        data["answers"] = {}
        data.setdefault("exclusions", {"companies": [], "domains": []})
    return data


_ID_HEADER = (
    "# Your details and saved answers. Written by the jobpilot forms (Issues -> New issue); you can also edit\n"
    "# it here. Sponsorship, work authorisation and similar questions are never answered from this file.\n"
)


def handle_setup(form: dict, root: Path, synonyms_for) -> Outcome:
    out = Outcome(dry_run=True)
    first, last = _plain(form.get("First name", ""), 60), _plain(form.get("Last name", ""), 60)
    email, phone = _plain(form.get("Email", ""), 120), _plain(form.get("Phone (with country code)", ""), 30)
    if not first or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise IntakeError("Please give at least your first name and a valid email address.")
    city = form.get("City you live in", "").strip()
    if city == OTHER_CITY:
        city = _plain(form.get("Your city, if Other", ""), 60)
        tz = form.get("Time zone, if Other", "").strip()
        country = _plain(form.get("Country, if Other", ""), 60)
        from zoneinfo import ZoneInfo

        try:
            ZoneInfo(tz)
        except Exception:  # noqa: BLE001
            raise IntakeError(
                "For 'Other', please type your city, your country and your time zone, e.g. Europe/Madrid "
                "(find yours at https://en.wikipedia.org/wiki/List_of_tz_database_time_zones)."
            ) from None
        if not city or not country or "/" not in tz:
            raise IntakeError(
                "For 'Other', please type your city, your country and your time zone, e.g. Europe/Madrid."
            )
        currency, city_words = "", [city.lower()]
    elif city in CITIES:
        country, tz, currency, city_words = CITIES[city]
    else:
        raise IntakeError("Please pick your city from the list (or 'Other').")
    pack = PACK_FOR.get(form.get("Kind of work", "").strip(), "software")
    titles = _items(form.get("Job titles you want", ""), 12)
    if not titles:
        raise IntakeError("Please list at least one job title you want, e.g. 'backend engineer'.")
    places = _items(form.get("Other cities, or 'remote' (optional)", ""), 10)
    notice = _number(form.get("Notice period (days)", ""), "The notice period", 0, 365)
    years = _number(form.get("Years of work experience", ""), "Years of experience", 0, 50)
    pay = _number(form.get("Minimum yearly pay, in your currency (optional)", ""), "The minimum pay", 0, 1e9)
    cv = form.get("Your CV (paste the whole text)", "")
    if len(cv) < 200:
        raise IntakeError("Please paste the whole text of your CV (open it, select all, copy, paste).")
    synonyms = synonyms_for(pack)
    parsed = import_cv(cv, synonyms)

    ident = _identity(root)
    i = ident.setdefault("identity", {})
    i.update({"first_name": first, "last_name": last, "email": email, "location": f"{city}, {country}"})
    if phone:
        i["phone"] = phone
    link = _plain(form.get("LinkedIn (optional)", ""), 200)
    if link.startswith("https://"):
        i["linkedin"] = link
    if notice is not None:
        i["notice_period_days"] = int(notice)
    if years is not None:
        i["years_experience"] = years
    ident["timezone"] = tz
    ident.setdefault("outreach", {})["sender_name"] = f"{first} {last}".strip()
    now_at = parsed["experience"][0]
    excluded = ""
    if (
        now_at["company"]
        and re.search(r"present|current|now|till date", now_at["dates"], re.I)
        and not _checked(form.get("Your current employer", ""))
    ):
        ex = ident.setdefault("exclusions", {}).setdefault("companies", [])
        if now_at["company"] not in ex:
            ex.append(now_at["company"])
        excluded = now_at["company"]
    current = parsed["experience"][0]
    bank = {
        "name": f"{first} {last}".strip(),
        # your current title from the CV, never the title you're hoping for
        "headline_by_track": {"genai": current["title"], "backend": current["title"]},
        "contact": {
            "email": email,
            "phone": phone,
            "location": f"{city}, {country}",
            "linkedin": i.get("linkedin", ""),
            "github": "",
        },
        "summary_by_track": {"genai": parsed["summary"], "backend": parsed["summary"]},
        "outreach": {},
        "experience": parsed["experience"],
        "projects": parsed["projects"],
        "education": parsed["education"] or [{"school": "", "degree": "", "detail": ""}],
        "skills": parsed["skills"] or {"other": []},
    }
    cv_file = root / "out" / "intake_cv.txt"
    cv_file.parent.mkdir(parents=True, exist_ok=True)
    cv_file.write_text(cv, encoding="utf-8")
    problems = check_bank(bank, cv_file)
    cv_file.unlink()
    if problems:  # can't happen with verbatim lines, but never commit a bank that fails the truth check
        raise IntakeError(
            f"The CV check found {len(problems)} line(s) it couldn't trace to your CV; nothing was saved."
        )
    home: dict = {"country": country, "cities": city_words + places}
    if pay is not None and pay > 0 and not currency:
        pass  # unknown currency for 'Other': no pay floor rather than a wrong one
    elif pay is not None and pay > 0:
        if currency == "INR":
            home["min_ctc_lpa"] = round(pay / 100000, 1) if pay > 1000 else pay  # lakhs either way
        else:
            home["min_salary"] = {"currency": currency, "annual": int(pay)}
    slug = re.sub(r"[^a-z0-9]+", "-", titles[0]).strip("-")[:40] or "my-search"
    header = {
        "name": slug,
        "active": True,
        "pack": pack,
        "daily_cap": 10,
        "titles_include": titles,
        "titles_exclude": EXCLUDE_FOR[pack],
        "max_years_required": int((years or 3) + 3),
        "home": home,
        "markets": [],
        "companies": "data/target_companies.yaml" if pack == "software" else "data/healthcare_companies.yaml",
    }
    profile = "---\n" + yaml.safe_dump(header, sort_keys=False, allow_unicode=True, width=110) + "---\n"
    profile += f"{SETUP_MARK} Change it with the 'Change my job search' form.\n"
    # an example search left by the old setup workflow, or one from an earlier setup form, would run
    # alongside this one: switch it off (searches you made yourself are left alone)
    replaced = False
    pdir = root / "me" / "profiles"
    for old in sorted(pdir.glob("*.md")) if pdir.is_dir() else []:
        example = root / "examples" / "me" / "profiles" / old.name
        text = old.read_text(encoding="utf-8")
        is_example = example.exists() and text == example.read_text(encoding="utf-8")
        if old.name != f"{slug}.md" and (is_example or SETUP_MARK in text):
            out.files[f"me/profiles/{old.name}"] = re.sub(r"(?m)^active:\s*\w+", "active: false", text, count=1)
            replaced = replaced or SETUP_MARK in text
    out.files.update(
        {
            "me/identity.yaml": _dump(ident, _ID_HEADER),
            "me/bank.yaml": _dump(bank, "# Your CV lines, copied word for word from the CV you pasted. Edit freely.\n"),
            f"me/profiles/{slug}.md": profile,
        }
    )
    n_bul = sum(len(e["bullets"]) for e in bank["experience"]) + sum(len(p["bullets"]) for p in bank["projects"])
    masked = re.sub(r"(?<=^.)[^@]*(?=@)|(?<=@.)[^.]*(?=\.)", lambda m: "•" * len(m.group(0)), email)
    out.notes = [
        f"Saved your details (employers will reply to {masked}; wrong? fill the setup form again), "
        f"your time zone ({tz}) and a job search for {len(titles)} title(s)."
        + (" This replaced your earlier setup." if replaced else ""),
        f"Copied {n_bul} CV line(s) from {len(bank['experience'])} job(s) and {len(bank['projects'])} project(s), "
        "word for word, and checked every one against the CV you pasted. Jobs read from your CV: "
        + "; ".join(f"{e['company'] or '?'} ({e['title'] or 'title not found'})" for e in bank["experience"][:6])
        + ". If one looks wrong, fix that line in your CV and fill the setup form again.",
        (f"jobpilot will never apply to {excluded} (your current employer)." if excluded else ""),
        "A test run has started. You'll get an email with the matching jobs in about 10 minutes.",
        "The bot does NOT submit applications yet: it prepares them. Use the 'Let the bot submit' form when you're ready.",
    ]
    out.notes = [n for n in out.notes if n]
    return out


def handle_answer(form: dict, root: Path) -> Outcome:
    q, a = _plain(form.get("Question (copy it from the email)", ""), 300), _plain(form.get("Your answer", ""), 1000)
    job = _plain(form.get("Job id (filled in for you)", ""), 40)
    if not q or not a:
        raise IntakeError("Please fill in both the question and your answer.")
    if len(re.findall(r"[a-z0-9]+", q.lower())) < 3:
        raise IntakeError(
            "Please copy the whole question from the email (at least a few words), so the answer is only used for it."
        )
    if is_legal_question(q):
        raise LegalQuestion(
            "that's a legal question (visa, sponsorship, work permission, citizenship, criminal record or "
            "equal opportunity). jobpilot never saves answers to these: it answers them by country rules, or "
            "you answer them yourself on the employer's form. There's nothing more to do here; you can close this."
        )
    ident = _identity(root)
    saved = ident.setdefault("questions", [])
    match = answer_pattern(q)
    saved[:] = [s for s in saved if not (isinstance(s, dict) and s.get("match") == match)]
    saved.append({"match": match, "answer": a, "from": "form"})
    out = Outcome(files={"me/identity.yaml": _dump(ident, _ID_HEADER)})
    if re.fullmatch(r"[0-9a-f]{16}", job or ""):
        out.requeue.append(job)
    out.notes = [
        "Saved your answer. It's used whenever a form asks this question again.",
        ("That job comes" if out.requeue else "Jobs waiting for this answer come")
        + " back in your next daily email"
        + (
            ", and the bot submits them if you've let it."
            if (ident.get("apply") or {}).get("auto_submit")
            else ", ready for you to submit."
        ),
    ]
    return out


def handle_search(form: dict, root: Path) -> Outcome:
    titles = _items(form.get("Job titles you want", ""), 12)
    if not titles:
        raise IntakeError("Please list at least one job title.")
    profiles = sorted((root / "me" / "profiles").glob("*.md")) if (root / "me" / "profiles").is_dir() else []
    if not profiles:
        raise IntakeError("Please do the 'Set me up' form first.")
    active = [p for p in profiles if re.search(r"(?m)^active:\s*true\b", p.read_text(encoding="utf-8"))]
    made = [p for p in active if SETUP_MARK in p.read_text(encoding="utf-8")]
    path = (made or active or profiles)[0]
    text = path.read_text(encoding="utf-8")
    m = re.match(r"^---\n(.*?)\n---\n?(.*)$", text, re.S)
    if not m:
        raise IntakeError("Your job search file couldn't be read; ask for help or re-run 'Set me up'.")
    header = yaml.safe_load(m.group(1)) or {}
    header["titles_include"] = titles
    avoid = _items(form.get("Words that rule a job out (optional)", ""), 20)
    if avoid:
        header["titles_exclude"] = list(dict.fromkeys((header.get("titles_exclude") or []) + avoid))
    places = _items(form.get("Other cities, or 'remote' (optional)", ""), 10)
    if places:
        home = header.setdefault("home", {})
        base = [c for c in home.get("cities", []) if c not in ("remote",)][:6]
        home["cities"] = list(dict.fromkeys(base + places))
    body = "---\n" + yaml.safe_dump(header, sort_keys=False, allow_unicode=True, width=110) + "---\n" + m.group(2)
    out = Outcome(files={f"me/profiles/{path.name}": body}, dry_run=True)
    out.notes = [f"Updated your job search to {len(titles)} title(s). A test run has started; results by email."]
    return out


def handle_add_job(form: dict, root: Path) -> Outcome:
    import json

    url = _plain(form.get("Job link", ""), 500)
    title, company = _plain(form.get("Job title", ""), 150), _plain(form.get("Company", ""), 100)
    if not re.fullmatch(r"https://[A-Za-z0-9.-]+\.[A-Za-z]{2,}(/\S*)?", url):
        raise IntakeError("Please paste the full job link, starting with https://")
    if not title or not company:
        raise IntakeError("Please give the job title and the company.")
    job = {
        "company": company,
        "title": title,
        "url": url,
        "location": _plain(form.get("Location (optional)", ""), 120),
        "description": re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", " ", form.get("Job description (paste it, optional)", ""))[
            :20000
        ],
        "source": "added by you",
    }
    path = root / "me" / "inbox.jsonl"
    old = path.read_text(encoding="utf-8") if path.exists() else ""
    if url in old:
        return Outcome(notes=["You've already added this job; it's in your next daily email."])
    out = Outcome(files={"me/inbox.jsonl": old + json.dumps(job, ensure_ascii=False) + "\n"})
    out.notes = [
        "Added. jobpilot scores it against your CV in the next run and it appears in your daily email with "
        "a tailored CV." + ("" if job["description"] else " Tip: pasting the job description gives a better match.")
    ]
    return out


def handle_pause(form: dict, root: Path) -> Outcome:
    choice = form.get("What should jobpilot do?", "").strip()
    if choice not in ("Pause (no runs)", "Resume"):
        raise IntakeError("Please pick Pause or Resume.")
    pdir = root / "me" / "profiles"
    profiles = sorted(pdir.glob("*.md")) if pdir.is_dir() else []
    if not profiles:
        raise IntakeError("Please do the 'Set me up' form first.")
    marker = root / "me" / "paused.txt"
    files: dict[str, str] = {}
    if choice == "Resume":
        names = marker.read_text(encoding="utf-8").split() if marker.exists() else []
        if not names:
            return Outcome(notes=["jobpilot isn't paused, so there was nothing to resume."])
        for p in profiles:
            if p.stem in names:
                files[f"me/profiles/{p.name}"] = re.sub(
                    r"(?m)^active:\s*\w+", "active: true", p.read_text(encoding="utf-8"), count=1
                )
        files["me/paused.txt"] = ""
        return Outcome(files=files, notes=["jobpilot is running again."])
    active = [p for p in profiles if re.search(r"(?m)^active:\s*true\b", p.read_text(encoding="utf-8"))]
    if not active:
        return Outcome(notes=["jobpilot is already paused. Use this form again and pick Resume to start it."])
    for p in active:
        files[f"me/profiles/{p.name}"] = re.sub(
            r"(?m)^active:\s*\w+", "active: false", p.read_text(encoding="utf-8"), count=1
        )
    files["me/paused.txt"] = "\n".join(p.stem for p in active) + "\n"
    return Outcome(
        files=files,
        notes=[
            "Paused: nothing will be prepared or submitted. You may still get a short daily email about jobs "
            "already waiting. Use this form again and pick Resume to start it."
        ],
    )


def handle_submit_switch(form: dict, root: Path) -> Outcome:
    choice = form.get("Should the bot press Submit for you?", "").strip()
    if _secret_set():
        raise IntakeError(
            "This repository's JOBPILOT_LOCAL_CONFIG_B64 secret decides auto-submit, and it wins over this form, "
            "so this form can't change it. Change `apply: auto_submit` in that secret instead."
        )
    ident = _identity(root)
    if choice.startswith("No"):
        ident.setdefault("apply", {})["auto_submit"] = False
        return Outcome(
            files={"me/identity.yaml": _dump(ident, _ID_HEADER)},
            notes=["Done: the bot only prepares applications now."],
        )
    if not choice.startswith("Yes"):
        raise IntakeError("Please pick Yes or No.")
    if (
        not _checked(form.get("Before you switch it on", ""))
        or re.sub(r"[\s.!]+$", "", form.get("Type: I understand", "").strip()).lower() != SUBMIT_PHRASE.lower()
    ):
        raise IntakeError(
            f"To let the bot submit, tick the box and type exactly: {SUBMIT_PHRASE}. Nothing was changed."
        )
    cap = _number(form.get("Most applications per day", "") or "10", "The daily limit", 1, MAX_DAILY_CAP)
    ident.setdefault("apply", {})["auto_submit"] = True
    ident["daily_application_cap"] = int(cap or 10)
    return Outcome(
        files={"me/identity.yaml": _dump(ident, _ID_HEADER)},
        notes=[
            f"Done: from the next run the bot submits up to {int(cap or 10)} applications a day, each with your tailored CV."
        ],
    )


FORMS = {
    "jobpilot-setup": "setup",
    "jobpilot-answer": "answer",
    "jobpilot-search": "search",
    "jobpilot-pause": "pause",
    "jobpilot-submit": "submit",
}


# a form is recognised by a question only it asks (labels on forms apply only if they already exist)
SIGNATURES = [
    ("Your CV (paste the whole text)", "setup"),
    ("Your answer", "answer"),
    ("Should the bot press Submit for you?", "submit"),
    ("What should jobpilot do?", "pause"),
    ("Words that rule a job out (optional)", "search"),
    ("Job link", "add"),
]


def detect_kind(body: str) -> str:
    form = parse_form(body)
    for label, kind in SIGNATURES:
        if label in form:
            return kind
    return ""


OVERRIDE_NOTE = (
    "Note: this repository also has the JOBPILOT_LOCAL_CONFIG_B64 secret. Answers from this form are used "
    "alongside the secret's; if the secret answers the same question, the secret's answer is used. Other settings "
    "the secret sets (such as auto-submit) keep the secret's value."
)


def _secret_set() -> bool:
    import os

    return os.environ.get("HAS_LOCAL_SECRET", "").lower() == "true"


def handle(kind: str, body: str, root: Path, synonyms_for=None) -> Outcome:
    out = _handle(kind, body, root, synonyms_for)
    if _secret_set() and kind in ("setup", "answer", "auto"):
        out.notes.append(OVERRIDE_NOTE)
    return out


def _handle(kind: str, body: str, root: Path, synonyms_for=None) -> Outcome:
    form = parse_form(body)
    if kind == "auto":
        kind = detect_kind(body)
    if kind == "setup":
        return handle_setup(form, root, synonyms_for or _pack_synonyms(root))
    if kind == "answer":
        return handle_answer(form, root)
    if kind == "search":
        return handle_search(form, root)
    if kind == "pause":
        return handle_pause(form, root)
    if kind == "add":
        return handle_add_job(form, root)
    if kind == "submit":
        return handle_submit_switch(form, root)
    raise IntakeError("This form isn't one jobpilot knows.")


def _pack_synonyms(root: Path):
    def load(pack: str) -> dict[str, str]:
        data = yaml.safe_load((root / "packs" / f"{pack}.yaml").read_text(encoding="utf-8")) or {}
        return {str(k): str(v) for k, v in (data.get("synonyms") or {}).items()}

    return load
