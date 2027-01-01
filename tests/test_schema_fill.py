"""Schema-driven filling against fixtures built from real Greenhouse / Ashby markup."""

import datetime as dt
import json

import pytest

from jobpilot.apply.questions import Context, Question, answer
from jobpilot.apply.schema import ashby_schema, fill_all, plan
from tests.test_forms import page  # noqa: F401, F811 - shared browser fixture

BANK_TEXT = "software engineer 2 built agent pipeline spring boot microservices rest apis python java sql"
FACTS = {
    "first_name": "Sam",
    "last_name": "Lee",
    "full_name": "Sam Lee",
    "email": "sam@example.com",
    "phone": "+91 0000000000",
    "linkedin": "https://linkedin.com/in/x",
    "website": "https://github.com/x",
    "current_employer": "Example Payments",
    "current_title": "Software Engineer 2",
    "location": "Bengaluru, India",
    "country": "India",
    "notice": "30 days",
    "pitch": "The AI Engineer role at Acme is close to the work I do now.",
}


def ctx(market="united states", **kw):
    base = dict(
        facts=FACTS,
        answers={"how did you hear": "Company careers page", "willing to relocate": "Yes"},
        user=[],
        market=market,
        home="india",
        company="Acme",
        bank_text=BANK_TEXT,
        employers=["Example Payments"],
        education=[{"school": "Example University"}],
        notice_days=30,
        years="2.5",
        auto_ack=True,
        bullets=[("Example Payments", "Built an agent pipeline.")],
        today=dt.date(2027, 1, 1),
    )
    base.update(kw)
    return Context(**base)


# ---------------------------------------------------------------------------- answering rules
@pytest.mark.parametrize(
    "label,kind,choices,want",
    [
        ("Will you now or in the future require sponsorship for employment visa status?", "bool", [], "Yes"),
        ("Are you authorized to work in the country you currently reside in?", "single", ["Yes ", "No "], "Yes "),
        (
            "Do you, now or in the future, require sponorship to work in the country you currently reside in?",
            "bool",
            [],
            "No",
        ),
        ("When can you start a new role?", "date", [], "2027-01-31"),
        ("How did you hear about Twilio?", "multi", ["Careers Website", "LinkedIn", "Other"], ["Careers Website"]),
        (
            "How many years of professional backend software engineering experience do you have?",
            "single",
            ["Intern / Fresher", "Less than 5 Years", "5-8 Years", "Above 8+ Years"],
            "Less than 5 Years",
        ),
        (
            "How many years of professional, production experience do you have writing Go (Golang) or Ruby?",
            "single",
            ["None", "Less than 1 year", "1-3 Years"],
            "None",
        ),
        ("Are you currently located in Poland?", "bool", [], "No"),
        ("Have you previously worked at or consulted for Acme?", "single", ["Yes", "No"], "No"),
        (
            "Applicant Arbitration Agreement Acknowledgement",
            "multi",
            ["I acknowledge that I have read it."],
            ["I acknowledge that I have read it."],
        ),
    ],
)
def test_rules(label, kind, choices, want):
    a = answer(Question("k", label, kind, True, choices), ctx())
    assert a.value == want, (a.value, a.reason)


def test_skill_question_without_cv_evidence_is_not_a_fit():
    a = answer(Question("k", "Do you have experience with Kubernetes at scale?", "longtext", True), ctx())
    assert a.not_a_fit and not a.ok


@pytest.mark.parametrize(
    "label",
    [
        "What is your expected yearly salary?",
        "Are you able to work from our US office three days per week?",
        "What percentage of time do you generally enjoy spending coding?",
        "Please indicate whether you are either a citizen or resident of any of the following countries",
        "Are you subject to any employment agreements and/or post-employment restrictions?",
        "Have you ever interviewed at Acme before?",
    ],
)
def test_only_you_can_answer(label):
    a = answer(Question("k", label, "text", True), ctx())
    assert not a.ok and not a.not_a_fit


def test_your_saved_answer_wins():
    c = ctx(user=[{"match": "percentage of time .*coding", "answer": "70%"}])
    assert (
        answer(Question("k", "What percentage of time do you enjoy spending coding?", "text", True), c).value == "70%"
    )


def test_multi_option_work_auth_status_is_never_guessed():
    q = Question(
        "k",
        "What is your current work authorization status for the Netherlands?",
        "single",
        True,
        ["I am an EU/EEA/Swiss citizen", "I have a valid Dutch work permit", "I need sponsorship"],
    )
    assert not answer(q, ctx("netherlands")).ok


def test_acknowledgement_needs_opt_in():
    q = Question("k", "Applicant Arbitration Agreement Acknowledgement", "multi", True, ["I acknowledge it."])
    assert not answer(q, ctx(auto_ack=False)).ok


def test_ashby_schema_parse():
    body = {
        "data": {
            "jobPosting": {
                "applicationForm": {
                    "sections": [
                        {
                            "fieldEntries": [
                                {
                                    "isRequired": True,
                                    "field": {"path": "p1", "title": "When can you start a new role?", "type": "Date"},
                                },
                                {
                                    "isRequired": False,
                                    "field": {
                                        "path": "p2",
                                        "title": "Pick",
                                        "type": "ValueSelect",
                                        "selectableValues": [{"label": "A"}, {"label": "B"}],
                                    },
                                },
                            ]
                        }
                    ]
                }
            }
        }
    }
    qs = ashby_schema([{"data": {}}, body])
    assert [(q.key, q.kind, q.required, q.choices) for q in qs] == [
        ("p1", "date", True, []),
        ("p2", "single", False, ["A", "B"]),
    ]


# ---------------------------------------------------------------------------- filling real-shaped markup
ASHBY = """<form>
<div class="ashby-application-form-field-entry" data-field-path="_systemfield_name">
  <label for="_systemfield_name">Legal Name</label><input id="_systemfield_name" name="_systemfield_name" required></div>
<div class="ashby-application-form-field-entry" data-field-path="d1">
  <label>When can you start a new role?</label><div><input placeholder="Pick date..." required></div></div>
<div class="ashby-application-form-field-entry" data-field-path="b1">
  <label>Will you now or in the future require sponsorship?</label>
  <div><button type="button" onclick="this.dataset.on=1">Yes</button><button type="button" onclick="this.dataset.on=1">No</button></div></div>
<fieldset class="ashby-application-form-input-radio-group"><label for="r1">What technical domain do you prefer?</label>
  <div><input type="radio" id="r1-0" name="r1"><label for="r1-0">Front End</label></div>
  <div><input type="radio" id="r1-1" name="r1"><label for="r1-1">Back End</label></div></fieldset>
<fieldset class="ashby-application-form-input-checkbox-group"><label for="c1">Applicant Arbitration Agreement Acknowledgement</label>
  <div><input type="checkbox" id="c1-0"><label for="c1-0">I acknowledge that I have read it.</label></div></fieldset>
<div class="ashby-application-form-field-entry" data-field-path="_systemfield_location">
  <label for="_systemfield_location">Where are you currently located?</label>
  <div><input role="combobox" id="loc" required><div id="opts"></div></div></div>
</form>
<script>
 const loc = document.getElementById('loc'), opts = document.getElementById('opts');
 loc.addEventListener('input', () => { opts.innerHTML = '';
   ['Bengaluru, Karnataka, India', 'Bengkulu, Indonesia'].filter(o => o.toLowerCase().startsWith(loc.value.toLowerCase()))
   .forEach(o => { const d = document.createElement('div'); d.setAttribute('role','option'); d.innerText = o;
     d.onclick = () => { loc.value = o; opts.innerHTML = ''; }; opts.appendChild(d); }); });
</script>"""

ASHBY_QS = [
    Question("_systemfield_name", "Legal Name", "text", True),
    Question("d1", "When can you start a new role?", "date", True),
    Question("b1", "Will you now or in the future require sponsorship?", "bool", True),
    Question(
        "r1",
        "What technical domain do you prefer to work in and have most expertise with?",
        "single",
        True,
        ["Front End", "Back End"],
    ),
    Question(
        "c1", "Applicant Arbitration Agreement Acknowledgement", "multi", True, ["I acknowledge that I have read it."]
    ),
    Question("_systemfield_location", "Where are you currently located?", "location", True),
]


def test_ashby_form_filled_by_schema(page, tmp_path):  # noqa: F811
    page.set_content(ASHBY)
    fills, need, nofit = plan(ASHBY_QS, ctx(bank_text=BANK_TEXT))
    assert need == [] and nofit == []
    failed = fill_all(page, "ashby", fills, str(tmp_path / "cv.pdf"))
    assert failed == []
    assert page.input_value("#_systemfield_name") == "Sam Lee"
    assert "2027" in page.input_value("[placeholder='Pick date...']")
    assert page.eval_on_selector("[data-field-path=b1] button:nth-child(1)", "b => b.dataset.on") == "1"  # Yes
    assert page.is_checked("#r1-1") and not page.is_checked("#r1-0")
    assert page.is_checked("#c1-0")
    assert page.input_value("#loc").startswith("Bengaluru, Karnataka")


GH = """<form>
<label for="first_name">First Name*</label><input id="first_name" required>
<label id="question_1-label" for="question_1">How did you hear about Twilio?*</label>
<div class="select-shell"><div class="select__control"><div class="select__value-container">
  <div class="select__single-value"></div><div class="select__input-container">
  <input id="question_1" role="combobox" aria-required="true" aria-activedescendant=""></div></div></div></div>
<label id="question_2-label" for="question_2">Will you now or in the future require sponsorship?*</label>
<div class="select-shell"><div class="select__control"><div class="select__value-container">
  <div class="select__single-value"></div><div class="select__input-container">
  <input id="question_2" role="combobox" aria-required="true" aria-activedescendant=""></div></div></div></div>
<div id="menus"></div></form>
<script>
 // behaves like react-select: typing filters, first match highlighted, ArrowDown moves, Tab chooses
 const OPTS = {question_1: ['Careers Website', 'LinkedIn', 'Other'], question_2: ['Yes', 'No']};
 for (const id of Object.keys(OPTS)) {
   const inp = document.getElementById(id); let shown = [], k = 0;
   const render = () => { const m = document.getElementById('menus'); m.innerHTML = '';
     shown = OPTS[id].filter(o => o.toLowerCase().includes(inp.value.toLowerCase()));
     shown.forEach((o, i) => { const d = document.createElement('div'); d.id = `react-select-${id}-option-${i}`;
       d.innerText = o; m.appendChild(d); });
     k = 0; inp.setAttribute('aria-activedescendant', shown.length ? `react-select-${id}-option-0` : ''); };
   inp.addEventListener('input', render);
   inp.addEventListener('keydown', (e) => {
     if (e.key === 'ArrowDown' && shown.length) { k = (k + 1) % shown.length;
       inp.setAttribute('aria-activedescendant', `react-select-${id}-option-${k}`); e.preventDefault(); }
     if (e.key === 'Tab' && shown.length) {
       inp.closest('.select__value-container').querySelector('.select__single-value').innerText = shown[k];
       inp.value = ''; document.getElementById('menus').innerHTML = ''; shown = []; }
   });
 }
</script>"""


def test_greenhouse_react_selects_filled_by_id(page, tmp_path):  # noqa: F811
    page.set_content(GH)
    qs = [
        Question("first_name", "First Name", "text", True),
        Question(
            "question_1", "How did you hear about Twilio?", "multi", True, ["Careers Website", "LinkedIn", "Other"]
        ),
        Question("question_2", "Will you now or in the future require sponsorship?", "single", True, ["Yes", "No"]),
    ]
    fills, need, nofit = plan(qs, ctx())
    assert need == [] and fill_all(page, "greenhouse", fills, "cv.pdf") == []
    assert page.input_value("#first_name") == "Sam"
    vals = page.eval_on_selector_all(".select__single-value", "vs => vs.map(v => v.innerText)")
    assert vals == ["Careers Website", "Yes"]


def test_react_select_moves_highlight_to_the_exact_option(page):  # noqa: F811
    from jobpilot.apply.schema import _react_select

    page.set_content(GH)
    assert _react_select(page, "question_2", "No")
    assert page.inner_text("#question_2 >> xpath=ancestor::div[2]//div[contains(@class,'single-value')]") == "No"
    assert not _react_select(page, "question_1", "Referral")  # not an option: nothing chosen


def test_answers_saved_without_contact_details(tmp_path):
    from jobpilot.apply.schema import save_answers

    fills, _, _ = plan(
        [
            Question("first_name", "First Name", "text", True),
            Question("d1", "When can you start a new role?", "date", True),
        ],
        ctx(),
    )
    save_answers(tmp_path, "job1", fills)
    saved = json.loads((tmp_path / "job1.answers.json").read_text())
    assert saved == [{"q": "When can you start a new role?", "a": "2027-01-31", "source": "notice period (30 days)"}]


# ---------------------------------------------------------------------------- fresh-review regressions
GH_CHECKBOXES = """<form><label for="first_name">First Name*</label><input id="first_name" required>
<fieldset><legend>How did you hear about Twilio?*</legend>
 <input type="checkbox" id="question_9[]_740433" name="question_9[]"><label for="question_9[]_740433">LinkedIn</label>
 <input type="checkbox" id="question_9[]_740434" name="question_9[]"><label for="question_9[]_740434">Careers Website</label>
</fieldset>
<input type="checkbox" id="gdpr_demographic_data_consent_given" required><label>I consent</label>
</form>"""


def test_greenhouse_checkbox_question_uses_option_value_ids(page):  # noqa: F811
    page.set_content(GH_CHECKBOXES)
    q = Question(
        "question_9",
        "How did you hear about Twilio?",
        "multi",
        True,
        ["LinkedIn", "Careers Website"],
        ["740433", "740434"],
    )
    fills, need, _ = plan([q], ctx())
    assert need == [] and fill_all(page, "greenhouse", fills, "cv.pdf") == []
    assert page.is_checked('[id="question_9[]_740434"]') and not page.is_checked('[id="question_9[]_740433"]')


def test_schema_error_never_falls_back_to_a_second_submit(monkeypatch):
    import jobpilot.apply.schema as schema
    from jobpilot.apply import apply_job
    from jobpilot.models import Job

    def boom(*a, **k):
        raise RuntimeError("Execution context was destroyed")

    monkeypatch.setattr(schema, "apply_with_schema", boom)

    class NoBrowser:
        def new_page(self):
            raise AssertionError("old filler must not open a page (would submit again)")

    job = Job(company="Acme", title="T", url="https://job-boards.greenhouse.io/acme/jobs/1", ats="greenhouse")
    cfg = {
        "identity": {},
        "answers": {},
        "apply": {"screenshot_dir": "/tmp", "auto_submit": True, "stop_on_captcha": True},
        "_ctx": ctx(),
    }
    res = apply_job(job, "cv.pdf", cfg, NoBrowser())
    assert res.status == "needs_review" and "before submit" in res.note


def test_requeue_matches_prefixed_notes_and_skips_possible_submits(tmp_path):
    from jobpilot.tracker import Tracker

    db = tmp_path / "t.db"
    t = Tracker(str(db))
    t.db.execute("DELETE FROM meta WHERE key='filler_version'")
    t.db.execute(
        "INSERT INTO jobs (id, company, title, url, status, note) VALUES "
        "('a','C','T1','u1','needs_review','missing_answer | unanswered required: unlabelled field'),"
        "('b','C','T2','u2','needs_review','untrusted_host | not an automated form host'),"
        "('c','C','T3','u3','needs_review','unconfirmed_submit | clicked submit, no confirmation'),"
        "('d','C','T4','u4','needs_review','captcha challenge shown')"
    )
    t.db.commit()
    t.db.close()
    st = dict(Tracker(str(db)).db.execute("SELECT id, status FROM jobs").fetchall())
    assert st == {"a": "new", "b": "new", "c": "needs_review", "d": "needs_review"}


@pytest.mark.parametrize(
    "label,kind,choices,want",
    [
        (
            "Which best describes your experience building reusable integrations such as connectors, nodes, plugins?",
            "single",
            ["I've built several", "I haven't built these"],
            None,
        ),  # vague: ask, never guess "no"
        ("Tell us about a release, deployment or CI/CD tool you built yourself, in Go or Ruby.", "longtext", [], None),
        ("Do you speak German (C2/native level)?", "single", ["Yes", "No"], None),  # languages: yours to say
    ],
)
def test_skill_answers_only_from_concrete_tools(label, kind, choices, want):
    a = answer(Question("k", label, kind, True, choices), ctx())
    assert a.value == want and (want is not None or not a.ok)


def test_relocation_never_fills_free_text():
    q = Question(
        "k",
        "What is the address from which you plan on working? If you would need to relocate, please type 'relocating'",
        "text",
        False,
    )
    assert not answer(q, ctx()).ok


def test_date_check_requires_the_picker_to_keep_the_date():
    from jobpilot.apply.schema import _same_date

    d = dt.date(2027, 1, 31)
    assert _same_date("01/31/2027", d) and _same_date("Jan 31, 2027", d)
    assert not _same_date("", d) and not _same_date("2027", d)


def test_save_answers_creates_its_folder(tmp_path):
    from jobpilot.apply.schema import save_answers

    save_answers(tmp_path / "out" / "answers", "j", [])
    assert (tmp_path / "out" / "answers" / "j.answers.json").exists()


def test_unlisted_eeo_dropdown_gets_decline_option(page):  # noqa: F811
    from jobpilot.apply.schema import fill_leftover_selects

    page.set_content(
        GH.replace("How did you hear about Twilio?*", "Gender*")
        .replace("['Careers Website', 'LinkedIn', 'Other']", "['Male', 'Female', 'Decline To Self Identify']")
        .replace(
            '<input id="question_1" role="combobox"',
            '<input id="question_1" aria-labelledby="question_1-label" role="combobox"',
        )
    )
    page.evaluate(
        "document.getElementById('question_1').addEventListener('click', e => e.target.dispatchEvent(new Event('input')))"
    )
    out = fill_leftover_selects(page, ctx(), set())
    assert out and "Decline To Self Identify" in out[0]


def test_submit_attempts_count_toward_company_limits(tmp_path):
    from jobpilot.tracker import Tracker

    t = Tracker(str(tmp_path / "t.db"))
    now = "2099-01-01T00:00:00+00:00"
    t.db.execute(
        "INSERT INTO jobs (id, company, title, url, status, note, updated) VALUES "
        "('a','OpenAI','T1','u1','needs_review','unconfirmed_submit | submitted? captcha challenge shown',?),"
        "('b','OpenAI','T2','u2','needs_review','missing_answer | needs your answer: x',?)",
        (now, now),
    )
    t.db.commit()
    assert t.company_applied_since("OpenAI", 30) == 1
    assert t.challenged_since("OpenAI", 14)


def test_code_relay_round_trip(monkeypatch):
    from jobpilot.apply import code_relay

    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setenv("GITHUB_REPOSITORY_OWNER", "o")  # GitHub Actions sets this to the real owner
    monkeypatch.delenv("JOBPILOT_CODE_FROM", raising=False)
    calls, comments = [], []

    def gh(method, path, body=None):
        calls.append((method, path))
        if method == "POST":
            me = {"login": "o"}
            comments.append({"id": 3, "body": "CODE job9 99999999", "created_at": "2020-01-01T00:00:00Z", "user": me})
            comments.append({"id": 1, "body": body["body"], "user": {"login": "github-actions[bot]"}})
            comments.append(
                {
                    "id": 2,
                    "body": "CODE job9 12345678\n\n---\n_Generated by Claude_",
                    "created_at": "2099-01-01T00:00:00Z",
                    "user": me,
                }
            )  # fresh reply, with a footer
            return {"id": 1}
        if method == "GET":
            return comments
        return None

    assert code_relay.request_code("job9", "Celonis", timeout_s=5, poll_s=0, gh=gh) == "12345678"
    assert ("DELETE", "/repos/o/r/issues/comments/2") in calls and ("DELETE", "/repos/o/r/issues/comments/1") in calls


def test_code_entered_in_per_digit_boxes(page):  # noqa: F811
    from jobpilot.apply import code_relay

    page.set_content(
        "<p>Enter the security code</p>"
        + "".join(f'<input id="security-input-{i}" aria-label="security code digit {i}">' for i in range(8))
    )
    assert code_relay.code_requested(page)
    assert code_relay.enter_code(page, "12345678")
    assert page.input_value("#security-input-7") == "8"


def test_daily_email_lists_actions_with_cv_links():
    from jobpilot.digest import action_for, daily_markdown

    class Row(dict):
        def keys(self):
            return super().keys()

    applied = [Row(id="a1", company="Celonis", title="SE", url="https://x/a", cv_html="h", cv_url="")]
    review = [
        Row(
            id="r1",
            company="Twilio",
            title="SE2",
            url="https://x/r",
            cv_html="h",
            cv_url="",
            updated="2027-01-02T03:00:00",
            note="missing_answer | needs your answer: only you can answer: What is the source of your right to work?",
        )
    ]
    md, subject = daily_markdown(
        None, applied, review, [], [], {"a1": "https://cv/a.pdf", "r1": "https://cv/r.pdf"}, "2027-01-02"
    )
    text = "\n".join(md)
    assert subject == "jobpilot 2027-01-02: 1 applied, 1 new need you"
    assert "[CV (PDF)](https://cv/a.pdf)" in text and "[CV (PDF)](https://cv/r.pdf)" in text
    assert "Answer: What is the source of your right to work?" in text
    assert action_for("captcha | submitted? captcha challenge shown after submit").startswith("The site's anti-bot")


def test_cv_publish_uploads_once_and_reuses(monkeypatch):
    from jobpilot import cvlinks

    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setenv("GITHUB_TOKEN", "t")  # pragma: allowlist secret
    posted = []

    class Resp:
        def __init__(self, code, data):
            self.status_code, self._d = code, data

        def json(self):
            return self._d

        def raise_for_status(self):
            pass

    class Http:
        def get(self, url, **k):
            name = cvlinks.asset_name("Acme", "Old Role", "old12345xx")
            return Resp(200, {"id": 7, "assets": [{"name": name, "browser_download_url": "https://dl/old"}]})

        def post(self, url, **k):
            posted.append(k.get("params", {}).get("name"))
            return Resp(201, {"browser_download_url": "https://dl/" + k["params"]["name"]})

    rows = [
        {"id": "old12345xx", "company": "Acme", "title": "Old Role", "cv_html": "h"},
        {"id": "new12345xx", "company": "Acme", "title": "New Role", "cv_html": "h"},
    ]
    out = cvlinks.publish(rows, lambda h: b"%PDF", http=Http())
    assert out["old12345xx"] == "https://dl/old" and posted == [cvlinks.asset_name("Acme", "New Role", "new12345xx")]


def test_watchdog_after_midnight_checks_yesterdays_slot():
    from datetime import datetime, timezone

    from jobpilot.updates import status_update

    class T:
        def runs_on(self, day):
            run = {"mode": "run", "started": "2027-01-01T14:30:00+00:00", "stages": []}
            return [run] if day == "2027-01-01" else []

        def applied_today(self):
            return 0

        def rows(self, *a):
            return []

    now = datetime(2027, 1, 1, 21, 30, tzinfo=timezone.utc)  # 03:00 IST on 2 Jan
    _, _, alert = status_update(T(), "evening", {"daily_application_cap": 25}, now=now)
    assert alert is False
