"""Fixes from the 1 Jan audit: Lever question cards, closed postings, hidden submit buttons, retry rules."""

from datetime import datetime, timedelta, timezone

from jobpilot import rca, updates
from jobpilot.apply import find_submit
from jobpilot.apply.questions import Answer, Question
from jobpilot.apply.schema import LEVER_NO_FORM, _lever_fill, lever_schema
from jobpilot.digest import daily_markdown
from jobpilot.report import RunReport
from jobpilot.tracker import Tracker
from tests.test_core import job as _job
from tests.test_forms import page  # noqa: F401 - shared browser fixture
from tests.test_updates import CFG

# Cut down from the real Lever pages the inspect run read (Palantir, SAFE Security, Onehouse)
LEVER_FORM = """
<form>
 <input name="name"><input name="email"><input type="file" name="resume">
 <button type="submit">deny</button><button type="submit">accept</button>
 <ul>
  <li class="application-question custom-question"><div>
   <div class="application-label full-width multiple-select"><div class="text">Language Skill(s) (Check all that apply)<span class="required">&#10033;</span></div></div>
   <div class="application-field full-width required-field"><ul data-qa="checkboxes">
    <li><label><input type="checkbox" name="cards[a69a][field0]" value="English (ENG)" required=""><span>English (ENG)</span></label></li>
    <li><label><input type="checkbox" name="cards[a69a][field0]" value="Spanish (SPA)"><span>Spanish (SPA)</span></label></li>
   </ul></div></div></li>
  <li class="application-question custom-question"><div>
   <div class="application-label full-width text"><div class="text">Preferred Name | What would you like us to call you?</div></div>
   <div class="application-field full-width"><input class="card-field-input" type="text" name="cards[a69a][field1]"></div></div></li>
  <li class="application-question custom-question"><div>
   <div class="application-label full-width multiple-choice"><div class="text">Are you legally authorized to work in the country for which you are applying?<span class="required">&#10033;</span></div></div>
   <div class="application-field full-width required-field"><ul data-qa="multiple-choice">
    <li><label><input type="radio" name="cards[1c71][field0]" value="Yes" required="required"><span>Yes</span></label></li>
    <li><label><input type="radio" name="cards[1c71][field0]" value="No"><span>No</span></label></li>
   </ul></div></div></li>
  <li class="application-question custom-question"><div>
   <div class="application-label full-width textarea"><div class="text">What tech stack are you most familiar with?<span class="required">&#10033;</span></div></div>
   <div class="application-field full-width required-field"><textarea class="card-field-input" name="cards[115d][field2]" required="required"></textarea></div></div></li>
 </ul>
 <input type="hidden" name="cards[a69a][baseTemplate]" value="{}">
 <button id="hcaptchaSubmitBtn" type="submit" style="display:none"></button>
 <button id="btn-submit" type="button">SUBMIT APPLICATION</button>
</form>
"""


def test_lever_cards_are_read_with_their_real_question_text(page):  # noqa: F811
    page.set_content(LEVER_FORM)
    qs = {q.label: q for q in lever_schema(page)}
    lang = qs["Language Skill(s) (Check all that apply)"]
    assert lang.kind == "multi" and lang.required and lang.choices == ["English (ENG)", "Spanish (SPA)"]
    assert qs["Preferred Name | What would you like us to call you?"].required is False
    auth = qs["Are you legally authorized to work in the country for which you are applying?"]
    assert auth.kind == "single" and auth.required and auth.choices == ["Yes", "No"]
    assert qs["What tech stack are you most familiar with?"].kind == "longtext"
    assert not any("baseTemplate" in q.key for q in qs.values())


def test_lever_cards_are_filled(page):  # noqa: F811
    page.set_content(LEVER_FORM)
    qs = {q.kind: q for q in lever_schema(page)}
    assert _lever_fill(page, qs["multi"], Answer(["English (ENG)"]), "")
    assert _lever_fill(page, qs["single"], Answer("Yes"), "")
    assert _lever_fill(page, qs["longtext"], Answer("Java, Spring Boot, Python"), "")
    assert page.is_checked('input[value="English (ENG)"]') and not page.is_checked('input[value="Spanish (SPA)"]')
    assert page.is_checked('input[name="cards[1c71][field0]"][value="Yes"]')
    assert page.input_value('textarea[name="cards[115d][field2]"]') == "Java, Spring Boot, Python"


def test_submit_is_the_forms_own_visible_button_not_cookie_or_hidden_captcha(page):  # noqa: F811
    page.set_content(LEVER_FORM)
    btn = find_submit(page, "lever")
    assert btn is not None and btn.get_attribute("id") == "btn-submit"


def test_no_visible_submit_button_means_none(page):  # noqa: F811
    page.set_content('<button id="btn-submit" style="display:none">Submit</button>')
    assert find_submit(page, "lever") is None


def test_closed_lever_posting_is_recognised():
    text = "Not found - 404 error Sorry, we couldn't find anything here The job posting you're looking for might have closed"
    assert LEVER_NO_FORM.search(text)


def test_question_model_is_unchanged_for_other_forms():
    assert Question(key="k", label="l", kind="text").choices == []


# ---------------------------------------------------------------- retry rules: don't burn the second try
def test_stops_that_a_retry_cannot_fix_are_not_retried():
    cases = {
        "needs your answer: only you can answer: Do you have experience in developing the tools?": "missing_answer",
        "form fill incomplete: Degree* | Discipline*": "form_gap",
        "security code emailed; not received in time": "security_code",
        "no application form on the page (posting closed)": "posting_gone",
        "submit button not clickable (hidden or covered): TimeoutError": "form_layout",
    }
    for note, cat in cases.items():
        r = rca.classify(note)
        assert (r.category, r.retry) == (cat, False), note


def test_a_slow_page_is_still_retried():
    assert rca.classify("TimeoutError: Page.goto: Timeout 45000ms exceeded").retry


# ---------------------------------------------------------------- tracker
IDS: dict = {}


def job(id, **kw):  # noqa: A002 - test jobs named by a short key; the real id comes from the URL
    j = _job(url=f"https://boards.greenhouse.io/x/jobs/{id}", **kw)
    IDS[id] = j.id
    return j


def _held(t, note, jid, company="Acme", attempts=1, ats="greenhouse"):
    j = job(id=jid, company=company, ats=ats)
    t.upsert(j, "needs_review", note)
    t.db.execute("UPDATE jobs SET attempts=? WHERE id=?", (attempts, IDS[jid]))
    t.db.commit()


def test_changed_answers_give_held_jobs_one_more_try(tmp_path):
    t = Tracker(str(tmp_path / "t.sqlite"))
    _held(t, "missing_answer | needs your answer: AI Policy", "a")
    _held(t, "missing_answer | needs your answer: AI Policy", "b", attempts=2)
    _held(t, "captcha | captcha challenge shown", "c")
    assert t.requeue_on_answers_change("h1") == 0  # first sight only remembers
    assert t.requeue_on_answers_change("h1") == 0  # unchanged
    assert t.requeue_on_answers_change("h2") == 2  # both were stopped before Submit; the captcha one stays
    status = {r["id"]: (r["status"], r["attempts"]) for r in t.db.execute("SELECT id, status, attempts FROM jobs")}
    assert status == {IDS["a"]: ("new", 1), IDS["b"]: ("new", 1), IDS["c"]: ("needs_review", 1)}


def test_a_company_whose_forms_keep_failing_is_paused(tmp_path):
    t = Tracker(str(tmp_path / "t.sqlite"))
    _held(t, "form_layout | submit button not found", "a", company="Level AI")
    assert not t.form_broken_since("Level AI", 14)
    _held(t, "posting_gone | no application form on the page (posting closed)", "b", company="Level AI")
    assert not t.form_broken_since("Level AI", 14)  # a closed posting is not the form's fault
    _held(t, "form_missing | no application form on the page (hosted elsewhere or not loaded)", "c", company="Level AI")
    assert t.form_broken_since("Level AI", 14) and not t.form_broken_since("Acme", 14)


def test_jobs_lost_to_the_hidden_button_get_one_rescue(tmp_path):
    path = str(tmp_path / "t.sqlite")
    t = Tracker(path)
    hidden = "gave up after 2 attempts (timeout): TimeoutError: ElementHandle.click: Timeout 30000ms exceeded. Call log: - attempting click action - 2 × waiting for element to be v"
    _held(t, hidden, "a", attempts=2, ats="lever")
    _held(t, "gave up after 2 attempts (timeout): Page.goto timeout", "b", attempts=2, ats="lever")
    _held(t, hidden, "g", attempts=2, ats="greenhouse")  # not the Lever hidden-button case
    t.db.execute("DELETE FROM meta WHERE key='rescue_v1'")
    t.db.commit()
    assert t._rescue_v1() == 1 and t._rescue_v1() == 0
    row = t.db.execute("SELECT status, attempts FROM jobs WHERE id=?", (IDS["a"],)).fetchone()
    assert (row["status"], row["attempts"]) == ("new", 1)


def test_applied_today_is_your_local_day(tmp_path, monkeypatch):
    monkeypatch.setenv("JOBPILOT_TZ", "Asia/Kolkata")
    t = Tracker(str(tmp_path / "t.sqlite"))
    t.upsert(job(id="x"), "applied", "ok")
    # 20 minutes after local midnight, in UTC that's still yesterday: it must count for today
    since = datetime.now(timezone.utc) - timedelta(minutes=1)
    t.db.execute("UPDATE jobs SET applied_at=? WHERE id=?", (since.isoformat(timespec="seconds"), IDS["x"]))
    t.db.commit()
    assert t.applied_today() == 1


# ---------------------------------------------------------------- reports
def test_evening_run_started_early_by_the_scheduler_counts_as_ran(tmp_path):
    t = Tracker(str(tmp_path / "t.sqlite"))
    r = RunReport("run")
    r.started = datetime(2026, 12, 31, 13, 53, tzinfo=timezone.utc).isoformat(timespec="seconds")  # 19:23 IST
    t.add_run(r)
    now = datetime(2026, 12, 31, 14, 37, tzinfo=timezone.utc)  # 20:07 IST check-in
    title, _, alert = updates.status_update(t, "evening", CFG, now=now)
    assert not alert and "evening run ran" in title


def test_digest_lists_every_job_that_needs_you_and_hides_closed_postings(tmp_path):
    t = Tracker(str(tmp_path / "t.sqlite"))
    for i in range(20):
        t.upsert(job(id=f"j{i}", company=f"Co{i}"), "needs_review", "missing_answer | needs your answer: Q")
    t.upsert(job(id="gone", company="Level AI"), "needs_review", "posting_gone | no application form (posting closed)")
    review = t.rows("needs_review")
    md, subject = daily_markdown(t, [], review, [], [], {}, datetime.now(timezone.utc).date().isoformat())
    text = "\n".join(md)
    assert "20 new need you" in subject and "5 more new" in text
    assert all(f"Co{i}" in text for i in range(20)) and "Level AI" not in text


def test_lever_page_without_a_form_is_reported_closed(tmp_path, page):  # noqa: F811
    from jobpilot.apply.schema import apply_with_schema

    class OnePage:
        def new_page(self):
            page.set_content("<title>Not found - 404 error</title><p>Sorry, we couldn't find anything here</p>")
            page.goto = lambda *a, **k: None  # the job page is already "loaded"
            return page

    j = _job(url="https://jobs.lever.co/acme/123", ats="lever")
    cfg = {"identity": {}, "apply": {"auto_submit": True, "stop_on_captcha": True, "screenshot_dir": str(tmp_path)}}
    res = apply_with_schema(j, "", cfg, OnePage(), None, str(tmp_path / "s.png"))
    assert res.status == "needs_review" and "posting closed" in res.note
    assert rca.classify(res.note).category == "posting_gone"


# ---------------------------------------------------------------- questions seen on real Lever forms
def _ans(label, kind="longtext", choices=None):
    from jobpilot.apply.questions import answer
    from tests.test_schema_fill import ctx

    return answer(Question(key="k", label=label, kind=kind, required=True, choices=choices or []), ctx(market="india"))


def test_spoken_language_checklist_is_not_a_skills_test():
    a = _ans("Language Skill(s) (Check all that apply)", "multi", ["English (ENG)", "Spanish (SPA)"])
    assert a.value == ["English (ENG)"] and not a.not_a_fit


def test_city_questions_are_answered_only_for_the_city_you_live_in():
    assert _ans("Are you based out of Bangalore ?").value == "Yes, I'm based in Bengaluru."
    assert _ans("This role requires you to be in Bengaluru. Are you okay with that?").ok
    assert _ans("Job location, Bangalore (Onsite). Kindly apply if that works?").ok
    assert not _ans("This role requires you to be in Delhi. Are you okay with that?").ok
    assert not _ans("This is a 5 day work from office from HSR Layout, BLR. Would that be comfortable for you?").ok


def test_notice_period_wordings_and_salary_stays_yours():
    assert _ans("How quickly can you join us if shortlisted?").value == "30 days"
    assert _ans("Notice Period (In days)", "text").value == "30"
    assert not _ans("Current Compensation (Yearly)", "text").ok
    assert _ans("Privacy notice acknowledgement", "bool").value == "Yes"


def test_build_story_quotes_only_cv_bullets():
    a = _ans("Tell us about something you've built on LLMs, RAG pipelines, or AI agents")
    assert a.value and "agent pipeline" in a.value and a.source == "your CV bullets"


# ---------------------------------------------------------------- review fixes: never submit twice
def test_a_clicked_job_is_never_put_back_in_the_queue(tmp_path):
    t = Tracker(str(tmp_path / "t.sqlite"))
    for i, note in enumerate(
        ["submitted, confirmation unreadable (TimeoutError)", "TimeoutError: Page.evaluate", "weird error"]
    ):
        t.upsert(job(id=f"c{i}"), "queued")
        t.record_outcome(IDS[f"c{i}"], "needs_review", note, clicked=True)
        row = t.db.execute("SELECT status, note FROM jobs WHERE id=?", (IDS[f"c{i}"],)).fetchone()
        assert row["status"] == "needs_review" and "submitted" in row["note"], note
    assert t.rows("backlog") == []


def test_unconfirmed_submits_are_not_retried_even_without_the_flag():
    for note in ("submitted, confirmation unreadable (TimeoutError)", "submitted? the click raised Error"):
        assert rca.classify(note).retry is False


def test_a_slow_submit_counts_as_clicked_not_as_never_sent(page):  # noqa: F811
    from jobpilot.apply import click_submit

    page.set_content('<form action="https://example.test/post" method="post"><button id="b">Submit</button></form>')
    page.route("https://example.test/post", lambda route: (page.wait_for_timeout(12000), route.abort()))
    clicked, problem = click_submit(page.query_selector("#b"))
    assert clicked is True  # pressed; whatever happens next it must never be reported as "nothing was sent"
    assert "not clickable" not in problem


def test_a_covered_button_is_reported_without_pressing_it(page):  # noqa: F811
    from jobpilot.apply import click_submit

    page.set_content(
        '<button id="b" onclick="window.hit=1">Submit</button>'
        '<div style="position:fixed;inset:0;background:#fff;z-index:9">cookie banner</div>'
    )
    clicked, problem = click_submit(page.query_selector("#b"))
    assert clicked is False and "not clickable" in problem and not page.evaluate("window.hit")


def test_cookie_banner_is_declined_not_accepted(page):  # noqa: F811
    from jobpilot.apply.schema import dismiss_cookies

    page.set_content(
        "<div><button onclick=\"window.c='deny'\">deny</button><button onclick=\"window.c='ok'\">accept</button></div>"
    )
    assert dismiss_cookies(page) == "deny" and page.evaluate("window.c") == "deny"


# ---------------------------------------------------------------- review fixes: truth
def test_a_confirm_box_that_states_a_fact_is_not_ticked_as_a_formality():
    from jobpilot.apply.questions import answer
    from tests.test_schema_fill import ctx

    c = ctx(market="india", auto_ack=True, answers={})
    kube = answer(
        Question(
            key="k", label="I confirm that I have 5+ years of experience with Kubernetes", kind="bool", required=True
        ),
        c,
    )
    reloc = answer(Question(key="k", label="I confirm I am willing to relocate to Pune", kind="bool", required=True), c)
    privacy = answer(Question(key="k", label="I acknowledge the privacy policy", kind="bool", required=True), c)
    assert not kube.ok and not reloc.ok and privacy.value == "Yes"


def test_another_city_with_yes_no_options_stays_your_decision():
    assert not _ans("This role requires you to be in Delhi. Are you okay with that?", "single", ["Yes", "No"]).ok


def test_a_topic_story_without_a_matching_bullet_is_held():
    assert not _ans("Tell us about something you've built with NLP models").ok


# ---------------------------------------------------------------- review fixes: Lever order and reports
def test_lever_sends_no_contact_details_or_cv_when_it_will_not_apply(tmp_path, page):  # noqa: F811
    from jobpilot.apply.schema import apply_with_schema
    from tests.test_schema_fill import ctx

    class OnePage:
        def new_page(self):
            page.set_content(LEVER_FORM.replace("What tech stack", "What is your favourite colour"))
            page.goto = lambda *a, **k: None
            page.close = lambda *a, **k: None  # keep it open so the test can look at it afterwards
            return page

    j = _job(url="https://jobs.lever.co/acme/123", ats="lever")
    cfg = {
        "identity": {"first_name": "Sam", "last_name": "Lee", "email": "sam@example.com"},
        "apply": {"auto_submit": True, "stop_on_captcha": True, "screenshot_dir": str(tmp_path)},
    }
    res = apply_with_schema(j, "", cfg, OnePage(), ctx(market="india"), str(tmp_path / "s.png"))
    assert res.status == "needs_review" and "needs your answer" in res.note
    assert page.input_value('input[name="email"]') == ""


def test_digest_caps_the_waiting_list():
    from types import SimpleNamespace

    t = SimpleNamespace()
    old = [
        {
            "id": str(i),
            "company": f"C{i}",
            "title": "T",
            "url": "u",
            "note": "needs your answer: Q",
            "updated": "2026-01-01",
            "cv_url": "",
        }
        for i in range(130)
    ]
    md, _ = daily_markdown(t, [], old, [], [], {}, "2027-01-01")
    text = "\n".join(md)
    assert "30 more" in text and "C129" not in text


# ---------------------------------------------------------------- supervisor's required changes
def test_current_pay_is_never_answered_with_the_expected_figure():
    from jobpilot.apply.questions import answer
    from tests.test_schema_fill import ctx

    c = ctx(market="india", answers={"expected ctc": "30 LPA"})
    for label in (
        "What is your current CTC? (Split it in Fixed + variable + stocks)",
        "Current Compensation (Yearly)",
        "What is your current salary?",
    ):
        a = answer(Question(key="k", label=label, kind="text", required=True), c)
        assert not a.ok, label
    assert answer(Question(key="k", label="Expected CTC", kind="text", required=True), c).value == "30 LPA"


def test_required_boxes_that_share_your_data_or_state_facts_are_never_ticked(page):  # noqa: F811
    from jobpilot.apply import _tick_consents

    page.set_content(
        '<label><input type="checkbox" id="a" required> I consent to the processing of my personal data</label>'
        '<label><input type="checkbox" id="b" required> I consent to share my resume with external partners</label>'
        '<label><input type="checkbox" id="c" required> I consent to you storing my data for other opportunities</label>'
        '<label><input type="checkbox" id="d" required> I certify I have 5+ years of experience</label>'
        '<ul><li class="application-question"><label><input type="checkbox" id="e" required> I acknowledge</label></li></ul>'
    )
    _tick_consents(page)
    ticked = [i for i in "abcde" if page.is_checked(f"#{i}")]
    assert ticked == ["a"]


def test_notice_period_ranges_and_how_you_heard():
    assert _ans("Notice Period", "single", ["Immediate", "0-15 days", "16-30 days", "31-60 days"]).value == "16-30 days"
    assert _ans("Please tell us how you heard about this opportunity.", "text").ok


def test_pay_questions_are_filled_only_when_the_form_insists():
    from jobpilot.apply.schema import plan
    from tests.test_schema_fill import ctx

    c = ctx(market="india", answers={"expected ctc": "30 LPA"})
    c.user = [{"match": r"^\W*current\W+compensation\W+yearly\W*$", "answer": "21 LPA", "from": "form"}]
    qs = [
        Question(key="a", label="Current Compensation (Yearly)", kind="text", required=False),
        Question(key="b", label="Expected CTC", kind="text", required=False),
        Question(key="c", label="Current Compensation (Yearly)", kind="text", required=True),
    ]
    fills, need, _ = plan(qs, c)
    assert [q.key for q, _a in fills] == ["c"] and not need


def test_default_yes_covers_willingness_but_never_facts_legal_or_pay():
    from jobpilot.apply.questions import answer
    from tests.test_schema_fill import ctx

    c = ctx(market="india")
    c.default_yes = True

    def ans(label, kind="single", choices=("Yes", "No")):
        return answer(Question(key="k", label=label, kind=kind, required=True, choices=list(choices)), c)

    assert ans("Are you willing to travel 30%?").value == "Yes"
    assert ans("This role requires you to be in Delhi. Are you okay with that?", "longtext", ()).value == "Yes"
    assert ans("Please share my resume with external partners for job seeking purposes.", "bool", ()).value == "Yes"
    assert ans("Do you have 5+ years of Kubernetes experience?").source != "your default: yes"
    assert ans("Will you require visa sponsorship?").source == "country rules"
    assert not ans("What is your current compensation?", "text", ()).ok
    assert ans("Describe your leadership style", "longtext", ()).source != "your default: yes"
    c.default_yes = False
    assert (
        not ans("Are you willing to travel 30%?").ok
        or ans("Are you willing to travel 30%?").source != "your default: yes"
    )
