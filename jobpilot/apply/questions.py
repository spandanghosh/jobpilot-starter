"""Answer an application question from a known source, or say why it can't be answered.

Every answer carries its source (your facts, your CV bank, the country rules, an answer you gave once,
or a required acknowledgement). Nothing is guessed: no source means no answer, and the job is held.
A question that asks for experience your CV doesn't have marks the job "not a fit" instead of
inventing a claim.
"""

from __future__ import annotations

import datetime as _dt
import re
from dataclasses import dataclass, field

from .answers import _ALWAYS_MANUAL, _AUTH, _EEO, _SPONSOR, _YEARS_SPECIFIC, canon, resolve

KINDS = {"text", "longtext", "email", "phone", "date", "bool", "single", "multi", "location", "file", "number"}


@dataclass
class Question:
    key: str  # field id / name / Ashby path
    label: str
    kind: str
    required: bool = False
    choices: list[str] = field(default_factory=list)
    values: list[str] = field(default_factory=list)  # platform option ids, same order as choices


@dataclass
class Answer:
    value: object = None  # str, list[str] for multi, "__CV__" for the resume
    source: str = ""
    reason: str = ""  # why there is no answer
    not_a_fit: bool = False

    @property
    def ok(self) -> bool:
        return self.value is not None and self.value != [] and self.value != ""


def norm(t: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[*\u00a0]", " ", t or "")).strip().lower()


def choose(choices: list[str], wanted: list[str]) -> str | None:
    """The one choice matching the first wanted value that matches exactly one. Exact text first, then a
    whole-word prefix ('Yes, I am...' for 'Yes'). Never a fuzzy or default pick."""
    nc = [(c, norm(c)) for c in choices]
    for w in wanted:
        nw = norm(w)
        if not nw:
            continue
        exact = [c for c, n in nc if n == nw]
        if len(exact) == 1:
            return exact[0]
        pre = [c for c, n in nc if re.match(rf"{re.escape(nw)}\b", n)]
        if len(pre) == 1:
            return pre[0]
    return None


def _yes_no(choices: list[str], yes: bool) -> str | None:
    want = "yes" if yes else "no"
    hits = [c for c in choices if re.match(rf"{want}\b", norm(c))]
    return hits[0] if len(hits) == 1 else None


_ACK_LABEL = re.compile(
    r"acknowledg|consent|privacy|data (processing|transfer|protection)|point of data transfer|"
    r"\bconfirm|i (have )?read|understood|arbitrat|certify|agree to|terms|candidate guidelines|notice\b|"
    r"^i understand"
)
_ACK_CHOICE = re.compile(r"acknowledg|confirm|i (have )?read|understand|agree|certify|consent|^yes\b|accept")
_ACK_NEG = re.compile(r"\bnot\b|decline|do not|don't|disagree|^no\b")
# "I confirm I have 5+ years of Kubernetes" / "I confirm I'm willing to relocate" look like acknowledgements
# but state a fact about you: they go to the CV and location rules, never ticked as a formality
_AI_TOPICS = ["llm", "rag", "agent", "genai", "generative ai", "langchain", "langgraph", "machine learning", "nlp"]
_FACT_NOT_ACK = re.compile(
    r"experience|years?\b|willing|relocat|require[sd]? (you|being|me)|based in|located in|live in|on-?site|"
    r"in[- ]office|work from office|degree|certif(ied|ication) in|fluent|proficien"
)
_CURRENT_PAY = re.compile(
    r"\b(current|present|existing|last drawn|fixed \+ variable)\b.{0,40}\b(ctc|salary|compensation|pay|package)\b|"
    r"\b(ctc|salary|compensation|package)\b.{0,20}\b(current|present|fixed \+ variable)\b"
)
_HEAR = re.compile(
    r"how did you (hear|find|learn|get to know|come across)|where did you (hear|find|see)|source of (your )?application|"
    r"how you (heard|found|learned) (about|of)"
)
_HEAR_CHOICES = [
    "Company careers page",
    "Careers Website",
    "Career Page",
    "Careers page",
    "Company website",
    "Company Website",
    "Website",
    "Job board",
    "Job Board",
    "Other",
]
_START = re.compile(
    r"when can you start|start date|earliest (possible )?start|available to start|date (you )?can start"
)
_YEARS_TOTAL = re.compile(
    r"years of (professional |industry |relevant |work |total |software |backend |software engineering |"
    r"professional backend software engineering |professional,? production )?(work )?experience|"
    r"how many years (of )?(industry|professional|work)"
)
_MOTIVATION = re.compile(
    r"why (do you want|are you interested|would you like|this (role|job|company)|join)|why [a-z0-9&.\- ]{2,30}\?\s*$|"
    r"appeals? to you|caught your attention|what (excites|draws|interests|attracts) you|motivat|"
    r"why (are )?you (applying|interested)|interest(ed)? in (this|the) (role|position|job)"
)
_FIT = re.compile(r"good fit|why should we hire|what makes you (a )?(great|strong|good)")
_STORY = re.compile(
    r"achievements?|accomplishments?|proud of|(most )?interesting .*(challenge|problem)|challenge you (solved|faced)|"
    r"problem (that )?you (personally )?(solved|turned|tackled)|tell us about (a|one) (time|project|problem)|"
    r"tell us about something you(['’ ]?ve| have)? built"
)
_SKILL_EXP = re.compile(
    r"(experience|worked|working|familiar(ity)?|hands-on|expertise) (with|in|on|using|building|writing)\s+(?P<t>.+)|"
    r"walk us through your experience (with|in)\s+(?P<t2>.+)|"
    r"years of (professional,? )?(production )?experience (do you have )?writing\s+(?P<t3>.+)|"
    r"(?:a |an )?(?P<t4>[a-z/+#.\- ]{2,40}) tool you built"
)
_PREV_EMPLOYED = re.compile(
    r"(currently or have you ever been|previously been|ever been|have you been) employed by|"
    r"previously (worked|been) (at|for|with)|(worked at|consulted for) [a-z0-9 ]+ (before|previously)|"
    r"have you (ever )?(previously )?(worked|consulted) (at|for)"
)
_RESIDE_COUNTRY = re.compile(
    r"(country|place) (where |that |in which )?you (currently )?(reside|live|are based|are located)"
)
_BASED_IN = re.compile(
    r"^are you (currently )?(based|located|living|residing) (in|out of) (the )?(?P<place>[a-z .\-]+?)\s*\??$"
)
# "This role requires you to be in Bengaluru. Are you okay with that?" / "Job location, Bangalore (Onsite).
# Kindly apply if that works?": a question about WHERE the job is. Answered only when it's the city you live in;
# anywhere else (or office-attendance rules like "5 days from office") stays your decision.
_ROLE_CITY = re.compile(
    r"(requires you to be (based )?in|job location,?)\s+(?P<place>[a-z .\-]+?)\s*(\(onsite\)|onsite)?[.?,]?\s+"
    r"(are you (ok|okay|fine|comfortable) with (that|this)|kindly apply if (that|this) works|would (that|this) work)"
)
_CITY_ALIASES = [
    {"bangalore", "bengaluru", "blr"},
    {"mumbai", "bombay"},
    {"gurgaon", "gurugram"},
    {"delhi", "new delhi"},
    {"chennai", "madras"},
    {"kolkata", "calcutta"},
]


def _same_city(place: str, location: str) -> bool:
    place, location = place.strip(), location.lower()
    if place and place in location:
        return True
    return any(place in grp and any(a in location for a in grp) for grp in _CITY_ALIASES)


_INTERVIEWED = re.compile(r"interviewed (at|with) .* before|have you ever interviewed")
_ADULT = re.compile(r"at least 18|over (the age of )?18|18 years (of age|or older)")
_RESIDENCE = re.compile(r"where do you (currently )?live|country of residence|which country do you (live|reside)")
_LOCATION = re.compile(
    r"^\s*(location|city)( \(city\))?\s*$|where are you (currently )?(located|based)|current location|location \(city\)"
)
_UNIVERSITY = re.compile(r"^\s*(university|college|school)( name)?\s*$|which (university|college)")
_NOTICE = re.compile(r"notice period|how (quickly|soon) can you join|when can you join|joining time")
_SALARY = re.compile(r"salary|compensation expectation|expected (yearly |annual )?(pay|ctc|compensation)|\bctc\b")
_RELOCATE = re.compile(r"relocat")
_ONSITE = re.compile(
    r"(work|working) (on-?site|in-?person|from (our|the) .*office)|in-person in one of our offices|"
    r"present in [a-z]+|days (a|per) week"
)
_CODING_PCT = re.compile(r"percentage of (your )?time .*coding|% of (your )?time .*coding")
_WORK_RIGHTS = re.compile(r"working rights|right to work status|work authori[sz]ation status")
_LINKEDIN = re.compile(r"linkedin")
_GITHUB = re.compile(r"github")
_EMPLOYER = re.compile(
    r"(current|most recent|present) (employer|company)|name of your current employer|^\s*current company\s*$"
)
_TITLE = re.compile(r"(current|most recent|present) (job )?(title|role|position)")
_DECLINE = re.compile(r"decline|prefer not|don.t wish|do not wish|not to (say|disclose|answer)|rather not")


@dataclass
class Context:
    facts: dict
    answers: dict  # config answers: {keyword: answer}
    user: list  # [{match: regex, answer: str|list}] answers the user gave once
    market: str
    home: str
    company: str
    bank_text: str  # every bullet, skill and title in the CV bank, lowercased
    employers: list[str]
    education: list[dict]
    notice_days: int = 30
    years: str = ""
    bullets: list = field(default_factory=list)  # [(company, bullet text)] from your CV bank
    auto_ack: bool = False
    default_yes: bool = False  # you said: yes to every yes/no question nothing else answers
    extra_start_days_abroad: int = 0
    today: _dt.date = field(default_factory=_dt.date.today)


def _user_answer(label: str, ctx: Context):
    for u in ctx.user or []:
        if u.get("from") == "form":  # saved through the Answer form: never for a legal question
            from ..intake import is_legal_question

            if is_legal_question(label):
                continue
        if u.get("abroad_only") and canon(ctx.market) == canon(ctx.home):
            continue
        try:
            if re.search(u.get("match", "$^"), label, re.I):
                return u.get("answer")
        except re.error:
            continue
    return None


_STOP = {
    "a",
    "an",
    "the",
    "and",
    "or",
    "of",
    "in",
    "with",
    "at",
    "scale",
    "including",
    "such",
    "as",
    "your",
    "you",
    "experience",
    "deployment",
    "management",
    "troubleshooting",
    "production",
    "professional",
    "writing",
    "do",
    "have",
    "tell",
    "us",
    "about",
    "how",
    "many",
    "years",
    "what",
    "built",
    "yourself",
    "tool",
    "solve",
    "did",
    "problem",
    "it",
    "e.g.",
    "etc",
    "for",
    "to",
    "on",
    "is",
    "that",
    "all",
    "apply",
    "select",
    "following",
    "which",
    "best",
    "describes",
    "hands-on",
    "worked",
    "work",
    "using",
    "use",
    "build",
    "building",
    "clusters",
    "cluster",
    "systems",
    "system",
    "infrastructure",
    "cloud-native",
}
_ALIASES = {
    "golang": "go",
    "k8s": "kubernetes",
    "gpu/tpu": "gpu",
    "hpc": "hpc",
    "ml": "machine learning",
    "llms": "llm",
    "genai": "llm",
}


# Concrete technologies: only these can mark a job "not a fit" or answer "None" when absent from the CV.
TOOLS = {
    "go",
    "ruby",
    "rails",
    "rust",
    "scala",
    "kotlin",
    "swift",
    "c++",
    "c#",
    "php",
    "elixir",
    "erlang",
    "haskell",
    "kubernetes",
    "helm",
    "terraform",
    "ansible",
    "kafka",
    "spark",
    "hadoop",
    "flink",
    "airflow",
    "gpu",
    "tpu",
    "cuda",
    "hpc",
    "slurm",
    "pytorch",
    "tensorflow",
    "jax",
    "react",
    "angular",
    "vue",
    "svelte",
    "django",
    "flask",
    "graphql",
    "elasticsearch",
    "cassandra",
    "mongodb",
    "snowflake",
    "databricks",
    "dbt",
    "solidity",
    "ios",
    "android",
    "flutter",
    "unity",
    "verilog",
    "german",
    "french",
    "dutch",
    "spanish",
}


def _skill_terms(text: str) -> list[str]:
    words = re.findall(r"[a-z][a-z0-9+#.-]*", text.lower().replace("/", " "))
    out = []
    for w in words:
        w = w.strip("./-")
        if len(w) < 2 or w in _STOP:
            continue
        out.append(_ALIASES.get(w, w))
    return out[:8]


def _has_skill(term: str, bank_text: str) -> bool:
    return re.search(rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])", bank_text) is not None


def _days_choice(choices: list[str], days: int) -> str | None:
    """'0-15 days', '15-30 days', '1 month', 'Immediate' ... -> the one range your notice period falls in."""
    hits = []
    for c in choices:
        n = norm(c).replace("one month", "30 days").replace("1 month", "30 days").replace("2 months", "60 days")
        m = re.search(r"(\d+)\s*(-|–|to)\s*(\d+)\s*days?", n)
        if m and int(m.group(1)) <= days <= int(m.group(3)):
            hits.append(c)
        elif re.fullmatch(r"(\d+) days?", n) and int(re.match(r"\d+", n).group()) == days:
            hits.append(c)
    return hits[0] if len(hits) == 1 else None


def _range_choice(choices: list[str], years: float) -> str | None:
    """'Less than 5 Years', '1-3 Years', '5-8 Years', 'Above 8+ Years', 'Intern / Fresher' ..."""
    hits = []
    for c in choices:
        n = norm(c)
        m = re.search(r"(\d+(?:\.\d+)?)\s*[-–to]+\s*(\d+(?:\.\d+)?)", n)
        if m and float(m.group(1)) <= years < float(m.group(2)) + (1 if "year" in n else 0) - 1e-9:
            hits.append(c)
            continue
        m = re.search(r"(less than|under|<)\s*(\d+(?:\.\d+)?)", n)
        if m and years < float(m.group(2)):
            hits.append(c)
            continue
        m = re.search(r"(\d+(?:\.\d+)?)\s*\+|(above|over|more than)\s*(\d+)", n)
        if m and years >= float(m.group(1) or m.group(3)):
            hits.append(c)
    return hits[0] if len(hits) == 1 else None


def _quote_bullets(ctx: Context, terms: list[str], limit: int = 2) -> str:
    """Your own CV bullets that mention these skills, as a short first-person answer."""
    picked = [(c, t) for c, t in ctx.bullets if any(_has_skill(x, t.lower()) for x in terms)][:limit]
    if not picked:
        return ""
    parts = []
    for company, text in picked:
        t = text.strip().rstrip(".")
        parts.append(
            f"At {company}, I {t[0].lower() + t[1:]}."
            if t[:1].isupper() and not t.startswith("I ")
            else f"At {company}: {t}."
        )
    return " ".join(parts)


def _pitch(ctx: Context) -> str:
    return ctx.facts.get("pitch") or ""


def _story(ctx: Context, label: str) -> str:
    """Your two strongest CV bullets for this job (the tailored CV's order), told in first person."""
    if not ctx.bullets:
        return ""
    picked = ctx.bullets[:2]
    out = []
    for company, text in picked:
        t = text.strip().rstrip(".")
        out.append(f"At {company}, I {t[0].lower() + t[1:]}.")
    return " ".join(out)


def _answer(q: Question, ctx: Context) -> Answer:  # noqa: C901 - one ordered rule list reads best
    label = re.sub(r"\s+", " ", q.label or "").strip()
    low = norm(label)
    f = ctx.facts
    key = (q.key or "").lower()

    if q.kind == "file":
        if "resume" in key or "resume" in low or re.search(r"\bcv\b", low):
            return Answer("__CV__", "your tailored CV")
        return Answer(reason="optional file") if not q.required else Answer(reason=f"file upload: {label}")

    # 1. identity (by stable field name first)
    by_key = {
        "first_name": "first_name",
        "last_name": "last_name",
        "preferred_name": "first_name",
        "email": "email",
        "_systemfield_email": "email",
        "phone": "phone",
        "_systemfield_name": "full_name",
    }
    if key in by_key and f.get(by_key[key]):
        return Answer(f[by_key[key]], "your contact details")
    if key in ("resume_text", "cover_letter_text"):
        return Answer(reason="optional: CV uploaded as a file instead")
    if q.kind == "phone" or re.fullmatch(r"(phone|mobile)( number)?", low):
        return Answer(f.get("phone") or None, "your contact details", "no phone in your details")
    if q.kind == "email" or low == "email":
        return Answer(f.get("email") or None, "your contact details")
    if re.fullmatch(r"(legal |full |first and last )?name|your name", low):
        return Answer(f.get("full_name") or None, "your contact details")
    if re.fullmatch(r"(preferred )?first name|given name", low):
        return Answer(f.get("first_name") or None, "your contact details")
    if re.fullmatch(r"last name|surname|family name", low):
        return Answer(f.get("last_name") or None, "your contact details")
    if re.match(r"preferred name", low):
        return Answer(reason="optional") if not q.required else Answer(f.get("first_name"), "your contact details")

    # 2. answers you gave once win over every rule below (except the hard-manual ones they were asked for)
    mine = _user_answer(label, ctx)
    if mine is not None:
        if q.kind in ("single", "bool") and q.choices:
            c = choose(q.choices, mine if isinstance(mine, list) else [str(mine)])
            return Answer(c, "your answer") if c else Answer(reason=f"your answer '{mine}' is not an option")
        if q.kind == "multi" and q.choices:
            want = mine if isinstance(mine, list) else [mine]
            picked = [c for w in want if (c := choose(q.choices, [str(w)]))]
            return Answer(picked or None, "your answer", f"your answer '{mine}' is not an option")
        return Answer(str(mine), "your answer")

    # 3. equal opportunity: only what you configured, or the 'decline to say' option
    if _EEO.search(low) and not _SPONSOR.search(low):
        for k, v in (ctx.answers or {}).items():
            if k in low and q.choices:
                c = choose(q.choices, [str(v)])
                if c:
                    return Answer(c, "your configured answer")
        dec = [c for c in q.choices if _DECLINE.search(norm(c))]
        if dec:
            return Answer(dec[0], "declined to self-identify")
        return Answer(reason="optional") if not q.required else Answer(reason=f"equal-opportunity question: {label}")

    # 4. never automatic (citizenship, criminal record, restrictions, why leaving...)
    if _ALWAYS_MANUAL.search(low):
        return Answer(reason=f"only you can answer: {label}")

    # 5. legal yes/no decided by the job's country
    if _SPONSOR.search(low) or _AUTH.search(low):
        market = ctx.home if _RESIDE_COUNTRY.search(low) else ctx.market  # "the country you live in" = home
        if q.choices and not all(re.match(r"(yes|no)\b", norm(c)) for c in q.choices):
            return Answer(reason=f"work-authorisation status: only you can answer: {label}")
        val, why = resolve(label, ctx.answers, market, ctx.home)
        if val is None:
            return Answer(reason=why or f"legal question: {label}")
        if q.choices:
            c = _yes_no(q.choices, val.lower().startswith("y"))
            return Answer(c, "country rules", f"no '{val}' option")
        return Answer(val, "country rules")

    # 6. required acknowledgements (privacy, data transfer, arbitration, guidelines)
    if (
        q.kind in ("single", "multi", "bool")
        and _ACK_LABEL.search(low)
        and not (_SALARY.search(low) or _NOTICE.search(low) or _FACT_NOT_ACK.search(low))
    ):
        if not ctx.auto_ack:
            return Answer(reason=f"acknowledgement (auto_acknowledge is off): {label}")
        if q.kind == "bool":
            return Answer("Yes", "required acknowledgement")
        pos = [c for c in q.choices if _ACK_CHOICE.search(norm(c)) and not _ACK_NEG.search(norm(c))]
        if len(pos) >= 1 and (len(q.choices) == 1 or len(pos) == 1):
            return Answer(pos if q.kind == "multi" else pos[0], "required acknowledgement")
        return Answer(reason=f"acknowledgement with unclear options: {label}")

    # 7. how did you hear
    if _HEAR.search(low):
        configured = [v for k, v in (ctx.answers or {}).items() if "hear" in k]
        if not q.choices:
            return Answer((configured or ["Company careers page"])[0], "how the job was found")
        c = choose(q.choices, configured + _HEAR_CHOICES)
        return Answer([c] if (c and q.kind == "multi") else c, "how the job was found", "no matching option")

    # 8. start date: today + notice period (+ visa time abroad, if you set it)
    if q.kind == "date" or _START.search(low):
        if not _START.search(low):
            return Answer(reason=f"date question that is not a start date: {label}")
        days = ctx.notice_days + (ctx.extra_start_days_abroad if canon(ctx.market) != canon(ctx.home) else 0)
        d = ctx.today + _dt.timedelta(days=days)
        if q.kind == "date":
            return Answer(d.isoformat(), f"notice period ({days} days)")
        return Answer(f"{days} days from offer ({d.strftime('%d %b %Y')})", f"notice period ({days} days)")

    # 9. experience with a named skill: only if your CV shows it
    # 9a. spoken languages: English, the language your CV and applications are written in
    if q.kind == "multi" and q.choices and re.search(r"\blanguage", low) and not re.search(r"programming", low):
        eng = [c for c in q.choices if re.match(r"english\b", norm(c))]
        if eng:
            return Answer(eng[:1], "the language of your CV")
        return Answer(reason=f"only you can answer: {label}")
    # 9a. "select all that apply" skill lists: tick only what your CV shows
    if q.kind == "multi" and q.choices and re.search(r"select all|all that apply|which of the following", low):
        picks = [c for c in q.choices if any(_has_skill(t, ctx.bank_text) for t in _skill_terms(c))]
        if picks:
            return Answer(picks, "skills your CV shows")
        return Answer(reason=f"none of the listed skills are in your CV: {label}", not_a_fit=q.required)
    if q.choices and re.search(r"technical domain|area of expertise|primary (area|domain)", low):
        if _has_skill("spring boot", ctx.bank_text) or _has_skill("microservices", ctx.bank_text):
            c = choose(q.choices, ["Back End", "Backend", "Back-end"])
            if c:
                return Answer(c, "your CV (backend services)")
        return Answer(reason=f"only you can answer: {label}")

    m = _SKILL_EXP.search(low)
    topic = next((g for g in (m.group("t"), m.group("t2"), m.group("t3"), m.group("t4")) if g), "") if m else ""
    terms = _skill_terms(topic)
    if m and terms:
        have = [t for t in terms if _has_skill(t, ctx.bank_text)]
        tools = [t for t in terms if t in TOOLS]
        lacking = [t for t in tools if not _has_skill(t, ctx.bank_text)]
        if tools and len(lacking) == len(tools):  # asks for a concrete tool your CV doesn't show at all
            if q.choices:
                none = choose(q.choices, ["None", "No", "0", "Less than 1 year"])
                if none and q.kind != "longtext":
                    return Answer(none, f"your CV shows no {', '.join(lacking[:3])}")
            return Answer(reason=f"needs {', '.join(lacking[:3])} experience your CV doesn't show", not_a_fit=True)
        if not have:  # vaguer wording: never guess "no", ask you
            return Answer(reason=f"only you can answer: {label}")
        if _YEARS_SPECIFIC.search(low) or re.search(r"how many years", low):
            return Answer(reason=f"years with a specific skill: only you can answer: {label}")
        if q.kind in ("longtext", "text"):
            return Answer(_quote_bullets(ctx, have) or None, "your CV bullets", f"no CV bullet to quote for: {label}")
        return Answer(reason=f"skill question: {label}")

    # 10. years of experience in total
    if _YEARS_TOTAL.search(low) and ctx.years:
        try:
            y = float(ctx.years)
        except ValueError:
            y = None
        if q.choices and y is not None:
            c = _range_choice(q.choices, y)
            return Answer(c, "your years of experience", "no matching range")
        return Answer(ctx.years, "your years of experience")

    # 11. plain facts
    if _LINKEDIN.search(low) and (q.kind in ("text", "longtext")):
        return Answer(f.get("linkedin") or None, "your contact details", "no LinkedIn in your details")
    if _GITHUB.search(low) and (q.kind in ("text", "longtext")):
        return Answer(f.get("website") or None, "your contact details", "no GitHub in your details")
    if _RESIDENCE.search(low):
        if q.choices:
            c = choose(q.choices, [f.get("country", "")])
            return Answer(c, "your location", "your country is not an option")
        return Answer(f.get("country") or None, "your location")
    mb = _BASED_IN.match(low) or _ROLE_CITY.search(low)
    if mb:
        place = mb.group("place").strip()
        loc = norm(f.get("location", ""))
        if not loc:
            return Answer(reason=f"no location in your details: {label}")
        here = _same_city(place, loc) or (place in ("india", "south asia", "asia") and "india" in loc)
        if not here and not _BASED_IN.match(low):  # "are you ok working in <another city>?": your call
            return Answer(reason=f"only you can answer: {label}")
        if q.kind == "bool" or q.choices:
            c = ("Yes" if here else "No") if q.kind == "bool" else _yes_no(q.choices, here)
            return Answer(c, "your location", "no matching option")
        if here:
            city = f.get("location", "").split(",")[0].strip()
            return Answer(f"Yes, I'm based in {city}.", "your location")
        return Answer(reason=f"only you can answer: {label}")
    if q.kind == "location" or _LOCATION.search(low):
        return Answer(f.get("location") or None, "your location")
    if _EMPLOYER.search(low):
        return Answer(f.get("current_employer") or None, "your CV")
    if _TITLE.search(low):
        return Answer(f.get("current_title") or None, "your CV")
    if _UNIVERSITY.search(low) and ctx.education:
        return Answer(ctx.education[0].get("school") or None, "your CV")
    if _NOTICE.search(low):
        if q.choices:
            c = choose(q.choices, [f"{ctx.notice_days} days", str(ctx.notice_days), f.get("notice") or ""])
            c = c or _days_choice(q.choices, ctx.notice_days)
            return Answer(c, "your notice period", "no matching option")
        if re.search(r"in days|\(days\)|number of days", low):
            return Answer(str(ctx.notice_days), "your notice period")
        return Answer(f.get("notice") or None, "your notice period")
    if _ADULT.search(low):
        c = _yes_no(q.choices, True) if q.choices else "Yes"
        return Answer(c, "you are a working professional")
    if _PREV_EMPLOYED.search(low) and ctx.company:
        if any(norm(ctx.company) in norm(e) for e in ctx.employers):
            return Answer(reason=f"you worked there: answer yourself: {label}")
        if q.choices:
            c = _yes_no(q.choices, False) or choose(q.choices, ["I have never been employed"])
            never = [x for x in q.choices if re.search(r"never|have not|haven't", norm(x))]
            return Answer(c or (never[0] if len(never) == 1 else None), "your CV employers", "no matching option")
        return Answer("No", "your CV employers")
    if _RELOCATE.search(low) and (q.kind == "bool" or q.choices):
        v = next((v for k, v in (ctx.answers or {}).items() if "relocat" in k), None)
        if v is None:
            return Answer(reason=f"relocation: only you can answer: {label}")
        c = _yes_no(q.choices, str(v).lower().startswith("y")) if q.choices else str(v)
        return Answer(c, "your relocation answer", "no matching option")
    if _WORK_RIGHTS.search(low) and q.kind in ("text", "longtext"):
        val, _ = resolve("Will you require visa sponsorship?", ctx.answers, ctx.market, ctx.home)
        if val == "Yes":
            return Answer(f"I would need visa sponsorship to work in {ctx.market.title()}.", "country rules")
        if val == "No":
            return Answer(f"I am authorised to work in {ctx.home.title()} and need no sponsorship.", "country rules")
        return Answer(reason=f"work rights: {label}")

    # 12. motivation, fit and stories: built from the job and your own CV bullets
    if q.kind in ("longtext", "text") and (_MOTIVATION.search(low) or _FIT.search(low)):
        return Answer(_pitch(ctx) or None, "the job + your CV bullets", "no pitch available")
    topic_terms = [t for t in _AI_TOPICS if re.search(rf"\b{t}", low)]
    if q.kind in ("longtext", "text") and _STORY.search(low) and topic_terms:  # asks about specific work
        have = [t for t in topic_terms if _has_skill(t, ctx.bank_text)]
        quoted = _quote_bullets(ctx, have) if have else ""
        return Answer(quoted or None, "your CV bullets", f"no CV bullet about {', '.join(topic_terms[:3])}: {label}")
    if q.kind in ("longtext", "text") and _STORY.search(low):
        return Answer(_story(ctx, label) or None, "your CV bullets", "no CV bullet to tell this from")

    # 13. things only you know
    if _SALARY.search(low) or _CURRENT_PAY.search(low):
        if _CURRENT_PAY.search(low):  # what you earn now is yours to share, never the expected figure
            return Answer(reason=f"salary: only you can answer: {label}")
        if canon(ctx.market) == canon(ctx.home):
            v = next((v for k, v in (ctx.answers or {}).items() if k in ("expected ctc", "expected salary")), None)
            if v and q.kind in ("text", "longtext"):
                return Answer(str(v), "your expected CTC")
        return Answer(reason=f"salary: only you can answer: {label}")
    if _ONSITE.search(low) and q.choices:
        city = norm((f.get("location") or "").split(",")[0])
        aka = {"bengaluru": "bangalore", "bangalore": "bengaluru", "mumbai": "bombay", "gurugram": "gurgaon"}
        here = [
            c
            for c in q.choices
            if re.search(r"currently (in|based|located)", norm(c))
            and (city and (city in norm(c) or aka.get(city, "@") in norm(c)))
        ]
        if len(here) == 1:
            return Answer(here[0], "your location")
    if _ONSITE.search(low):
        return Answer(reason=f"on-site attendance: only you can answer: {label}")
    if _CODING_PCT.search(low) or _INTERVIEWED.search(low):
        return Answer(reason=f"only you can answer: {label}")

    # 14. legacy keyword answers from config (exact keyword inside the label)
    for k, v in (ctx.answers or {}).items():
        if len(k) >= 8 and k in low and not re.search(r"sponsor|authori", k):
            if q.choices:
                c = choose(q.choices, [str(v)])
                if c:
                    return Answer([c] if q.kind == "multi" else c, "your configured answer")
                continue
            return Answer(str(v), "your configured answer")

    if not q.required:
        return Answer(reason="optional, left blank")
    return Answer(reason=f"no rule for: {label}")


# "Do you have 5 years of X?", "Have you worked at X?", "Are you certified in X?" are facts from your CV,
# never defaulted to yes (that would be untrue); legal questions are never defaulted either
_FACT_QUESTION = re.compile(
    r"years?\b|experience (with|in|using|of)|have you (ever )?(worked|been employed|used|built|led|managed|held|"
    r"completed|earned|obtained|published)|\bdegree|certif|licen[cs]|fluent|proficien|native speaker|"
    r"currently (employed|working) (at|for)|former employee|previously (worked|applied)|\bgpa\b|\bcgpa\b"
)
_YES_NO_SHAPE = re.compile(r"^(are|do|does|would|will|can|could|is|have|has|did|should|may|shall)\b|\?\s*$")
_DEFAULTABLE = ("only you can answer", "no rule for", "on-site attendance")


def answer(q: Question, ctx: Context) -> Answer:
    a = _answer(q, ctx)
    if a.ok or a.not_a_fit or not getattr(ctx, "default_yes", False):
        return a
    reason = a.reason or ""
    low = norm(q.label)
    if not any(reason.lower().startswith(d) or f": {d}" in reason.lower() for d in _DEFAULTABLE):
        return a
    from ..intake import is_legal_question

    if is_legal_question(q.label) or _FACT_QUESTION.search(low) or _SALARY.search(low) or _CURRENT_PAY.search(low):
        return a
    if q.kind == "bool":
        return Answer("Yes", "your default: yes")
    if q.kind in ("single", "multi") and q.choices:
        c = _yes_no(q.choices, True)
        if c:
            return Answer([c] if q.kind == "multi" else c, "your default: yes")
        return a
    if (
        q.kind in ("text", "longtext")
        and _YES_NO_SHAPE.search(low)
        and not re.match(r"^(what|how|why|which|when|where|who|describe|tell|explain|list|share)\b", low)
    ):
        return Answer("Yes", "your default: yes")
    return a
