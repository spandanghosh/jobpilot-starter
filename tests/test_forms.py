"""Form safety: answer rules (unit) and real-browser checks on sample application forms."""

import pytest

from jobpilot.apply import _confirmed, _fill_custom_questions
from jobpilot.apply.answers import host_allowed, resolve
from jobpilot.sources import detect_ats, inbox

ANSWERS = {
    "notice period": "30 days",
    "require sponsorship": "Yes",
    "years of experience": "2.5",
    "gender": "Prefer not to say",
    "willing to relocate": "Yes",
}


@pytest.mark.parametrize(
    "label,market,expected",
    [
        ("Will you now or in the future require visa sponsorship?", "india", "No"),
        ("Will you now or in the future require visa sponsorship?", "Germany", "Yes"),
        ("Do you require sponsorship to work in the United Kingdom?", "india", "Yes"),
        ("Are you legally authorized to work in this country?", "india", "Yes"),
        ("Are you legally authorized to work in this country?", "Netherlands", "No"),
        ("Are you authorized to work in India?", "Germany", "Yes"),
        ("Are you authorised to work in the EU?", "india", "No"),
        ("How many years of experience do you have?", "india", "2.5"),
        ("What is your notice period?", "india", "30 days"),
        ("Gender", "india", "Prefer not to say"),
    ],
)
def test_safe_answers(label, market, expected):
    assert resolve(label, ANSWERS, market)[0] == expected


@pytest.mark.parametrize(
    "label",
    [
        "Do you NOT require sponsorship?",
        "Years of experience with Kubernetes",
        "How many years have you worked in Go?",
        "Are you a citizen of the United States?",
        "Have you ever been convicted of a crime?",
        "What is your current salary?",
        "Race / Ethnicity",  # EEO not configured -> never guessed
        "Veteran status",
    ],
)
def test_never_guessed(label):
    assert resolve(label, ANSWERS, "india")[0] is None


def test_loose_config_key_cannot_answer_sensitive_question():
    # the old bug: "require sponsorship": "Yes" answered every sponsorship question, even in India
    assert resolve("Do you require sponsorship?", {"require sponsorship": "Yes"}, "india")[0] == "No"


def test_host_allow_list_and_ats_detection():
    assert host_allowed("https://job-boards.greenhouse.io/x/jobs/1", "greenhouse")
    assert not host_allowed("https://evil.example/?greenhouse.io", "greenhouse")
    assert not host_allowed("http://jobs.lever.co/x", "lever")  # https only
    assert detect_ats("https://evil.example/apply?next=boards.greenhouse.io") == "other"
    assert detect_ats("https://jobs.eu.lever.co/acme/1") == "lever"


def test_inbox_cannot_spoof_ats(tmp_path):
    p = tmp_path / "i.jsonl"
    p.write_text('{"company":"X","title":"AI Engineer","url":"https://evil.example/f","ats":"greenhouse"}\n')
    assert inbox(str(p))[0].ats == "other"


# ------------------------------------------------------------ real browser
FORM = """<form>
 <label for="np">Notice period *</label><input id="np" required>
 <label for="sp">Will you require visa sponsorship? *</label><input id="sp" required>
 <label for="k8">Years of experience with Kubernetes *</label><input id="k8" required>
 <fieldset><legend>I certify the information is accurate *</legend>
   <input type="checkbox" id="cert" name="cert"><label for="cert">Yes</label></fieldset>
 <fieldset><legend>Preferred office</legend>
   <input type="radio" name="office" id="o1"><label for="o1">A</label></fieldset>
 <input type="email" aria-required="true" name="alt_email" aria-label="Alternate email">
 <button type="submit">Submit</button></form>"""


@pytest.fixture()
def page():
    pw_mod = pytest.importorskip("playwright.sync_api")
    try:
        pw = pw_mod.sync_playwright().start()
        browser = pw.chromium.launch()
    except Exception as e:  # noqa: BLE001
        pytest.skip(f"chromium unavailable: {e}")
    pg = browser.new_page()
    yield pg
    browser.close()
    pw.stop()


def test_form_fills_safely_and_reports_every_required_gap(page):
    page.set_content(FORM)
    missing = _fill_custom_questions(page, ANSWERS, market="india")
    assert page.input_value("#np") == "30 days"
    assert page.input_value("#sp") == "No"  # India: no sponsorship needed
    assert page.input_value("#k8") == ""  # never fills total years here
    joined = " | ".join(missing)
    assert "Kubernetes" in joined and "skill-specific" in joined
    assert "I certify" in joined  # required checkbox caught
    assert "Alternate email" in joined  # aria-required caught
    assert "Preferred office" not in joined  # optional radio ignored
    assert not page.is_checked("#cert")  # never ticks attestations


def test_abroad_market_flips_sponsorship(page):
    page.set_content(FORM)
    _fill_custom_questions(page, ANSWERS, market="Germany")
    assert page.input_value("#sp") == "Yes"


def test_thank_you_already_on_page_is_not_a_confirmation(page):
    page.set_content(
        "<p>Thank you for applying to many jobs with us!</p><form><textarea></textarea><button>Submit</button></form>"
    )
    before = page.evaluate("() => location.href")
    ok, why = _confirmed(page, before, ["thank you for applying"])
    assert not ok and "no confirmation" in why


def test_new_confirmation_after_submit_counts(page):
    page.set_content("<form><textarea></textarea><button>Submit</button></form>")
    before = page.url
    page.evaluate("() => setTimeout(() => { document.body.innerHTML = '<h1>Application submitted</h1>'; }, 300)")
    ok, why = _confirmed(page, before, [])
    assert ok and "application submitted" in why


def test_validation_errors_reported(page):
    page.set_content(
        "<form><input aria-invalid='true' style='width:50px'><textarea></textarea><button>Submit</button></form>"
    )
    ok, why = _confirmed(page, page.url, [])
    assert not ok and "validation errors" in why


REAL_IDS = """<form>
 <label for="31933">Notice period *</label><input id="31933" required>
 <label for="09a328e0-8d57-4f88-86ab-688de165abcd">Will you require visa sponsorship? *</label>
 <input id="09a328e0-8d57-4f88-86ab-688de165abcd" required>
 <button type="submit">Submit</button></form>"""


def test_fields_with_digit_first_ids_like_real_greenhouse_and_ashby(page):
    """Real forms use ids like '31933' and UUIDs; '#31933' is an invalid CSS selector (found by probe)."""
    page.set_content(REAL_IDS)
    missing = _fill_custom_questions(page, ANSWERS, market="india")
    assert page.input_value('[id="31933"]') == "30 days"
    assert page.input_value('[id="09a328e0-8d57-4f88-86ab-688de165abcd"]') == "No"
    assert missing == []


# ------------------------------------------------------------ the questions real Greenhouse forms ask
GH_FORM = """<form>
 <label for="pf">Preferred First Name*</label><input id="pf" required>
 <label for="ph">Phone*</label><input id="ph" type="tel" required>
 <label for="emp">Most Recent Employer*</label><input id="emp" required>
 <label for="ttl">Most Recent Job Title*</label><input id="ttl" required>
 <label for="why">What is it about this job that appeals to you?*</label><textarea id="why" required></textarea>
 <label for="auth">Are you legally authorized to work in the country you are applying to?*</label>
 <select id="auth" required><option value="">Select...</option><option value="1">Yes</option><option value="0">No</option></select>
 <label for="hear">How did you hear about us? *</label>
 <select id="hear" required><option value="">Select...</option><option>LinkedIn</option><option>Company careers page</option></select>
 <fieldset><legend>Will you require visa sponsorship? *</legend>
   <input type="radio" name="spons" id="sy" required><label for="sy">Yes</label>
   <input type="radio" name="spons" id="sn"><label for="sn">No</label></fieldset>
 <input type="checkbox" id="c1" required><label for="c1">By checking this box, I consent to the processing of my personal data *</label>
 <input type="checkbox" id="c2"><label for="c2">Send me marketing emails about future job opportunities</label>
 <fieldset><legend>Gender</legend><input type="radio" name="g" id="g1"><label for="g1">Prefer not to say</label></fieldset>
 <button type="submit">Submit</button></form>"""

FACTS = {
    "first_name": "Sam",
    "last_name": "Lee",
    "full_name": "Sam Lee",
    "email": "sam@example.com",
    "phone": "+00-0000000000",
    "linkedin": "",
    "website": "",
    "current_employer": "Example Payments",
    "current_title": "Software Engineer 2",
    "location": "Bengaluru",
    "notice": "30 days",
    "pitch": "The AI Engineer role at Acme is close to the work I do now. Most recently: built an agent pipeline.",
}


def test_real_greenhouse_style_questions_are_answered_truthfully(page):
    page.set_content(GH_FORM)
    no_eeo = {k: v for k, v in ANSWERS.items() if k != "gender"}  # EEO answered only if YOU configured it
    missing = _fill_custom_questions(
        page,
        no_eeo | {"how did you hear": "Company careers page"},
        market="United Kingdom",
        home="india",
        facts=FACTS,
        acknowledge=True,
    )
    assert page.input_value("#pf") == "Sam" and page.input_value("#ph") == "+00-0000000000"
    assert page.input_value("#emp") == "Example Payments" and page.input_value("#ttl") == "Software Engineer 2"
    assert "close to the work I do now" in page.input_value("#why")
    assert page.eval_on_selector("#auth", "e => e.options[e.selectedIndex].text") == "No"  # UK job, Indian home
    assert page.eval_on_selector("#hear", "e => e.options[e.selectedIndex].text") == "Company careers page"
    assert page.is_checked("#sy") and not page.is_checked("#sn")  # abroad: needs sponsorship
    assert page.is_checked("#c1")  # required data consent
    assert not page.is_checked("#c2") and not page.is_checked("#g1")  # never marketing / EEO
    assert missing == []


def test_consents_untouched_when_acknowledge_is_off(page):
    page.set_content(GH_FORM)
    missing = _fill_custom_questions(page, ANSWERS, market="india", home="india", facts=FACTS, acknowledge=False)
    assert not page.is_checked("#c1")
    assert any("consent" in m.lower() for m in missing)


def test_build_facts_uses_only_your_data():
    from jobpilot.apply.answers import build_facts
    from jobpilot.models import Job

    bank = {
        "experience": [{"company": "Example Payments", "title": "Software Engineer 2"}],
        "contact": {"location": "Bengaluru, India"},
    }
    f = build_facts(
        {"first_name": "Sam", "last_name": "Lee", "phone": "+00-0", "notice_period_days": 30},
        bank,
        Job(company="Acme", title="AI Engineer", url="u"),
        {"bullets": ["Built an agent pipeline that triages alerts."]},
    )
    assert f["current_employer"] == "Example Payments" and f["notice"] == "30 days"
    assert f["pitch"] == (
        "I'm applying for the AI Engineer role at Acme. Relevant work from my CV: "
        "Built an agent pipeline that triages alerts."
    )
    assert "close to the work" not in f["pitch"]


def test_facts_never_answer_legal_or_eeo_questions():
    from jobpilot.apply.answers import facts_answer

    for q in ("Do you require sponsorship?", "Gender", "Are you authorized to work in the UK?", "Are you a citizen?"):
        assert facts_answer(q, FACTS)[0] is None


ASHBY_TWO_FILES = """<form>
 <div class="autofill"><p>Autofill from resume</p><p>Upload your resume here to autofill key application fields.</p>
   <input type="file" id="af"></div>
 <div><label for="nm">Name*</label><input id="nm" name="_systemfield_name" required></div>
 <div class="field"><label>Resume*</label><div><input type="file" id="r1" required></div></div>
 <div class="field"><label>Cover letter</label><div><input type="file" id="cl"></div></div>
</form>"""


def test_cv_goes_into_the_real_resume_field_not_autofill(page, tmp_path):
    from jobpilot.apply import _resume_inputs

    page.set_content(ASHBY_TWO_FILES)
    ids = [el.get_attribute("id") for el in _resume_inputs(page)]
    assert ids == ["r1"]


def test_resume_index_choice():
    from jobpilot.apply import _resume_indexes

    assert _resume_indexes(["Autofill from resume Upload", "Resume*", "Cover letter"]) == [1]
    assert _resume_indexes(["Attach", "Cover letter"]) == [0]
    assert _resume_indexes(["Autofill from resume"]) == []


REACT_SELECT = """<div class="select-shell"><label id="q1-label" for="q1">%s*</label>
 <div class="select__control"><div class="select__value-container"><div class="val"></div>
  <div class="select__input-container"><input id="q1" role="combobox" aria-autocomplete="list" aria-required="true"></div>
 </div></div><div id="menu"></div></div>
<script>
 const opts = %s; const inp = document.getElementById('q1'), menu = document.getElementById('menu');
 inp.addEventListener('input', () => {
   menu.innerHTML = '';
   opts.filter(o => o.toLowerCase().includes(inp.value.toLowerCase())).forEach(o => {
     const d = document.createElement('div'); d.setAttribute('role', 'option'); d.innerText = o;
     d.onclick = () => { document.querySelector('.val').innerText = o; inp.value = ''; menu.innerHTML = ''; };
     menu.appendChild(d); });
 });
</script>"""


def _react(page, label, options):
    import json

    page.set_content(REACT_SELECT % (label, json.dumps(options)))
    return page.query_selector("#q1")


def test_react_select_picks_the_matching_option(page):
    from jobpilot.apply import _set_value

    el = _react(page, "Are you legally authorized to work in the country?", ["Yes", "No"])
    assert _set_value(page, el, "No")
    assert page.inner_text(".val") == "No"


def test_react_select_location_typeahead_matches_city(page):
    from jobpilot.apply import _set_value

    el = _react(page, "Location (City)", ["Bengaluru, Karnataka, India", "Bengkulu, Indonesia"])
    assert _set_value(page, el, "Bengaluru, India")
    assert page.inner_text(".val").startswith("Bengaluru, Karnataka")


def test_react_select_never_guesses_when_nothing_matches(page):
    from jobpilot.apply import _set_value

    el = _react(page, "How did you hear about us?", ["LinkedIn", "Referral"])
    assert not _set_value(page, el, "Company careers page")
    assert page.inner_text(".val") == ""


def test_no_does_not_match_none_of_the_above(page):
    from jobpilot.apply import _set_value

    el = _react(page, "Do you need sponsorship?", ["None of the above", "Nope"])
    assert not _set_value(page, el, "No")


def test_country_fact_from_location():
    from jobpilot.apply.answers import build_facts, facts_answer
    from jobpilot.models import Job

    f = build_facts({}, {"contact": {"location": "Bengaluru, India"}}, Job(company="A", title="T", url="u"), {})
    assert f["country"] == "India"
    assert facts_answer("Country*", f)[0] == "India"
    assert facts_answer("Country of citizenship*", f)[0] is None


def test_the_word_us_is_not_the_united_states():
    from jobpilot.apply.answers import resolve

    a = {"require sponsorship": "No"}
    assert resolve("Will you require sponsorship to work with us?", a, "india", "india")[0] == "No"
    assert resolve("Are you authorized to work for us?", a, "india", "india")[0] == "Yes"
    assert resolve("Will you require visa sponsorship to work in the US?", a, "india", "india")[0] == "Yes"
    assert resolve("Are you legally authorized to work in the U.S.?", a, "india", "india")[0] == "No"


def test_leaving_and_restriction_questions_go_to_the_user():
    from jobpilot.apply.answers import facts_answer, resolve

    for q in (
        "Why are you leaving your current role?",
        "Are you subject to any employment agreements and/or post-employment restrictions?",
    ):
        assert resolve(q, {}, "india", "india")[0] is None
        assert facts_answer(q, FACTS)[0] is None


def test_loose_labels_do_not_pick_up_facts():
    from jobpilot.apply.answers import facts_answer

    f = FACTS | {"website": "https://github.com/x", "country": "India"}
    assert facts_answer("Which office location do you prefer?", f)[0] is None
    assert facts_answer("Have you visited our company website?", f)[0] is None
    assert facts_answer("Link to your Github profile", f)[0] == "https://github.com/x"
    assert facts_answer("What is your current country of residence?*", f)[0] == "India"
    assert facts_answer("Location (City)*", f)[0] == "Bengaluru"
