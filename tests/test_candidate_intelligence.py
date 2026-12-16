"""Candidate knowledge base, hierarchical question resolution, verified memory, and autonomy metrics.

Question texts below are the patterns that real application attempts escalated to the person in December 2026
(employer names replaced). Each test pins the truthful resolution: answered from verified facts, left blank, or
sent to the person, never guessed.
"""
import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest
import yaml
from conftest import EXAMPLE_PROFILE

from internpilot.agents.candidate import CandidateFacts
from internpilot.agents.matching import MatchingAgent, split_requirements
from internpilot.agents.profile import CandidateProfile, ProfileAgent
from internpilot.agents.resolver import Question, QuestionResolver, categorize, numbers_grounded, scope_for
from internpilot.agents.responses import ResponseAgent
from internpilot.ats.forms import FormFiller, _infer_section, _limits
from internpilot.llm import LLMUnavailable
from internpilot.models import Job, JobStatus, PendingQuestion


class StubLLM:
    """Returns whatever `fn(prompt)` says; records every call."""

    def __init__(self, fn=None):
        self.fn = fn or (lambda prompt: {"decision": "needs_human"})
        self.calls: list[tuple[str, str]] = []

    def available(self):
        return True

    def model_for(self, purpose):
        return "stub"

    def structured(self, purpose, prompt, schema, effort=None, max_tokens=4000):
        self.calls.append((purpose, prompt))
        return schema.model_validate(self.fn(prompt))

    def text(self, purpose, prompt, effort=None, max_tokens=4000):
        self.calls.append((purpose, prompt))
        return self.fn(prompt)


@pytest.fixture
def transfer_profile(tmp_path):
    """A transfer student: current school with no GPA yet, previous school with one."""
    d = yaml.safe_load(EXAMPLE_PROFILE.read_text())
    d["education"] = [
        {"school": "Example Institute of Technology", "degree": "Bachelor of Science", "major": "Computer Engineering",
         "start": "Aug 2026", "end": "May 2029", "grad_month": "May", "grad_year": 2029, "current": True},
        {"school": "Sample State University", "degree": "Bachelor of Science", "major": "Computer Science",
         "start": "Aug 2025", "end": "May 2026", "gpa": "3.90", "notes": ["Transferred May 2026"]},
    ]
    d["preferences"] = {"start_date": "Mid-May 2027", "hear_about": "Online job board",
                        "target_terms": ["Summer 2027"]}
    facts = tmp_path / "candidate.yaml"
    facts.write_text(yaml.safe_dump({
        "facts": [
            {"topic": "education.current.gpa", "text": "No GPA established yet at Example Institute of Technology.",
             "source": "user"},
            {"topic": "languages.spoken", "text": "Speaks English only.", "source": "user"},
        ],
        "hobbies": ["Tennis", "Soccer", "Chess"],
    }))
    return CandidateProfile.model_validate(d), facts


@pytest.fixture
def pa(db, transfer_profile):
    prof, facts = transfer_profile
    return ProfileAgent(prof, db, facts)


def resolver(pa, db, llm=None):
    return QuestionResolver(pa, ResponseAgent(pa, db, llm), db, llm)


def job(company="Acme Robotics", title="Software Engineering Intern", source="greenhouse:acme", desc="Build things."):
    return Job(id=f"j-{company}-{title}"[:40], source=source, company=company, title=title, description=desc,
               apply_url="https://example.test/apply")


def fid(pa, topic):
    return next(f.id for f in pa.facts.facts if f.topic == topic)


def decide(pa, db, field, llm=None, j=None, context=None):
    ra = ResponseAgent(pa, db, llm)
    ff = FormFiller(pa, ra, "resume.pdf", resolver=QuestionResolver(pa, ra, db, llm))
    f = {"id": "1", "kind": "text", "required": True, "options": [], "section": "", **field}
    ans, pend = asyncio.run(ff.decide(f, j or job(), context or []))
    return ans, pend, ff._last


# ---------------------------------------------------------------- knowledge base
def test_knowledge_base_keeps_schools_separate_and_sources_every_fact(pa, tmp_path):
    kb = pa.facts
    assert all(f.source for f in kb.facts)
    cur = kb.find("education.current")
    prev = kb.find("education.previous")
    assert any("Current university: Example Institute of Technology" in f.text for f in cur)
    assert any("Previous university: Sample State University" in f.text and "3.90" in f.text for f in prev)
    # The previous school's GPA never appears on the current school's line.
    cur_line = next(f for f in cur if f.topic == "education.current")
    assert "3.90" not in cur_line.text and "GPA" not in cur_line.text
    assert "No GPA established yet" in kb.find("education.current.gpa")[0].text
    assert kb.find("languages.spoken")[0].source == "user"
    assert "Tennis" in kb.find("personal.hobbies")[0].text
    kb.snapshot(tmp_path / "kb.json")
    assert json.loads((tmp_path / "kb.json").read_text())["facts"][0]["id"] == "F1"


def test_inferred_facts_are_marked(pa):
    standing = pa.facts.find("education.standing")[0]
    assert "inferred" in standing.source and "not a senior" in standing.text
    assert "inferred" in pa.facts.find("experience.current")[0].source


def test_missing_facts_file_is_fine(db):
    p = ProfileAgent(CandidateProfile.load(EXAMPLE_PROFILE), db, "does-not-exist.yaml")
    assert p.facts.find("education.current")
    assert CandidateFacts.load(None).facts == []


# ---------------------------------------------------------------- academic rules (GPA per institution)
GPA_RANGES = ["Please select from the following", "2.0 Below", "2.0 - 3.0", "3.1 - 3.4", "3.5 - 3.9", "4.0"]


def test_current_gpa_picks_not_applicable_when_offered(pa, db):
    ans, pend, last = decide(pa, db, {"label": "Current GPA *", "kind": "select",
                                      "options": ["Select...", "3.5 - 4.0", "3.0 - 3.49", "N/A - first semester"]})
    assert ans.value == "N/A - first semester" and pend is None


def test_optional_current_gpa_is_left_blank(pa, db):
    ans, pend, last = decide(pa, db, {
        "label": "If you are currently enrolled in or have graduated from a university within the past 24 months, "
                 "what is your current or final GPA?", "kind": "radio", "required": False,
        "options": ["4.0", "3.5 - 3.9", "3.0 - 3.4", "2.5 - 2.9", "Below 2.5"]})
    assert ans is None and pend is None and last["stage"] == "blank"


def test_required_gpa_without_a_truthful_option_goes_to_the_person(pa, db):
    llm = StubLLM(lambda p: {"decision": "answer", "answer": "3.5 - 3.9", "fact_ids": ["F1"]})
    ans, pend, last = decide(pa, db, {"label": "GPA ✱", "kind": "select", "options": GPA_RANGES}, llm=llm)
    assert ans is None and pend.reason == "gpa"
    assert not llm.calls  # GPA is never handed to the model


def test_gpa_text_field_explains_the_transfer(pa, db):
    ans, pend, _ = decide(pa, db, {"label": "GPA *", "kind": "text"})
    assert ans.value.startswith("N/A") and "Sample State University" in ans.value and "3.90" in ans.value


def test_previous_university_gpa_comes_from_the_resume(pa, db):
    ans, _, _ = decide(pa, db, {"label": "What was your GPA at your previous university?", "kind": "text"})
    assert ans.value == "3.90"
    ans, _, _ = decide(pa, db, {"label": "Sample State University GPA", "kind": "select", "options": GPA_RANGES})
    assert ans.value == "3.90"  # entered as the "3.5 - 3.9" range by option matching


def test_standing_gpa_policy_is_used_only_when_you_set_it(pa, db):
    db.kb_put("standing gpa fallback", "Yes - use my previous school's GPA", category="gpa")
    ans, pend, last = decide(pa, db, {"label": "GPA ✱", "kind": "select", "options": GPA_RANGES})
    assert ans.value == "3.90" and last["stage"] == "memory"


# ---------------------------------------------------------------- rules: plausibility and real escalations
@pytest.mark.parametrize("label,kind,options,expected", [
    ("Will you be returning to school at the end of the internship to continue academic studies for at least one "
     "quarter/semester? *", "combobox", [], "Yes"),
    ("Will you now or in the future require our company to file a petition or application for employment - based "
     "immigration status on your behalf to begin employment?", "select", ["Select...", "Yes", "No"], "No"),
    ("What is your current or most recent security clearance status? *", "combobox", [], "None"),
    ("Would you like to receive our newsletter? We'll send you updates, news, and exclusive content directly to your "
     "inbox. *", "combobox", [], "No"),
    ("Are you available to start immediately or by January 2027? *", "combobox", [], "No"),
    ("Can you complete a 6 month internship starting January 2027? *", "text", [], "No"),
    ("Can you complete a 6 month internship starting immediately? *", "text", [], "No"),
    ("Are you able to start internship 2027 Spring AND Summer Semester?", "buttons", ["Yes", "No"], "No"),
    ("Are you a Senior? Will you be able to work full time starting in the fall? *", "text", [], "No"),
    ("Current Program Type", "radio", ["PhD", "Master's Degree", "MBA", "Bachelor's Degree", "Other"], "Bachelor's"),
    ("Will this be your final internship before graduating? ✱", "radio", ["Yes", "No"], "No"),
])
def test_real_escalated_questions_resolve_from_the_profile(pa, db, label, kind, options, expected):
    ans, pend, last = decide(pa, db, {"label": label, "kind": kind, "options": options})
    assert pend is None and last["stage"] == "profile"
    assert str(ans.value).startswith(expected)


def test_keyword_collisions_are_not_typed_in(pa, db):
    """A yes/no question that mentions "college" must not get the school's name."""
    llm = StubLLM()
    ans, pend, last = decide(pa, db, {"label": "Are you a current college student majoring in computer science or "
                                               "related field? *", "kind": "combobox"}, llm=llm)
    assert ans is None or "Institute" not in str(ans.value)
    assert llm.calls  # the rule's answer was implausible, so the question went on to reasoning


def test_dated_entry_fields_use_neighbouring_labels(pa, db):
    f = {"label": "Start date year *", "kind": "number"}
    _infer_section(f, ["School *", "Degree *", "Discipline *"])
    assert f["section"] == "education"
    ans, _, _ = decide(pa, db, {**f})
    assert ans.value == "2026"
    llm = StubLLM(lambda p: {"decision": "answer", "answer": "2027", "fact_ids": ["F1"]})
    ans, pend, _ = decide(pa, db, {"label": "End date year *", "kind": "number"}, llm=llm)
    assert ans is None and pend is not None and not llm.calls  # unplaced date part: never guessed


def test_heard_about_on_an_employer_board_and_the_other_follow_up(pa, db):
    ra = ResponseAgent(pa, db, None)
    ff = FormFiller(pa, ra, "resume.pdf", resolver=QuestionResolver(pa, ra, db, None))
    j = job(company="examplecorp", source="lever:examplecorp")
    ans, _ = asyncio.run(ff.decide({"id": "1", "kind": "select", "required": True, "label": "Where did you first hear "
                                    "about this job? ✱", "options": ["Select...", "LinkedIn", "Indeed", "Other"]}, j))
    assert ans.value == "Examplecorp Website" and "Other" in ans.candidates
    ff._other_value = ans.value  # set by fill() after it chose "Other"
    ans2, _ = asyncio.run(ff.decide({"id": "2", "kind": "text", "required": True,
                                     "label": "If you selected Other, please specify below:"}, j))
    assert ans2.value == "Examplecorp Website"


def test_exposure_questions_use_whole_words(db, transfer_profile):
    prof, facts = transfer_profile
    prof.projects[0].bullets.append("Streamed readings across the network to a dashboard.")
    p = ProfileAgent(prof, db, facts)
    assert ResponseAgent(p, db).experience_yes_no("Do you have exposure to ROS, motion planning, or robotic "
                                                  "systems") == "No"


# ---------------------------------------------------------------- LLM reasoning: validation
def test_reasoned_answer_must_be_an_option_and_cite_real_facts(pa, db):
    q = Question("What best describes your current situation? *", "combobox",
                 ["Current student", "Employed full-time", "Not currently in school"], True)
    r = resolver(pa, db, StubLLM(lambda p: {"decision": "answer", "answer": "Student (current)",
                                            "fact_ids": [fid(pa, "education.current")]}))
    assert r.reason(q, job())[0] is None  # not one of the options
    r = resolver(pa, db, StubLLM(lambda p: {"decision": "answer", "answer": "Current student", "fact_ids": ["F999"]}))
    assert r.reason(q, job())[0] is None  # cites a fact that does not exist
    r = resolver(pa, db, StubLLM(lambda p: {"decision": "answer", "answer": "Current student", "fact_ids": []}))
    assert r.reason(q, job())[0] is None  # no support
    r = resolver(pa, db, StubLLM(lambda p: {"decision": "answer", "answer": "Current student",
                                            "fact_ids": [fid(pa, "education.current")]}))
    ans, _ = r.reason(q, job())
    assert ans.value == "Current student" and ans.source == "llm"


def test_reasoning_prompt_carries_the_context(pa, db):
    llm = StubLLM()
    q = Question("Can you work out of McLean, VA for the duration of the internship? *", "combobox",
                 ["Yes", "No"], True, context=["Location *", "Phone *"])
    resolver(pa, db, llm).reason(q, job(desc="This internship is on-site in McLean, VA."))
    prompt = llm.calls[0][1]
    for part in ("<candidate>", "McLean, VA", "<options>", "<nearby_fields>", "Employer: Acme Robotics",
                 "Willing to relocate"):
        assert part in prompt
    assert llm.calls[0][0] == "resolve"


def test_invented_numbers_and_credentials_are_refused(pa, db):
    years = Question("How many years of professional experience do you have?", "text", [], True)
    r = resolver(pa, db, StubLLM(lambda p: {"decision": "answer", "answer": "3 years",
                                            "fact_ids": [fid(pa, "experience")]}))
    assert r.reason(years, job())[0] is None
    cert = Question("Do you have an active Security+ certification? *", "select", ["Yes", "No"], True)
    r = resolver(pa, db, StubLLM(lambda p: {"decision": "answer", "answer": "Yes",
                                            "fact_ids": [fid(pa, "credentials.certifications")]}))
    assert r.reason(cert, job())[0] is None
    r = resolver(pa, db, StubLLM(lambda p: {"decision": "answer", "answer": "No",
                                            "fact_ids": [fid(pa, "credentials.certifications")]}))
    assert r.reason(cert, job())[0].value == "No"


@pytest.mark.parametrize("label", [
    "Are you able to obtain a security clearance? *",
    "High School Name ✱",
    "Are you available for the entire duration of the internship? (June 1st to August 31st) ✱",
    "Were you referred by a CTG employee? If so, please provide their name below. *",
    "What is your salary expectation for this role. *",
    "Do you have any relatives employed by Acme? *",
    "Arbitration Acknowledgment:",
])
def test_questions_the_model_never_answers(pa, db, label):
    llm = StubLLM(lambda p: {"decision": "answer", "answer": "Yes", "fact_ids": ["F1"]})
    ans, why = resolver(pa, db, llm).reason(Question(label, "text", [], True), job())
    assert ans is None and not llm.calls


def test_reasoned_answers_are_cached_and_reused(pa, db):
    llm = StubLLM(lambda p: {"decision": "answer", "answer": "Sophomore",
                             "fact_ids": [fid(pa, "education.standing")]})
    r = resolver(pa, db, llm)
    q = Question("What is your current year in school? *", "select", ["Freshman", "Sophomore", "Junior", "Senior"],
                 True)
    assert r.reason(q, job())[0].value == "Sophomore"
    assert r.reason(q, job(company="Other Co"))[0].value == "Sophomore"  # a fact about you: reused anywhere
    assert len(llm.calls) == 1
    # Questions about an employer relationship are cached per employer.
    llm2 = StubLLM(lambda p: {"decision": "answer", "answer": "No", "fact_ids": [fid(pa, "experience.current")]})
    r2 = resolver(pa, db, llm2)
    emp = Question("Have you worked for this employer before? *", "select",
                   ["Yes", "No"], True)
    assert r2.reason(emp, job())[0].value == "No"
    assert r2.reason(emp, job())[0].value == "No"
    assert r2.reason(emp, job(company="Other Co"))[0].value == "No"
    assert len(llm2.calls) == 2


def test_written_answers_reject_invented_numbers(pa, db):
    llm = StubLLM(lambda p: "I improved test throughput by 40% at Example Firmware Co.")
    ra = ResponseAgent(pa, db, llm)
    # The model's invented number is never typed: the answer falls back to the verified facts, or to nothing.
    assert "40%" not in (ra.answer_open("Describe a challenging technical project.", job()) or "")
    assert numbers_grounded("parsed 200,000 records", pa.facts.block())
    assert not numbers_grounded("parsed 900,000 records", pa.facts.block())


def test_essay_limits_come_from_the_question():
    assert _limits("In your own words, what do you want out of the program? (150 words max) *", None) == (150, None,
                                                                                                         False)
    assert _limits("Please provide 2-3 bullet points showcasing exceptional ability.", 500) == (150, 500, True)


# ---------------------------------------------------------------- verified memory
def test_one_topic_categories_reuse_across_wordings(pa, db):
    db.kb_put("What are your salary expectations? (Hourly rate)", "Open to the posted range", category="compensation")
    r = resolver(pa, db)
    hit = r.memory(Question("Desired Total Compensation? *", "text"), "Other Co")
    assert hit and hit[0].value == "Open to the posted range"


def test_employer_scoped_answers_stay_with_their_employer(pa, db):
    assert scope_for("legal_attestation", "Acme") == "company:acme"
    assert scope_for("privacy_ack", "Acme") == "company:acme"  # each employer's notice is its own document
    assert scope_for("relatives", "Acme", "No") == "general"
    assert scope_for("relatives", "Acme", "Yes, my aunt") == "company:acme"
    assert scope_for("other", "Acme Defense", question="Acme Defense provides technology to the military...") \
        == "company:acme defense"
    db.kb_put("Arbitration Acknowledgment:", "I Acknowledge/Accept this Statement", category="legal_attestation",
              scope="company:acme", reusable=False)
    r = resolver(pa, db)
    assert r.memory(Question("Arbitration Acknowledgment:", "radio"), "Acme")
    assert r.memory(Question("Arbitration Acknowledgment:", "radio"), "Other Co") is None


def test_consent_to_a_background_check_never_answers_criminal_history(pa, db):
    db.kb_put("Are you willing to undergo a background check?", "Yes", category="background")
    r = resolver(pa, db)
    assert r.memory(Question("Have you ever been convicted of a felony? *", "radio", ["Yes", "No"]), "Acme") is None
    assert r.memory(Question("Would you consent to a background screening? *", "radio", ["Yes", "No"]), "Acme")


def test_a_yes_no_answer_never_answers_an_open_question(pa, db):
    db.kb_put("What languages do you speak?", "English", category="languages")
    r = resolver(pa, db)
    assert r.memory(Question("Are you fluent in Spanish? *", "text"), "Acme") is None
    assert r.memory(Question("Language Skill(s) ✱", "text"), "Acme")[0].value == "English"


def test_legacy_answers_match_only_their_exact_question(pa, db):
    db._exec("INSERT INTO kb_answers (qkey, question, answer, source) VALUES ('x', 'Do you consent to AI notetakers "
             "during interviews?', 'Yes, I consent', 'user')")
    r = resolver(pa, db)
    assert r.memory(Question("Job Applicant Data Privacy Notice *", "combobox"), "Acme") is None


def test_offer_deadline_answers_expire(pa, db):
    db.kb_put("Do you have any upcoming offer deadlines?", "No", category="offers")
    r = resolver(pa, db)
    assert r.memory(Question("Do you have any, or anticipate any upcoming offer deadlines? ✱", "radio",
                             ["Yes", "No"]), "Acme")
    old = (datetime.now(timezone.utc) - timedelta(days=45)).isoformat()
    db._exec("UPDATE kb_answers SET verified_at = :t", {"t": old})
    assert r.memory(Question("Do you have any upcoming offer deadlines?", "radio", ["Yes", "No"]), "Acme") is None


def test_answering_once_resolves_equivalent_questions_on_other_applications(pa, db):
    jobs = [job(company=c) for c in ("Alpha", "Beta", "Gamma")]
    qs = []
    for j, text in zip(jobs, ("What is your salary expectation for this role. *",
                              "What are your salary expectations? (Hourly rate) ✱",
                              "Desired Total Compensation? *"), strict=True):
        j.status = JobStatus.NEEDS_INPUT
        db.save_job(j)
        qs.append(db.add_question(PendingQuestion(job_id=j.id, question=text, field_type="text", reason="sensitive")))
    touched = resolver(pa, db).remember(qs[0].id, "Open to the posted range", "Alpha", qs[0].question, "text", [])
    assert set(touched) == {j.id for j in jobs}
    assert all(db.open_question_count(j.id) == 0 for j in jobs)
    row = next(r for r in db.kb_all() if r["category"] == "compensation")
    assert row["scope"] == "general" and row["verified_at"]


def test_questionnaire_merges_the_same_question_across_applications(pa, db):
    from internpilot.dashboard.queries import questionnaire

    for c, text in (("Alpha", "Do you have any relatives employed by Alpha? *"),
                    ("Beta", "Do you have any family members working at Beta?"),
                    ("Gamma", "Arbitration Acknowledgment:")):
        j = job(company=c)
        j.status = JobStatus.NEEDS_INPUT
        db.save_job(j)
        db.add_question(PendingQuestion(job_id=j.id, question=text, field_type="text", reason="sensitive"))
    groups = questionnaire(db, resolver(pa, db))
    rel = next(g for g in groups if g["category"] == "relatives")
    assert rel["count"] == 2 and set(rel["companies"]) == {"Alpha", "Beta"}
    assert any(g["category"] == "legal_attestation" and g["count"] == 1 for g in groups)


# ---------------------------------------------------------------- categories
@pytest.mark.parametrize("label,cat", [
    ("If Acme didn't exist, what kind of company or work would you be most excited about?", "motivation"),
    ("Why do you want to join our company?", "motivation"),
    ("Current company ✱", "employment_history"),
    ("Language Skill(s) (Check all that apply) ✱", "languages"),
    ("Job Applicant Data Privacy Notice *", "privacy_ack"),
    ("Desired Total Compensation? *", "compensation"),
    ("Are you willing to undergo a background check?", "background"),
    ("Have you ever been convicted of a felony?", "criminal"),
])
def test_categories(label, cat):
    assert categorize(label) == cat


# ---------------------------------------------------------------- metrics
def test_autonomy_metrics(db):
    from internpilot.dashboard.queries import autonomy

    def log(batch):
        db.log_questions([{"job_id": job_id, "application_id": app_id, "company": job_id, "question": q,
                           "qkey": q.lower(), "field_type": "text", "required": 1, "category": "other",
                           "stage": stage, "outcome": "filled", "detail": ""} for app_id, job_id, stage, q in batch])

    log([(1, "a", "profile", "First name"), (1, "a", "llm", "Current company"), (1, "a", "human", "Salary?"),
         (2, "b", "memory", "Salary?"), (3, "c", "human", "Pronouns"), (4, "d", "human", "Pronouns"),
         (4, "d", "blank", "SAT score")])
    m = autonomy(db)
    assert m["questions_total"] == 7
    assert m["resolved"] == {"deterministic": 1, "memory": 1, "rag": 0, "llm": 1}
    assert m["needed_human"] == 3 and m["left_blank_optional"] == 1
    assert m["repeated_should_have_remembered"] == 0  # never answered, so nothing to remember yet
    assert m["asked_on_several_applications"] == 1  # "Pronouns": one questionnaire item
    assert m["top_escalations"][0]["question"] == "Pronouns"
    db.kb_put("Pronouns", "he/him", category="eeo")
    log([(5, "e", "human", "Pronouns")])  # asked again after you answered: a memory failure
    assert autonomy(db)["repeated_should_have_remembered"] == 1


# ---------------------------------------------------------------- matching
def test_preferred_qualifications_are_not_requirements():
    text = ("We build autonomy with computer vision and networking.\nREQUIRED QUALIFICATIONS\nPursuing a BS in EE.\n"
            "PREFERRED QUALIFICATIONS\nExperience with Go, C++ and Python.\nPX4 a plus.")
    req, pref = split_requirements(text)
    assert "computer vision" not in req and "Pursuing a BS" in req
    assert "Python" in pref and "PX4" in pref


def test_broad_technical_matching(settings, db):
    pa = ProfileAgent(CandidateProfile.load(EXAMPLE_PROFILE), db)
    m = MatchingAgent(settings, db, pa, None)
    body = ("Requirements: pursuing a BS in a technical field. Preferred: Kubernetes, Go, Rust, Spark, LangChain. "
            "Summer 2027 internship in Austin, TX.")
    swe = m.score(Job(source="t", company="A", title="Software Engineering Intern (Summer 2027)", location="Austin, TX",
                      description=body * 3), use_llm=False)
    mech = m.score(Job(source="t", company="A", title="Mechanical Engineering Intern (Summer 2027)",
                       location="Austin, TX", description=body * 3), use_llm=False)
    analyst = m.score(Job(source="t", company="A", title="Portfolio Analyst Intern - Summer 2027",
                          location="Austin, TX", description=body * 3), use_llm=False)
    assert swe.score >= settings.matching.review_threshold and not swe.rejected
    assert "not on resume" not in " ".join(swe.reasons)  # missing preferred skills are not held against you
    assert mech.score < settings.matching.review_threshold and not mech.rejected
    assert analyst.score < settings.matching.review_threshold


# ---------------------------------------------------------------- silent wrong fills found in real dry runs
@pytest.mark.parametrize("label,expected", [
    ("When did you begin your current degree program? Please answer in MM/YYYY format (e.g. 08/2022)", "08/2026"),
    ("When do you expect to complete your current degree program? Please answer in MM/YYYY format (e.g. 08/2022)",
     "05/2029"),
])
def test_degree_program_dates_are_dates_not_the_degree(pa, label, expected):
    assert pa.answer(label, "text", use_kb=False).value == expected


def test_a_values_essay_never_gets_the_phone_number(pa, db):
    label = ("Our mission is to protect people with intelligent systems, and our values center on doing what honor "
             "dictates, leading as a servant, and pursuing excellence. Which of these resonates most with you, and "
             "how has it shown up in your own work, studies, or life experiences?")
    assert pa.answer(label, "textarea", use_kb=False) is None
    assert pa.answer("Mobile phone *", "tel", use_kb=False).value == pa.p.personal.phone


def test_hiring_accommodation_is_never_a_location_question(pa, db):
    label = ("Will you require a reasonable accommodation to complete the hiring process which may include technical "
             "testing, virtual and in-person style interviews?")
    assert pa.answer(label, "radio", use_kb=False) is None
    llm = StubLLM(lambda p: {"decision": "answer", "answer": "No", "fact_ids": ["F1"]})
    ans, pend, last = decide(pa, db, {"label": label, "kind": "radio", "options": ["Yes", "No"], "required": False},
                             llm=llm)
    assert ans is None and pend is None and last["stage"] == "blank"
    ans, pend, _ = decide(pa, db, {"label": label, "kind": "radio", "options": ["Yes", "No"]}, llm=llm)
    assert ans is None and pend.reason == "sensitive" and not llm.calls


def test_a_bare_yes_does_not_pick_between_qualified_yes_options(pa, db):
    from internpilot.agents.profile import Answer, choose_option

    opts = ["Yes, I already live in or near New York City",
            "Yes, I will arrange my own relocation to New York City for the full internship",
            "No, I am unable to work on-site in New York City"]
    assert choose_option(opts, Answer("Yes", "profile", ["Yes", "Y"])) is None
    assert choose_option(["Yes", "No"], Answer("Yes", "profile")) == "Yes"
    assert choose_option(["Yes, I am", "No"], Answer("Yes", "profile")) == "Yes, I am"
    # The repair step then reasons over the options with the facts (lives elsewhere, willing to relocate).
    q = Question("This program is based in New York City and relocation assistance will not be offered. Are you "
                 "able to work on-site in New York City this summer? *", "combobox", opts, True)
    llm = StubLLM(lambda p: {"decision": "answer", "answer": opts[1],
                             "fact_ids": [fid(pa, "contact.location"), fid(pa, "location.relocation")]})
    ans, why = resolver(pa, db, llm).reason(q, job())
    assert ans is not None, why
    assert ans.value == opts[1]


def test_a_signature_date_may_be_today(pa, db):
    from datetime import date

    today = f"{date.today():%m/%d/%Y}"
    llm = StubLLM(lambda p: {"decision": "answer", "answer": today, "fact_ids": [fid(pa, "identity.name")]})
    q = Question("Date", "text", [], True, context=["Electronic signature *", "I certify the above is true"])
    bad = StubLLM(lambda p: {"decision": "answer", "answer": "01/02/2026", "fact_ids": [fid(pa, "identity.name")]})
    assert resolver(pa, db, bad).reason(q, job())[0] is None  # any other date is an invented number
    assert resolver(pa, db, llm).reason(q, job())[0].value == today


def test_pending_disclosure_captures_lazy_choices_without_guessing(pa, db):
    async def choices():
        return ["Yes", "No"]

    llm = StubLLM(lambda _: pytest.fail("Disclosure must not ask the model"))
    ff = FormFiller(pa, ResponseAgent(pa, db, llm), "resume.pdf")
    for label in ["Are you employed by a client, partner, or competitor?", "Conflict of interest",
                  "Applicant data privacy notice"]:
        a, p = asyncio.run(ff.decide({"kind": "combobox", "label": label, "required": True}, job(), [], choices))
        assert not a and p.options == ["Yes", "No"] and p.reason in {"sensitive", "attestation"}


def test_reuse_scopes_identical_questions_before_closing_them(pa, db):
    r = resolver(pa, db)
    label = "Job applicant data privacy notice"
    ids = []
    for company, title in [("Example", "A"), ("Example", "B"), ("Different", "C"), ("Example", "D")]:
        j = job(company, title)
        j.status = JobStatus.NEEDS_INPUT
        db.save_job(j)
        opts = ["Agree"] if title != "D" else ["Decline"]
        ids.append(db.add_question(PendingQuestion(job_id=j.id, question=label, field_type="combobox",
                                                   options=opts, reason="attestation")).id)
    assert len(r.remember(ids[0], "Agree", "Example", label, "combobox", ["Agree"])) == 2
    assert {q.id for q in db.list_questions()} == set(ids[2:])
    assert r.memory(Question(label, "combobox", ["Agree"]), "Different") is None


def test_project_evidence_is_copied_without_model_and_links_require_review(pa, db):
    from internpilot.agents.evidence import project_response
    from internpilot.agents.profile import Project

    pa.p.projects = [Project(name=n, bullets=[f"Built {n} software for testing."], url=f"https://github.com/sample/{n}")
                     for n in ("Alpha", "Beta")]
    pa = ProfileAgent(pa.p, db)
    label = "Please provide 2-3 bullet points showcasing exceptional ability."
    def outage(_):
        raise LLMUnavailable("provider outage")
    # Without a model the bullets are composed from the project records themselves, labelled as written by AI.
    a, p, _ = decide(pa, db, {"label": label, "kind": "textarea"}, llm=StubLLM(outage))
    assert not p and a.source == "llm" and "Built Alpha" in a.value and "Built Beta" in a.value
    label = "Do you have at least 2 examples of past software development projects in a Git repository?"
    assert project_response(pa, label) is None
    assert project_response(pa, label, preview=True).count("https://github.com/") == 2
    assert project_response(pa, "Please list 2 bullet points demonstrating technical achievements and your SSN") is None


def test_retry_refreshes_choices_in_existing_question(db):
    q = PendingQuestion(job_id="example", question="Select a schedule", field_type="combobox")
    first = db.add_question(q)
    q.options = ["Spring", "Summer"]
    assert db.add_question(q).id == first.id
    assert [r.options for r in db.list_questions()] == [q.options]


def test_clock_is_used_only_when_today_is_explicit_or_next_to_signature(pa, db):
    from datetime import date

    for label, ctx in [("Today's date *", []), ("Date", ["Signature *"])]:
        ans, pending, _ = decide(pa, db, {"label": label}, context=ctx)
        assert pending is None and ans.source == "rule" and ans.value == date.today().strftime("%m/%d/%Y")
    assert decide(pa, db, {"label": "Date"}, context=["Employment"])[0] is None
    q = Question("Date", "text")
    db.kb_put("Date", date.today().isoformat(), scope=scope_for("other", "Example", question="Date"))
    assert resolver(pa, db).memory(q, "Example")
    assert resolver(pa, db).memory(q, "Other") is None
