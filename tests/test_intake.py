"""No-code forms -> me/. Made-up person and CV only (no real personal data in tests)."""

import shutil
from pathlib import Path

import pytest
import yaml

from jobpilot import intake
from jobpilot.config import load_config, load_profile
from jobpilot.profiles import load_profiles

ROOT = Path(__file__).resolve().parents[1]

CV = """Alex Example
alex@example.com | +91 90000 00000 | Bengaluru

Summary
Backend engineer who builds Java and Python services and ships LLM features to production.

Experience
Example Payments — Software Engineer 2   Aug 2025 – Present
• Built a multi-step LLM agent pipeline in Python that triages merchant alerts and posts a verdict to Teams.
• Cut alert triage time by 40% for 300 merchants using FastAPI and Redis.
• Added an async pytest suite with mocked HTTP dependencies
  for the whole pipeline.
Example Bank | Software Engineer | Jun 2023 - Jul 2025
- Built Java and Spring Boot microservices for client onboarding checks across 12 countries.
- Migrated 20 batch jobs to Azure Functions.

Projects
Voice Assistant — side project
• Built a voice assistant with FastAPI, Redis and an open-weights LLM.

Education
Example University
B.Tech, Computer Science

Skills
Languages: Python, Java, SQL
Backend: Spring Boot, FastAPI, Redis
"""


def form(**fields) -> str:
    return "\n\n".join(f"### {k}\n\n{v if v != '' else intake.NO_RESPONSE}" for k, v in fields.items())


SETUP = dict(
    **{
        "First name": "Alex",
        "Last name": "Example",
        "Email": "alex@example.com",
        "Phone (with country code)": "+91 90000 00000",
        "LinkedIn (optional)": "",
        "City you live in": "Bengaluru",
        "Kind of work": "Software / AI / data",
        "Job titles you want": "backend engineer\nsoftware engineer\nAI Engineer",
        "Other cities, or 'remote' (optional)": "remote, hyderabad",
        "Years of work experience": "3",
        "Notice period (days)": "30",
        "Minimum yearly pay, in your currency (optional)": "2500000",
        "Your CV (paste the whole text)": CV,
    }
)


@pytest.fixture
def repo(tmp_path):
    for name in ("config.yaml", "packs", "examples", "data"):
        src = ROOT / name
        if src.is_dir():
            shutil.copytree(src, tmp_path / name, ignore=shutil.ignore_patterns("*.sqlite", "inbox.jsonl", "sponsors"))
        elif src.exists():
            shutil.copy(src, tmp_path / name)
    return tmp_path


def _save(root: Path, out: intake.Outcome) -> None:
    for rel, content in out.files.items():
        assert rel.startswith("me/")
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(content, encoding="utf-8")


def test_form_body_is_read_and_no_response_is_empty():
    f = intake.parse_form(form(**{"First name": "Alex", "LinkedIn (optional)": ""}))
    assert f == {"First name": "Alex", "LinkedIn (optional)": ""}
    assert intake.detect_kind(form(**SETUP)) == "setup"
    assert intake.detect_kind("a normal issue about something else") == ""


def test_setup_writes_working_files_with_cv_lines_word_for_word(repo):
    out = intake.handle("auto", form(**SETUP), repo)
    _save(repo, out)
    bank = load_profile(repo)
    texts = [b["text"] for e in bank["experience"] + bank["projects"] for b in e["bullets"]]
    assert len(texts) == 6
    flat = " ".join(CV.split())
    for t in texts:  # every line is in the CV exactly (a wrapped line is joined back together)
        assert t in flat, t
    assert bank["experience"][0]["company"] == "Example Payments"
    assert bank["experience"][0]["title"] == "Software Engineer 2"
    assert bank["experience"][1]["dates"] == "Jun 2023 - Jul 2025"
    assert all(b["tags"] for e in bank["experience"] for b in e["bullets"])
    cfg = load_config(repo)
    assert cfg["identity"]["first_name"] == "Alex" and cfg["identity"]["notice_period_days"] == 30
    assert cfg["apply"]["auto_submit"] is False  # setup never switches submitting on
    ident = yaml.safe_load((repo / "me/identity.yaml").read_text())
    assert ident["timezone"] == "Asia/Kolkata"
    profs = load_profiles(cfg, repo)
    assert profs and profs[0].name == "backend-engineer"
    assert "hyderabad" in profs[0].cfg["home"]["cities"] and profs[0].cfg["home"]["min_ctc_lpa"] == 25
    text = " ".join(out.notes)  # the reply is posted on the issue: the email only masked, no phone
    assert out.dry_run and "alex@example.com" not in text and "a•••@e••••••.com" in text and "9000" not in text


def test_setup_abroad_uses_local_currency_and_time_zone(repo):
    out = intake.handle(
        "setup",
        form(**{**SETUP, "City you live in": "Berlin", "Minimum yearly pay, in your currency (optional)": "60000"}),
        repo,
    )
    _save(repo, out)
    prof = yaml.safe_load((repo / "me/profiles/backend-engineer.md").read_text().split("---")[1])
    assert prof["home"]["country"] == "Germany" and prof["home"]["min_salary"] == {"currency": "EUR", "annual": 60000}
    assert yaml.safe_load((repo / "me/identity.yaml").read_text())["timezone"] == "Europe/Berlin"


@pytest.mark.parametrize(
    "change, words",
    [
        ({"Email": "not-an-email"}, "email"),
        ({"City you live in": "Atlantis"}, "city"),
        ({"Job titles you want": ""}, "job title"),
        ({"Your CV (paste the whole text)": "too short"}, "whole text"),
        ({"Your CV (paste the whole text)": "Education\n" + "School of Things\n" * 30}, "experience"),
        ({"Notice period (days)": "soon"}, "number"),
    ],
)
def test_setup_refuses_unusable_input_in_plain_words(repo, change, words):
    with pytest.raises(intake.IntakeError) as e:
        intake.handle("setup", form(**{**SETUP, **change}), repo)
    assert words in str(e.value).lower()


@pytest.mark.parametrize(
    "q",
    [
        "Will you now or in the future require visa sponsorship?",
        "Are you legally authorized to work in the United States?",
        "Are you a citizen of the EU?",
        "Have you ever been convicted of a criminal offence?",
        "What is your gender?",
        "Do you identify as a veteran?",
        "Do you have the right to work in the UK?",
    ],
)
def test_legal_questions_are_never_saved(repo, q):
    body = form(**{"Question (copy it from the email)": q, "Your answer": "Yes", "Job id (filled in for you)": ""})
    with pytest.raises(intake.IntakeError) as e:
        intake.handle("auto", body, repo)
    assert "never saves" in str(e.value)


def test_an_ordinary_answer_is_saved_once_and_its_job_retried(repo):
    _save(repo, intake.handle("setup", form(**SETUP), repo))
    body = form(
        **{
            "Question (copy it from the email)": "What tech stack are you most familiar with?",
            "Your answer": "Java, Spring Boot, Python !!python/object:os.system",
            "Job id (filled in for you)": "0123456789abcdef",
        }
    )
    out = intake.handle("answer", body, repo)
    _save(repo, out)
    out2 = intake.handle("answer", body, repo)  # same question again: replaced, not duplicated
    _save(repo, out2)
    qs = yaml.safe_load((repo / "me/identity.yaml").read_text())["questions"]
    assert len(qs) == 1 and qs[0]["answer"].startswith("Java") and out.requeue == ["0123456789abcdef"]
    import re

    assert re.search(qs[0]["match"], "What tech stack are you most familiar with?", re.I)


def test_submitting_needs_the_box_and_the_exact_phrase(repo):
    _save(repo, intake.handle("setup", form(**SETUP), repo))
    base = {"Should the bot press Submit for you?": "Yes, submit for me", "Most applications per day": "8"}
    for ack, phrase in [
        ("- [ ] I've checked", "I understand"),
        ("- [X] I've checked", "yes"),
        ("- [X] I've checked", ""),
    ]:
        with pytest.raises(intake.IntakeError):
            intake.handle(
                "submit", form(**base, **{"Before you switch it on": ack, "Type: I understand": phrase}), repo
            )
    assert load_config(repo)["apply"]["auto_submit"] is False
    with pytest.raises(intake.IntakeError):
        intake.handle(
            "submit",
            form(
                **{**base, "Most applications per day": "500"},
                **{"Before you switch it on": "- [X] ok", "Type: I understand": "I understand"},
            ),
            repo,
        )
    _save(
        repo,
        intake.handle(
            "submit",
            form(**base, **{"Before you switch it on": "- [X] ok", "Type: I understand": "I understand"}),
            repo,
        ),
    )
    cfg = load_config(repo)
    assert cfg["apply"]["auto_submit"] is True and cfg["daily_application_cap"] == 8
    _save(
        repo, intake.handle("submit", form(**{"Should the bot press Submit for you?": "No, I'll submit myself"}), repo)
    )
    assert load_config(repo)["apply"]["auto_submit"] is False


def test_pause_resume_and_change_search(repo):
    _save(repo, intake.handle("setup", form(**SETUP), repo))
    _save(repo, intake.handle("pause", form(**{"What should jobpilot do?": "Pause (no runs)"}), repo))
    assert load_profiles(load_config(repo), repo) == []
    _save(repo, intake.handle("pause", form(**{"What should jobpilot do?": "Resume"}), repo))
    out = intake.handle(
        "search",
        form(
            **{
                "Job titles you want": "data engineer",
                "Other cities, or 'remote' (optional)": "pune",
                "Words that rule a job out (optional)": "intern",
            }
        ),
        repo,
    )
    _save(repo, out)
    head = yaml.safe_load((repo / "me/profiles/backend-engineer.md").read_text().split("---")[1])
    assert (
        head["titles_include"] == ["data engineer"]
        and "intern" in head["titles_exclude"]
        and "staff" in head["titles_exclude"]
    )
    assert "pune" in head["home"]["cities"] and head["active"] is True
    assert load_profiles(load_config(repo), repo)


def test_forms_on_github_match_what_the_reader_expects():
    labels = set()
    for f in (ROOT / ".github" / "ISSUE_TEMPLATE").glob("*-*.yml"):
        for el in yaml.safe_load(f.read_text())["body"]:
            if el["type"] != "markdown":
                labels.add(el["attributes"]["label"])
    for key in SETUP:
        assert key in labels, key
    for label, _kind in intake.SIGNATURES:
        assert label in labels
    city = next(
        el
        for el in yaml.safe_load((ROOT / ".github/ISSUE_TEMPLATE/1-setup.yml").read_text())["body"]
        if el.get("id") == "city"
    )
    assert city["attributes"]["options"] == [*intake.CITIES, intake.OTHER_CITY]


def test_answered_job_is_requeued_once_only(tmp_path):
    from jobpilot.tracker import Tracker
    from tests.test_core import job

    t = Tracker(str(tmp_path / "t.sqlite"))
    j = job()
    t.upsert(j, "needs_review", "missing_answer | needs your answer: Q")
    assert t.requeue_ids([j.id]) == 1
    t.set_status(j.id, "needs_review", "missing_answer | needs your answer: Q")
    assert t.requeue_ids([j.id]) == 0  # me/requeue.txt stays in the repo: not every run


def test_daily_email_has_an_answer_link_with_the_question_filled_in(tmp_path, monkeypatch):
    from datetime import datetime, timezone

    from jobpilot.digest import daily_markdown
    from jobpilot.tracker import Tracker
    from tests.test_core import job

    monkeypatch.setenv("GITHUB_REPOSITORY", "someone/jobpilot")
    t = Tracker(str(tmp_path / "t.sqlite"))
    j = job()
    t.upsert(
        j,
        "needs_review",
        "missing_answer | needs your answer: no rule for: What tech stack are you most familiar with?",
    )
    md, _ = daily_markdown(t, [], t.rows("needs_review"), [], [], {}, datetime.now(timezone.utc).date().isoformat())
    text = "\n".join(md)
    assert "template=2-answer.yml&question=What%20tech%20stack%20are%20you%20most%20familiar%20with%3F" in text
    assert f"&job={j.id}" in text and "let the bot submit" in text
    link = text.split("[Answer this](")[1].split(")")[0]
    assert len(link) < 8000


def _relay(monkeypatch, replies):
    from jobpilot.apply import code_relay

    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/jobpilot")
    monkeypatch.setenv("GITHUB_REPOSITORY_OWNER", "Owner")
    monkeypatch.setattr(code_relay, "_awake", lambda now=None: True)  # daytime: the request @mentions you
    posted = []

    def gh(method, path, body=None):
        if method == "POST":
            posted.append(body["body"])
            return {"id": 1}
        if method == "GET":
            return [{"id": 10 + i, "created_at": "2099-01-01T00:00:00Z", **c} for i, c in enumerate(replies)]
        return None

    got = code_relay.request_code("job9", "Acme", timeout_s=1, poll_s=0, gh=gh)
    return got, posted


def test_a_plain_email_reply_with_the_code_works_and_you_are_mentioned(monkeypatch):
    reply = {"user": {"login": "owner"}, "body": "482913\n\nOn Fri, 1 Jan 2027, jobpilot wrote:\n> WAITING job9 Acme"}
    got, posted = _relay(monkeypatch, [reply])
    assert got == "482913" and "@owner" in posted[0] and "Reply to this email with only the code" in posted[0]


def test_codes_from_anyone_but_you_are_ignored(monkeypatch):
    got, _ = _relay(monkeypatch, [{"user": {"login": "stranger"}, "body": "CODE job9 111111"}])
    assert got is None


def test_quoted_mail_is_never_read_as_the_code(monkeypatch):
    got, _ = _relay(monkeypatch, [{"user": {"login": "owner"}, "body": "> 999999\nthanks"}])
    assert got is None


def test_setup_switches_off_an_untouched_example_search(repo):
    (repo / "me" / "profiles").mkdir(parents=True)
    shutil.copy(repo / "examples/me/profiles/software-engineer.md", repo / "me/profiles/software-engineer.md")
    _save(repo, intake.handle("setup", form(**SETUP), repo))
    names = [p.name for p in load_profiles(load_config(repo), repo)]
    assert names == ["backend-engineer"]


def test_numbers_typed_the_way_people_type_them(repo):
    typed = {
        "Notice period (days)": "30 days",
        "Years of work experience": "3 years",
        "Minimum yearly pay, in your currency (optional)": "25 LPA",
    }
    _save(repo, intake.handle("setup", form(**{**SETUP, **typed}), repo))
    prof = yaml.safe_load((repo / "me/profiles/backend-engineer.md").read_text().split("---")[1])
    assert prof["home"]["min_ctc_lpa"] == 25 and load_config(repo)["identity"]["notice_period_days"] == 30


def test_a_cv_pasted_without_bullet_marks_still_works(repo):
    plain = CV.replace("• ", "").replace("- Built Java", "Built Java").replace("- Migrated", "Migrated")
    _save(repo, intake.handle("setup", form(**{**SETUP, "Your CV (paste the whole text)": plain}), repo))
    bank = load_profile(repo)
    assert sum(len(e["bullets"]) for e in bank["experience"]) >= 4
    flat = " ".join(plain.split())
    assert all(b["text"] in flat for e in bank["experience"] for b in e["bullets"])


def test_setup_twice_replaces_the_earlier_search(repo):
    _save(repo, intake.handle("setup", form(**SETUP), repo))
    out = intake.handle("setup", form(**{**SETUP, "Job titles you want": "data engineer"}), repo)
    _save(repo, out)
    assert [p.name for p in load_profiles(load_config(repo), repo)] == ["data-engineer"]
    assert "replaced your earlier setup" in " ".join(out.notes)


def test_add_a_job_i_found(repo):
    fields = {
        "Job link": "https://careers.example.com/jobs/42",
        "Job title": "Backend Engineer",
        "Company": "Example Co",
        "Location (optional)": "Bengaluru",
        "Job description (paste it, optional)": "Java and Python services.",
    }
    body = form(**fields)
    out = intake.handle("auto", body, repo)
    _save(repo, out)
    from jobpilot.sources import inbox

    jobs = inbox(str(repo / "me" / "inbox.jsonl"))
    assert [j.company for j in jobs] == ["Example Co"] and jobs[0].source == "added by you"
    assert intake.handle("add", body, repo).files == {}  # the same link twice: not added again
    with pytest.raises(intake.IntakeError):
        intake.handle("add", form(**{**fields, "Job link": "javascript:alert(1)//x.com"}), repo)


def test_tricky_cv_layouts_are_read_from_the_cv_text_only(repo):
    cv = """Sam Placeholder
sam@example.org | +1 555 000 0000
WORK EXPERIENCE
ACME CORP  Bengaluru, India
Senior Software Engineer  01/2022 – Present
➢ Designed a billing service in Go handling 2 million events a day.
➢ Added an async pytest suite with mocked HTTP dependencies
  for the whole pipeline and the batch jobs.
BETA LABS, Pune
Software Engineer | 06/2019 - 12/2021
✓ Built REST APIs in Java and Spring Boot for the payments team.
EDUCATION
Some Institute of Technology
B.E. Computer Engineering
SKILLS
Go, Java, Kubernetes
"""
    out = intake.handle("setup", form(**{**SETUP, "Your CV (paste the whole text)": cv}), repo)
    _save(repo, out)
    bank = load_profile(repo)
    e = bank["experience"]
    assert [(x["company"], x["title"], x["dates"]) for x in e] == [
        ("ACME CORP", "Senior Software Engineer", "01/2022 – Present"),
        ("BETA LABS", "Software Engineer", "06/2019 - 12/2021"),
    ]
    assert e[0]["bullets"][1]["text"].endswith("for the whole pipeline and the batch jobs.")
    assert bank["headline_by_track"]["genai"] == "Senior Software Engineer"
    assert "@" not in str(bank["summary_by_track"]) and "555" not in str(bank["summary_by_track"])
    assert "ACME CORP" in load_config(repo)["exclusions"]["companies"]  # current employer: never applied to
    assert "ACME CORP" in " ".join(out.notes)


def test_a_short_or_catch_all_question_is_refused_and_saved_answers_never_answer_legal_ones(repo):
    with pytest.raises(intake.IntakeError):
        intake.handle("answer", form(**{"Question (copy it from the email)": "you", "Your answer": "Yes"}), repo)
    _save(repo, intake.handle("setup", form(**SETUP), repo))
    _save(
        repo,
        intake.handle(
            "answer",
            form(**{"Question (copy it from the email)": "Are you okay with a fast-paced team?", "Your answer": "Yes"}),
            repo,
        ),
    )
    import re

    saved = yaml.safe_load((repo / "me/identity.yaml").read_text())["questions"][0]
    assert re.search(saved["match"], "Are you okay with a fast-paced team?", re.I)
    assert not re.search(saved["match"], "Are you okay with a fast-paced team? Do you need visa sponsorship?", re.I)
    # belt and braces: even a hand-broadened form answer is never used for a legal question
    from jobpilot.apply.questions import Question, answer
    from tests.test_schema_fill import ctx

    c = ctx(market="india")
    c.user = [{"match": ".*", "answer": "Yes", "from": "form"}]
    a = answer(
        Question(key="k", label="Will you now or in the future require visa sponsorship?", kind="text", required=True),
        c,
    )
    assert a.value != "Yes" or a.source != "your answers"


def test_pause_then_resume_restores_only_what_was_running(repo):
    _save(repo, intake.handle("setup", form(**SETUP), repo))
    (repo / "me/profiles/old.md").write_text(
        "---\nname: old\nactive: false\npack: software\ntitles_include: [x]\n---\n"
    )
    _save(repo, intake.handle("pause", form(**{"What should jobpilot do?": "Pause (no runs)"}), repo))
    _save(repo, intake.handle("pause", form(**{"What should jobpilot do?": "Resume"}), repo))
    assert [p.name for p in load_profiles(load_config(repo), repo)] == ["backend-engineer"]


def test_a_markdown_heading_inside_the_cv_stays_in_the_cv():
    body = form(
        **{**SETUP, "Your CV (paste the whole text)": "### Experience\nAcme — Engineer 2020 – 2022\n- did things"}
    )
    f = intake.parse_form(body)
    assert f["Your CV (paste the whole text)"].startswith("### Experience")


def test_other_city_with_its_own_time_zone(repo):
    out = intake.handle(
        "setup",
        form(
            **{
                **SETUP,
                "City you live in": intake.OTHER_CITY,
                "Your city, if Other": "Madrid",
                "Country, if Other": "Spain",
                "Time zone, if Other": "Europe/Madrid",
            }
        ),
        repo,
    )
    _save(repo, out)
    assert yaml.safe_load((repo / "me/identity.yaml").read_text())["timezone"] == "Europe/Madrid"
    with pytest.raises(intake.IntakeError):
        intake.handle(
            "setup",
            form(
                **{
                    **SETUP,
                    "City you live in": intake.OTHER_CITY,
                    "Your city, if Other": "Madrid",
                    "Country, if Other": "Spain",
                    "Time zone, if Other": "Madrid time",
                }
            ),
            repo,
        )


def test_a_secret_that_overrides_the_forms_is_said_out_loud(repo, monkeypatch):
    monkeypatch.setenv("HAS_LOCAL_SECRET", "true")
    out = intake.handle("setup", form(**SETUP), repo)
    assert any("JOBPILOT_LOCAL_CONFIG_B64" in n for n in out.notes)
    with pytest.raises(intake.IntakeError) as e:
        intake.handle(
            "submit",
            form(
                **{
                    "Should the bot press Submit for you?": "Yes, submit for me",
                    "Before you switch it on": "- [X] ok",
                    "Type: I understand": "I understand",
                }
            ),
            repo,
        )
    assert "secret" in str(e.value)


@pytest.mark.parametrize(
    "header, want",
    [
        ("Initech | Data Engineer | 2020 - 2023", ("Initech", "Data Engineer", "2020 - 2023")),
        ("Acme Corp — Nurse  2021 - 2024", ("Acme Corp", "Nurse", "2021 - 2024")),
        ("Software Engineer, Globex (2021 - 2024)", ("Globex", "Software Engineer", "2021 - 2024")),
    ],
)
def test_plain_year_ranges_are_dates_not_phone_numbers(header, want):
    got = intake._entry_from_header([header])
    assert (got["company"], got["title"], got["dates"]) == want


def test_a_job_whose_company_or_title_cannot_be_read_is_refused_in_plain_words(repo):
    cv = SETUP["Your CV (paste the whole text)"].replace(
        "Example Bank | Software Engineer | Jun 2023 - Jul 2025", "Jun 2023 - Jul 2025"
    )
    with pytest.raises(intake.IntakeError) as e:
        intake.handle("setup", form(**{**SETUP, "Your CV (paste the whole text)": cv}), repo)
    assert "Company name — Job title" in str(e.value)


@pytest.mark.parametrize(
    "q",
    [
        "Preferred language?",
        "What percentage of your time is coding?",
        "Do you embrace change?",
        "Message to the hiring manager",
        "Vice president experience?",
    ],
)
def test_ordinary_questions_with_tricky_words_are_not_treated_as_legal(q):
    assert not intake.is_legal_question(q)


def test_form_answers_add_to_answers_from_the_secret(repo):
    _save(repo, intake.handle("setup", form(**SETUP), repo))
    q = "What tech stack are you most familiar with?"
    _save(repo, intake.handle("answer", form(**{"Question (copy it from the email)": q, "Your answer": "Java"}), repo))
    (repo / "config.local.yaml").write_text("questions:\n  - {match: 'notice', answer: '30 days'}\n")
    cfg = load_config(repo)
    matches = [x["match"] for x in cfg["questions"]]
    assert matches[0] == "notice" and len(matches) == 2  # the secret's first, the form's kept
