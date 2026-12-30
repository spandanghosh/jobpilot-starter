from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field, asdict


@dataclass
class Job:
    company: str
    title: str
    url: str
    location: str = ""
    description: str = ""  # plain text
    source: str = ""  # greenhouse | lever | ashby | indeed | linkedin | manual
    ats: str = ""  # greenhouse | lever | ashby | workday | other
    posted_at: str = ""
    salary_min: float | None = None
    salary_max: float | None = None
    salary_currency: str = ""
    company_sponsor: bool | None = None
    # filled in by the pipeline
    country: str = ""
    market: str = ""  # india | <country>
    score: float = 0.0
    score_reasons: list[str] = field(default_factory=list)
    tier: str = ""  # A auto | B review | C referral
    status: str = "new"
    profile: str = ""  # which job-search profile picked it

    @property
    def id(self) -> str:
        key = re.sub(r"[?#].*$", "", self.url.strip().lower())
        return hashlib.sha256(key.encode()).hexdigest()[:16]

    def to_dict(self) -> dict:
        d = asdict(self)
        d["id"] = self.id
        return d


_TAG_RE = re.compile(r"<[^>]+>")


def html_to_text(html: str) -> str:
    import html as _h

    text = re.sub(r"(?i)<br\s*/?>|</p>|</li>|</h\d>", "\n", html or "")
    text = _TAG_RE.sub(" ", text)
    text = _h.unescape(_h.unescape(text))
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n", text).strip()
