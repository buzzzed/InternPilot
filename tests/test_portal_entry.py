"""Getting from a posting to its form: the seven applications that failed on real careers sites on 2026-12-30."""
import asyncio

import pytest
from conftest import live_apply
from playwright.async_api import async_playwright
from sqlalchemy import text
from test_candidate_intelligence import StubLLM, job, pa, transfer_profile  # noqa: F401 - fixtures
from test_confidence_flow import make
from test_portals import mkjob

from internpilot.agents import autonomy
from internpilot.agents.application import CLOSE_NOTICE_JS
from internpilot.agents.profile import choose_option
from internpilot.agents.resolver import Question, QuestionResolver
from internpilot.agents.responses import ResponseAgent
from internpilot.ats.forms import APPLY_ENTRY_RX, BUTTONS_JS, SCAN_JS
from internpilot.dashboard.stops import stop_reason
from internpilot.models import AppStatus


def _base(c) -> str:
    return c.settings.discovery.fixture_url.rsplit("/api", 1)[0]


@pytest.mark.parametrize("how", ["notice", "slovak"])
def test_the_form_behind_a_notice_or_another_language_is_filled(container, submissions, how):
    c, before = container, len(submissions())
    app = c.application.apply(mkjob(c, _base(c), f"/fixtures/entry/{how}/401"), submit=False)
    assert app.status == AppStatus.DRY_RUN_OK, app.error
    assert app.answers and len(submissions()) == before


def test_a_sign_in_that_loads_late_is_a_sign_in(container):
    """It was read as an application form with an email field."""
    app = live_apply(container, mkjob(container, _base(container), "/fixtures/entry/arrow/402"))
    assert app.status == AppStatus.NEEDS_LOGIN and not app.answers, app.error


def test_an_email_and_terms_page_goes_to_the_person(container, submissions):
    """It used to press Next until the step limit. Terms and codes are never accepted or typed for the person."""
    c, before = container, len(submissions())
    app = live_apply(c, mkjob(c, _base(c), "/fixtures/entry/email/403"))
    assert app.status == AppStatus.NEEDS_HUMAN and "confirm your email on" in app.error
    assert not app.answers and len(submissions()) == before
    why = stop_reason("needs_human", {"error": app.error, "evidence": app.evidence})
    assert why["kind"] == "verify" and "accept the terms if you agree" in why["need"]


def test_the_form_is_filled_once_the_person_confirmed_their_email(container):
    c = container
    c.settings.application.human_wait_minutes = 1
    app = c.application.apply(mkjob(c, _base(c), "/fixtures/entry/email/404?after=4000"), submit=False, human=True)
    assert app.answers and "confirm your email" not in (app.error or "")


DIALOG = "<div role=dialog aria-modal=true style='width:300px;height:200px'>{}</div>"
X = "<button aria-label='Close'>\u00d7</button>"


@pytest.mark.parametrize("inside, closed", [
    (X + "<h3>Welcome!</h3>", True),
    (X + "<p>By closing this you agree to our terms.</p>", False),
    (X + "<p>We use cookies.</p>", False),
    (X + "<label>Email<input></label>", False),
    (X + "<button>Submit application</button>", False),
    ("<button>OK</button><p>Your session is ending.</p>", False),
    (X + "<p>Verify you are human</p>", False),
])
def test_only_a_plain_notice_is_closed(inside, closed):
    async def go():
        async with async_playwright() as p:
            b = await p.chromium.launch()
            try:
                page = await b.new_page()
                await page.set_content(DIALOG.format(inside))
                return await page.evaluate(CLOSE_NOTICE_JS)
            finally:
                await b.close()
    assert asyncio.run(go()) is closed


def test_a_page_with_no_body_yet_reads_as_empty():
    async def go():
        async with async_playwright() as p:
            b = await p.chromium.launch()
            try:
                page = await b.new_page()
                await page.evaluate("() => document.body.remove()")
                return await page.evaluate(SCAN_JS), await page.evaluate(BUTTONS_JS)
            finally:
                await b.close()
    assert asyncio.run(go()) == ([], [])


@pytest.mark.parametrize("text, ok", [("Apply now \u00bb", True), ("Apply Now", True), ("Apply now > terms", False),
                                      ("Apply filters", False)])
def test_apply_button_wording(text, ok):
    assert bool(APPLY_ENTRY_RX.search(text)) is ok


@pytest.mark.parametrize("q, want", [
    ("When do you expect to graduate? Month and year", "May 2029"),
    ("When are you expecting to graduate (month and year)?", "May 2029"),
    ("When do you plan to graduate?", "May 2029"),
    ("What year do you expect to graduate?", None),
    ("Do you expect to graduate between December 2027 and June 2028?", None),
])
def test_graduation_wordings(pa, q, want):  # noqa: F811
    got = pa.answer(q, field_type="text")
    if want:
        assert got is not None and got.value == want
    else:
        assert got is None or got.value != "May 2029"


# ------------------------------------------------------------------ reading an Eightfold form
def _scan(html: str) -> list[dict]:
    async def go():
        async with async_playwright() as p:
            b = await p.chromium.launch()
            try:
                page = await b.new_page()
                await page.set_content(html)
                return await page.evaluate(SCAN_JS)
            finally:
                await b.close()
    return asyncio.run(go())


WHO = "<label for=a>First Name</label><input id=a type=text><label for=b>Email</label><input id=b type=email>"
BOX = "<div><div>Upload your resume/CV*</div><div><span><input type=file style='display:none'>Drag &amp; drop</span></div></div>"
RADIO = """<fieldset><legend>Application Questions</legend><label for=q1>Only U.S. citizens are eligible. Do you meet the
citizenship requirement?</label><div role=radiogroup id=q1 aria-labelledby=missing>
<input type=radio name=q1 id=y readonly><label for=y>Yes</label><input type=radio name=q1 id=n readonly><label for=n>No</label>
</div></fieldset>"""
ABOVE = """<input id=x><div><p>To be considered you must be a U.S. Person.</p><ul><li>U.S. Citizen</li><li>U.S. National</li></ul>
<div><label for=c>Please indicate if you belong to one of the categories above:</label>
<select id=c><option>Yes<option>No</select></div></div>"""


def test_a_hidden_upload_box_counts_only_inside_an_application():
    files = [f for f in _scan(WHO + BOX) if f["kind"] == "file"]
    assert [f["label"] for f in files] == ["Resume/CV *"] and files[0]["late"] and files[0]["required"]
    assert not _scan(BOX)      # "upload a resume to see your match" on a posting


def test_a_radio_group_is_named_by_its_own_label_not_the_section():
    f = next(f for f in _scan(RADIO) if f["kind"] == "radio")
    assert f["label"].startswith("Only U.S. citizens are eligible") and f["options"] == ["Yes", "No"]


def test_a_question_about_the_text_above_carries_that_text(pa):  # noqa: F811
    f = next(f for f in _scan(ABOVE) if f["kind"] == "select")
    assert "U.S. Citizen U.S. National" in f["label"]
    pa.p.work_authorization.us_citizen = True
    assert pa.answer(f["label"], "select").value == "Yes"
    pa.p.work_authorization.us_citizen = None
    assert pa.answer(f["label"], "select") is None


def test_a_bare_privacy_heading_carries_its_help_text():
    f = _scan("<label for=p>Privacy</label><input id=p><div id=p-description>By selecting Yes you consent to "
              "advertisements.</div>")[0]
    assert "advertisements" in f["label"]


def test_the_sites_own_phone_country_is_replaced(pa, db):  # noqa: F811
    ff = make(pa, db, mode=None)
    f = {"kind": "combobox", "label": "Country code"}
    assert ff._wrong_default({**f, "value": "(+91) India"}) and ff._wrong_default({**f, "value": "(+1 204) Canada"})
    assert not ff._wrong_default({**f, "value": "(+1) United States of America"})
    assert not ff._wrong_default({**f, "value": ""}) and not ff._wrong_default({**f, "label": "Country", "value": "India"})


def test_a_posting_with_nothing_to_fill_is_not_an_application(container, submissions):
    """"Apply Now" looks like a Submit button. With nothing entered it must be neither clicked nor called filled."""
    c, before = container, len(submissions())
    app = live_apply(c, mkjob(c, _base(c), "/fixtures/entry/empty/405"))
    assert app.status == AppStatus.FAILED and "nothing on the page could be filled" in app.error
    assert len(submissions()) == before


def test_an_agreement_over_the_form_is_the_persons(container, submissions):
    c, before = container, len(submissions())
    app = live_apply(c, mkjob(c, _base(c), "/fixtures/entry/agree/406"))
    assert app.status == AppStatus.NEEDS_HUMAN and "agree to the notice on" in app.error
    assert app.answers and len(submissions()) == before
    assert stop_reason("needs_human", {"error": app.error})["title"] == "A notice for you to accept"


def test_follow_ups_are_answered_before_an_upload_that_covers_the_page(container):
    c = container
    app = live_apply(c, mkjob(c, _base(c), "/fixtures/entry/upload/407"))
    assert app.status == AppStatus.NEEDS_HUMAN and "agree to the notice on" in app.error, app.error
    assert app.answers["Details"] == "Other"
    with c.db.engine.connect() as x:
        n = x.execute(text("select count(*) from question_log where application_id=:a and question like 'Resume%'"),
                      {"a": app.id}).scalar()
    assert n == 1      # attached once, although the page redraws the box


def test_a_dropdown_that_ignored_the_click_is_chosen_again(container):
    """The answer was recorded although the page still said "Select"."""
    c = container
    app = c.application.apply(mkjob(c, _base(c), "/fixtures/entry/deaf/408"), submit=False)
    assert app.status == AppStatus.DRY_RUN_OK, app.error
    assert app.answers["How did you hear about this position?"] == "Other"


def test_a_dropdown_that_never_takes_the_choice_is_not_recorded_as_answered(container, submissions):
    c, before = container, len(submissions())
    app = live_apply(c, mkjob(c, _base(c), "/fixtures/entry/stuck/409"))
    assert app.status == AppStatus.NEEDS_INPUT and "How did you hear" in app.error
    assert "How did you hear about this position?" not in app.answers and len(submissions()) == before


# ------------------------------------------------------------------ never a false no
@pytest.mark.parametrize("q, over_18, want", [
    ("Are you 16 years or older?", True, "Yes"),
    ("Are you 16 years or older?", None, None),
    ("Are you at least 21 years of age?", True, None),
    ("Are you 18 years of age or older?", True, "Yes"),
    ("Are you under 18 years of age?", True, "No"),
])
def test_age_is_computed_or_asked(pa, q, over_18, want):  # noqa: F811
    pa.p.work_authorization.over_18 = over_18
    got = pa.answer(q, "select")
    assert (got.value if got else None) == want
    if want is None:
        assert autonomy.settle(Question(q, "select", ["Yes", "No"], True), pa, pa.db, "Acme") is None


@pytest.mark.parametrize("q", ["Please indicate if you belong to one of the categories above:",
                               "Do any of the statements below apply to you?", "Application Questions"])
def test_a_question_that_was_not_read_is_never_a_no(pa, q):  # noqa: F811
    asked = Question(q, "select", ["Yes", "No"], True)
    assert autonomy.settle(asked, pa, pa.db, "Acme") is None
    llm = StubLLM()
    got, _ = QuestionResolver(pa, ResponseAgent(pa, pa.db, llm), pa.db, llm).reason(asked, job(), None, True)
    assert got is None and not llm.calls


def test_accommodation_details_never_carry_the_disability_answer(pa):  # noqa: F811
    q = "Please list the details of your request. If no disability or religious accommodation is required, please type N/A."
    pa.p.eeo.disability = False
    assert pa.answer(q, "text") is None
    assert autonomy.settle(Question(q, "text", [], True), pa, pa.db, "Acme").answer.value == "N/A"
    assert pa.answer("Disability status", "select").value.startswith("No, I do not have a disability")


def test_visa_status_and_ethnic_group(pa):  # noqa: F811
    pa.p.work_authorization.us_citizen, pa.p.eeo.race = True, "Asian"
    visa = pa.answer("If yes, please indicate Visa status", "select")
    assert choose_option(["A citizen of the U.S.", "A U.S. asylee", "None of the Above"], visa) == "A citizen of the U.S."
    assert pa.answer("Please indicate the ethnic group with which you identify.", "select").value == "Asian"
