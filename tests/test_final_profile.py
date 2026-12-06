"""Answers stay tied to the current candidate: profile or resume changes retire generated answers, answers given for
one company never reach another, and the applicant's own "which experience fits" notes reach the writer."""
from pathlib import Path

from test_llm_layer import POSTING, llm  # noqa: F401  (the stub-LLM fixture)

from internpilot.agents.candidate import CandidateFacts
from internpilot.agents.responses import ResponseAgent
from internpilot.models import Job

GENERAL = "Describe a technical challenge you solved and how you approached it."


def job(company="Acme", title="Software Intern"):
    return Job(source="t", company=company, title=title, description=POSTING, apply_url=f"https://{company}/1")


def test_a_new_resume_retires_answers_written_from_the_old_one(llm, db, profile_agent, tmp_path):  # noqa: F811
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"%PDF-1.4 first version")
    profile_agent.resume_path = resume
    ra = ResponseAgent(profile_agent, db, llm)
    before = profile_agent.fingerprint
    assert ra.answer_open(GENERAL, job())
    n = len(llm._client.calls)
    assert ra.answer_open(GENERAL, job("Bolt")) and len(llm._client.calls) == n   # same candidate: reused

    resume.write_bytes(b"%PDF-1.4 second version, longer")
    assert profile_agent.fingerprint != before
    assert ra.answer_open(GENERAL, job("Bolt"))
    assert len(llm._client.calls) == n + 1                                         # new resume: written again


def test_a_profile_edit_retires_generated_answers(llm, db, profile_agent):  # noqa: F811
    ra = ResponseAgent(profile_agent, db, llm)
    ra.answer_open(GENERAL, job())
    n = len(llm._client.calls)
    profile_agent.p.summary = (profile_agent.p.summary or "") + " Now also builds FPGA projects."
    profile_agent.reload_facts()
    ra.answer_open(GENERAL, job())
    assert len(llm._client.calls) == n + 1


def test_an_answer_given_for_one_company_is_never_offered_to_another(db, profile_agent):
    q = "In a couple of sentences, why are you interested in joining us at Acme for our internship?"
    db.kb_put(q, "Acme's robots.", source="user", category="motivation", scope="company:acme", reusable=False)
    db.kb_put("Which office would you prefer?", "Palo Alto", source="user", category="location", scope="general",
              reusable=False)
    profile_agent.invalidate_kb()
    assert profile_agent.kb_lookup(q.replace("Acme", "Bolt")) is None
    assert profile_agent.kb_lookup("Which office location would you prefer?") is None
    db.kb_put("Are you able to obtain a security clearance?", "Yes", source="user", category="clearance")
    profile_agent.invalidate_kb()
    assert profile_agent.kb_lookup("Are you able to obtain a security clearance? *") == "Yes"


def test_the_applicants_own_evidence_notes_reach_the_prompt(db, profile_agent, tmp_path):
    ra = ResponseAgent(profile_agent, db, None)
    assert ra.evidence_hint(job(title="Firmware Intern")) == ""          # no notes: no hint, nothing invented
    facts = tmp_path / "candidate.yaml"
    facts.write_text("evidence:\n  hardware: the sensor project\n  software: the web app\n"
                     "  default: the closest project\n  teamwork: the hackathon team\n")
    profile_agent.facts_path = facts
    profile_agent.reload_facts()
    assert CandidateFacts.load(facts).evidence["hardware"] == "the sensor project"
    assert ra.evidence_hint(job(title="Embedded Firmware Intern")).startswith("the sensor project")
    assert ra.evidence_hint(job(title="Backend Software Engineer Intern")).startswith("the web app")
    assert ra.evidence_hint(job(title="Quant Intern")).startswith("the closest project")
    p = ra.answer_prompt(GENERAL, job(title="Firmware Intern"), compress=False)
    assert "the sensor project" in p and "the hackathon team" in p
    assert "GitHub repository is real but not on the resume" in p and "no em dashes" in p


def test_example_profile_has_no_resume_until_one_is_configured(profile_agent):
    assert profile_agent.resume_sha256() is None
    profile_agent.resume_path = Path("/nonexistent/resume.pdf")
    assert profile_agent.resume_sha256() is None and len(profile_agent.fingerprint) == 12


def _resume_like(p) -> str:
    """Text that holds every resume-sourced item of a profile, as a PDF's text would."""
    parts = []
    for e in p.education:
        parts += [e.school, e.major, str(e.gpa or "")]
    for x in p.experience:
        parts += [x.company, x.title, *x.bullets]
    for pr in p.projects:
        if not pr.source:
            parts += [pr.name, *pr.bullets]
    for v in p.skills.values():
        parts += v
    return "\n".join(parts)


def test_resume_check_lists_profile_items_the_pdf_no_longer_has(profile_agent, tmp_path):
    from internpilot.pdfutil import write_minimal_pdf
    from internpilot.resume_check import check, resume_text

    p = profile_agent.p
    text = _resume_like(p)
    assert check(p, text)["missing"] == []
    school = p.education[0].school
    out = check(p, text.replace(school, "Another University"))
    assert {"kind": "school", "item": school} in out["missing"]
    assert check(p, "")["readable"] is False
    pdf = tmp_path / "r.pdf"
    write_minimal_pdf(pdf, f"{school} resume")
    assert school in resume_text(pdf)


def test_settings_shows_the_uploaded_resumes_fingerprint_and_check(container):
    from conftest import dashboard_client

    r = dashboard_client(container).get("/api/profile").json()["resume"]
    assert r["exists"] and len(r["sha256"]) == 64 and r["check"]["readable"] in (True, False)


def test_relocating_for_an_off_cycle_stint_is_answered_by_the_dates(profile_agent):
    """Before: "relocate to NYC for 6-12 months starting October 2026?" got Yes because relocation was checked
    first, though the applicant is enrolled until a later graduation."""
    q = ("This internship is based in New York City for 6-12 months starting October 2026. Are you available and "
         "willing to relocate to NYC for this duration?")
    assert profile_agent.answer(q, "radio").value == "No"
    plain = profile_agent.answer("Are you willing to relocate for this internship?", "radio")
    assert plain is None or plain.value == ("Yes" if profile_agent.p.work_authorization.willing_to_relocate else "No")


def test_found_in_real_dry_runs_address_location_and_template(profile_agent, db):
    """Before (real dry runs, 2026-12-06): a permanent-address question that mentions relocation assistance was
    answered "Yes"; Greenhouse's "Location (City)" got the home-address city instead of the current location; and
    the no-LLM template was typed into "If <company> didn't exist, what would you be interested in?"."""
    p = profile_agent.p
    q = ("Please provide your permanent address (city, state, zip code). We use this information to determine "
         "eligibility for relocation assistance for the internship.")
    a = profile_agent.answer(q, "text")
    assert a is not None and a.value not in {"Yes", "No"} and p.personal.address.city in a.value
    loc = profile_agent.answer("Location (City)", "combobox")
    assert loc is not None and loc.value == (p.personal.current_location or loc.value)
    assert profile_agent.answer("Are you willing to relocate?", "radio").value in {"Yes", "No"}

    ra = ResponseAgent(profile_agent, db, None)
    assert ra._template("If Acme didn't exist, what kind of company would you be most interested in?", job()) is None
    assert ra._template("Why do you want to join Acme?", job())


def test_status_question_with_verification_fine_print_is_not_a_sponsorship_question(profile_agent):
    """Before (real dry run): "...indicate your current Immigration and Work Authorization status. Verification
    will be required upon hire." was answered "No" by the sponsorship rule because of the word "required"."""
    q = ("U.S. Export Control laws require that access to certain technical information be limited to U.S. Persons "
         "(U.S. Citizens and Lawful Permanent Residents/Green Card Holders) and individuals granted appropriate "
         "authorization. Please indicate your current Immigration and Work Authorization status. Verification will "
         "be required upon hire.")
    a = profile_agent.answer(q, "combobox")
    if profile_agent.p.work_authorization.us_citizen:
        assert a is not None and "Citizen" in a.value
    s = profile_agent.answer("Will you now or in the future require sponsorship for employment visa status?", "radio")
    assert s.value == ("Yes" if profile_agent.p.work_authorization.needs_sponsorship else "No")
