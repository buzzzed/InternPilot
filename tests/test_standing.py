"""Answers for every employer (080): only rules the person turned on, never an untrue or legally binding answer."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from conftest import dashboard_client

from internpilot.agents import standing
from internpilot.agents.resolver import Question
from internpilot.ats.forms import FormFiller
from internpilot.models import Job, JobStatus, PendingQuestion

YN = ["Yes", "No"]
ALL_ON = {"no_ties": {"on": True, "except": ["Acme Robotics"]}, "privacy_ack": {"on": True}, "certify": {"on": True},
          "heard_about": {"on": True, "text": "Company website"}, "offers": {"on": True},
          "background": {"on": True, "value": "Yes"}, "summer_onsite": {"on": True},
          "locations": {"on": True, "list": ["New York, NY", "San Francisco", "Los Angeles"]}}
NYC = ("This program is based in New York City and relocation assistance will not be offered. Are you able to work on-site "
       "in New York City for the full duration of the internship?")
NYC_OPTS = ["Yes, I already live in or near New York City", "Yes, I will arrange my own relocation to New York City",
            "No, I am unable to work on-site in New York City"]


@pytest.fixture()
def on(container):
    standing.save(container.db, ALL_ON)
    return container


def ask(c, label, kind="select", options=None, company="Example Co", worked=()):
    got = standing.answer(c.db, Question(label, kind, options if options is not None else YN, True), company, worked)
    return got[0].value if got else None


def test_everything_is_off_until_turned_on(container):
    for label in ("Do you have any relatives employed by Example Co?", "Are you currently employed by a client, partner, or "
                  "competitor of Example Co?", "Where did you first hear about this job?"):
        assert ask(container, label) is None


@pytest.mark.parametrize(("label", "kind", "options", "want"), [
    ("Are you currently employed by a client, partner, or competitor of Example Co?", "select", YN, "No"),
    ("Do you have any relatives employed by Example Co?", "radio", YN, "No"),
    ("CONFLICT OF INTEREST", "text", [], "None"),
    ("GDPR Acknowledgement", "select", ["I acknowledge", "I do not acknowledge"], "I acknowledge"),
    ("Job Applicant Data Privacy Notice", "checkbox", [], "true"),
    ("I certify that the information provided is accurate and complete", "checkbox", [], "true"),
    ("Where did you first hear about this job?", "select", ["LinkedIn", "Careers page", "Friend"], "Careers page"),
    ("How did you learn about the residency program?", "text", [], "Company website"),
    ("Do you have any, or anticipate any upcoming offer deadlines?", "select", YN, "No"),
    ("Are you willing to undergo a background check?", "select", YN, "Yes"),
    (NYC, "combobox", NYC_OPTS, NYC_OPTS[1]),
    ("Can you work out of McLean, VA for the duration of the internship?", "select", YN, "Yes"),
    ("What is your top location preference?", "text", [], "New York, NY"),
    ("Please select your current location OR preferred office location:", "radio",
     ["SF (our office is located downtown)", "NYC (our office is located in Soho)", "Neither"],
     "NYC (our office is located in Soho)"),
    ("Which location are you applying for?", "select", ["Palo Alto, California", "Los Angeles, California"],
     "Los Angeles, California"),
])
def test_the_questions_that_stopped_real_applications(on, label, kind, options, want):
    assert ask(on, label, kind, options) == want


@pytest.mark.parametrize(("label", "kind", "options"), [
    ("Arbitration Acknowledgment: I certify this is accurate and agree to arbitration", "checkbox", []),
    ("I agree to the arbitration agreement", "select", ["I agree", "I do not agree"]),
    ("Are you bound by a non-compete agreement?", "select", YN),
    ("Electronic signature: I certify the above is true and correct", "checkbox", []),
    ("Have you ever been convicted of a felony?", "select", YN),
    ("I certify that I am a U.S. citizen and this is accurate", "checkbox", []),
    ("I affirm that I am authorized to work in the United States", "checkbox", []),
    ("I confirm I do not have any relatives employed by Example Co", "select", YN),
    ("Do you have a family member who is a government official?", "select", YN),
    ("I consent to the processing of my personal data and to marketing emails", "checkbox", []),
    ("I do not consent to the processing of my personal data", "checkbox", []),
    ("GDPR Acknowledgement", "select", YN + ["I agree"]),                     # two acknowledging options: unclear
    ("Have you ever failed a drug test?", "select", YN),
    ("Please see our privacy policy. We may use AI notetakers to transcribe interviews.", "radio",
     ["Yes, I consent", "No, I do not consent"]),
    ("Are you able to work on-site in our New York office for 6-12 months?", "select", YN),
    ("Can you work in person during the fall semester?", "select", YN),
    ("Are you able to work on-site in our London office for the full summer?", "select", YN),
    ("Are you able to work from our office without relocation assistance?", "select", YN),
    (NYC, "select", ["Yes, I already live nearby", "Yes, with relocation assistance", "No"]),
    ("Which location would you prefer?", "select", ["Chicago", "Austin"]),
    ("Have you previously refused a background check?", "select", YN),
    ("What is your offer deadline?", "date", []),
    ("Conflict of interest: I have none", "checkbox", []),
    ("Where did you hear about us?", "select", ["LinkedIn", "Friend"]),       # none is true: the person's
])
def test_never_answers_these_for_the_person(on, label, kind, options):
    assert ask(on, label, kind, options) is None


def test_no_ties_skips_listed_employers_and_ones_on_the_profile(on):
    q = "Do you have any relatives employed by this company?"
    assert ask(on, q) == "No"
    assert ask(on, q, company="Acme Robotics, Inc.") is None
    assert ask(on, "History with Example Co", options=["No", "Yes, former intern"], worked=["Example Co"]) is None


def test_offers_lapse_after_30_days(on, monkeypatch):
    q = "Do you have any upcoming offer deadlines?"
    assert ask(on, q) == "No"
    rules = standing.load(on.db)
    rules["offers"]["at"] = (datetime.now(timezone.utc) - timedelta(days=31)).isoformat()
    import json
    on.db.set_state(standing.KEY, json.dumps(rules))
    assert ask(on, q) is None


def test_the_form_filler_uses_them_and_respects_pause_on_attestations(on):
    job = Job(id="s1", source="greenhouse", company="Example Co", title="Intern", url="https://x.test/1",
              apply_url="https://x.test/1", status=JobStatus.QUEUED_AUTO)
    ra = on.application.ra
    field = {"id": "1", "kind": "checkbox", "required": True, "options": [], "section": "",
             "label": "I certify that the information provided is accurate and complete"}
    ff = FormFiller(on.profile, ra, "resume.pdf")
    ans, pend = asyncio.run(ff.decide(field, job, []))
    assert pend is None and ans.value == "true"
    ff.attest = "pause"
    ans, pend = asyncio.run(ff.decide(field, job, []))
    assert ans is None and pend.reason == "attestation"


def test_api_saves_only_known_rules(container):
    with dashboard_client(container) as web:
        assert all(not r["on"] for r in web.get("/api/standing-answers").json()["rules"].values())
        r = web.put("/api/standing-answers", json={"no_ties": {"on": True, "except": [" Acme  Inc "]},
                                                   "arbitration": {"on": True}, "heard_about": {"on": True, "text": ""}})
        got = r.json()["rules"]
        assert r.status_code == 200 and "arbitration" not in got
        assert got["no_ties"]["on"] and got["no_ties"]["except"] == ["Acme Inc"]
        assert got["heard_about"]["on"] is False and got["certify"]["on"] is False


def test_turning_a_rule_on_clears_only_the_waiting_questions_it_answers(container):
    c = container
    job = Job(id="w1", source="greenhouse", company="Example Co", title="Intern", url="https://x.test/1",
              apply_url="https://x.test/1", status=JobStatus.NEEDS_INPUT)
    c.db.save_job(job)
    for text in ("Do you have any relatives employed by Example Co?", "Do you agree to arbitration?"):
        c.db.add_question(PendingQuestion(job_id="w1", question=text, field_type="select", options=YN, reason="sensitive"))
    with dashboard_client(c) as web:
        assert web.get("/api/standing-answers").json()["asked"]["no_ties"] == 1
        assert c.db.open_question_count("w1") == 2                       # looking changes nothing
        assert web.put("/api/standing-answers", json={"no_ties": {"on": True}}).json()["answered"] == 1
    assert c.db.open_question_count("w1") == 1                           # arbitration still waits for the person
