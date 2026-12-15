"""My Profile: encrypted private sections, self-identification policies, resume versions and reading, saved
answers, completeness, export and delete. All data is synthetic."""
from __future__ import annotations

import io
import zipfile
from pathlib import Path

import yaml
from conftest import dashboard_client

from internpilot import completeness, private_store
from internpilot.agents.profile import DECLINE, CandidateProfile
from internpilot.agents.resolver import Question
from internpilot.llm import FakeLLM
from internpilot.pdfutil import write_minimal_pdf
from internpilot.resumes import (
    ResumeExtract,
    XEducation,
    XExperience,
    XLink,
    XPersonal,
    XProject,
    XSkillGroup,
    proposals,
)


# ------------------------------------------------------------------ private sections
def test_work_authorization_and_self_id_are_stored_encrypted(container):
    c, api = container, dashboard_client(container)
    wa = {"authorized_us": True, "us_citizen": True, "needs_sponsorship": False, "needs_sponsorship_future": False,
          "over_18": True, "has_clearance": False, "willing_to_relocate": True}
    assert api.put("/api/profile/work_authorization", json={"value": wa}).status_code == 200
    sid = {"gender": {"value": "Nonbinary", "policy": "answer"}, "veteran": {"policy": "decline"},
           "disability": {"policy": "ask"}}
    r = api.put("/api/profile/self_id", json={"value": sid})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["self_id"]["gender"] == {"value": "Nonbinary", "policy": "answer"}
    assert "eeo" not in body["profile"]

    raw = yaml.safe_load(Path(c.settings.profile_path).read_text())
    assert "work_authorization" not in raw and "eeo" not in raw  # moved out of the plain-text file
    blob = (Path(c.settings.profile_path).parent / private_store.FILE).read_bytes()
    assert b"Nonbinary" not in blob and b"authorized_us" not in blob  # encrypted at rest

    p = c.profile
    assert p.p.work_authorization.authorized_us is True and p.p.work_authorization.needs_sponsorship_future is False
    assert p.answer("Gender", "select").value == "Nonbinary"                      # policy: answer
    assert p.answer("Are you a protected veteran?", "select").value == DECLINE[0]  # policy: decline
    assert p.answer("Do you have a disability?", "select") is None                # policy: ask -> the person
    assert p.answer("Race / ethnicity", "select").value == DECLINE[0]             # not provided -> declined
    # Never in what a model sees by default: no self-identification, and work authorization only on request.
    block = p.facts.block()
    assert "Nonbinary" not in block and "sponsorship" not in block.lower()
    assert "sponsorship" in p.facts.block(sensitive=True).lower()

    bad = api.put("/api/profile/self_id", json={"value": {"gender": {"policy": "answer"}}})
    assert bad.status_code == 422  # "answer" needs a value


def test_unknown_work_authorization_is_never_assumed(tmp_path):
    (tmp_path / "profile.yaml").write_text(yaml.safe_dump({"personal": {"first_name": "Sam", "last_name": "Lee",
                                                                         "email": "sam@example.edu"}}))
    p = CandidateProfile.load(tmp_path / "profile.yaml")
    wa = p.work_authorization
    assert wa.authorized_us is None and wa.needs_sponsorship is None and wa.has_clearance is None
    from internpilot.agents.profile import ProfileAgent

    pa = ProfileAgent(p)
    assert pa.answer("Are you legally authorized to work in the United States?", "radio") is None
    assert pa.answer("Will you now or in the future require sponsorship?", "radio") is None
    assert pa.answer("Are you a protected veteran?", "select").value == DECLINE[0]  # declined, not "No"


def test_migration_moves_plain_text_sections_into_the_encrypted_store(settings):
    path = Path(settings.profile_path)
    before = yaml.safe_load(path.read_text())
    assert before.get("work_authorization") and before.get("eeo")
    assert private_store.migrate(path)
    after = yaml.safe_load(path.read_text())
    assert "work_authorization" not in after and "eeo" not in after
    loaded = CandidateProfile.load(path)
    assert loaded.work_authorization.us_citizen == before["work_authorization"]["us_citizen"]
    assert loaded.eeo.gender == before["eeo"]["gender"]  # entered for applications earlier: kept as "answer"
    assert not private_store.migrate(path)  # idempotent


# ------------------------------------------------------------------ resumes
class ResumeLLM(FakeLLM):
    def __init__(self, extract: ResumeExtract):
        super().__init__()
        self.extract = extract

    def structured(self, purpose, prompt, schema, effort=None, max_tokens=4000):
        if purpose == "resume_extract":
            self.calls.append((purpose, prompt))
            return self.extract
        return super().structured(purpose, prompt, schema, effort, max_tokens)


def _two_school_extract() -> ResumeExtract:
    return ResumeExtract(
        personal=XPersonal(first_name="Alex", last_name="Rivera", email="alex.rivera@example.edu"),
        education=[XEducation(school="Example Institute of Technology", degree="B.S.", major="Computer Engineering",
                              end="May 2029", expected=True),
                   XEducation(school="Example State University", degree="B.S.", major="Computer Science",
                              end="May 2025", gpa="3.90", gpa_scale="4.0")],
        experience=[XExperience(title="Software Intern", company="Example Labs", start="May 2025", end="Aug 2025",
                                bullets=["Built a test harness."])],
        skills=[XSkillGroup(category="Languages", items=["Python", "C"])],
    )


def test_resume_versions_review_and_apply_keep_schools_separate(container, tmp_path):
    c = container
    c.llm = ResumeLLM(_two_school_extract())
    api = dashboard_client(c)
    first = api.get("/api/profile").json()["resumes"]
    assert len(first) == 1 and first[0]["active"]  # the existing resume became version 1

    new = tmp_path / "new.pdf"
    write_minimal_pdf(new, "Alex Rivera alex.rivera@example.edu Example Institute of Technology")
    r = api.post("/api/profile/resume", files={"file": ("Alex Resume.pdf", new.read_bytes(), "application/pdf")})
    assert r.status_code == 200, r.text
    rid = r.json()["uploaded"]
    assert Path(c.settings.application.resume_path).read_bytes() == new.read_bytes()  # what applications attach
    assert api.get("/api/profile/resume?download=true").headers["content-disposition"].startswith("attachment")

    # The current school has no GPA yet; the resume prints one only for the previous school.
    edu = c.profile.p.model_dump(mode="json")["education"]
    edu[0].update(school="Example Institute of Technology", gpa=None, gpa_status="not_established", current=True)
    assert api.put("/api/profile/education", json={"value": edu}).status_code == 200

    review = api.post(f"/api/profile/resumes/{rid}/review").json()
    assert review["model"] and review["sections"]["education"]["changed"]
    proposed = {e["school"]: e for e in review["sections"]["education"]["proposed"]}
    cur = proposed["Example Institute of Technology"]
    assert not cur.get("gpa") and cur["gpa_status"] == "not_established"  # never the other school's GPA
    assert proposed["Example State University"]["gpa"] == "3.90"
    assert "work_authorization" not in review["sections"]  # a resume can't say these

    r = api.post(f"/api/profile/resumes/{rid}/apply", json={"sections": ["education", "skills"]})
    assert r.status_code == 200, r.text
    gpas = {e.school: e.gpa for e in c.profile.p.education}
    assert gpas["Example Institute of Technology"] is None and gpas["Example State University"] == "3.90"
    assert c.profile.p.skills == {"languages": ["Python", "C"]}

    # Switching back to version 1 changes the attached file; the active version can't be deleted.
    v1 = first[0]["id"]
    assert api.post(f"/api/profile/resumes/{v1}/activate").status_code == 200
    assert Path(c.settings.application.resume_path).read_bytes() != new.read_bytes()
    assert api.delete(f"/api/profile/resumes/{v1}").status_code == 409
    assert api.delete(f"/api/profile/resumes/{rid}").status_code == 200


def test_proposals_keep_what_a_resume_cannot_know():
    prof = {"projects": [{"name": "Repo tool", "source": "github.com/example/tool", "bullets": ["x"]}],
            "experience": [{"title": "Software Intern", "company": "Example Labs", "employment_type": "internship"}]}
    out = proposals(_two_school_extract().model_dump(mode="json"), prof)
    assert any(p["name"] == "Repo tool" for p in out["projects"]["proposed"])  # GitHub-sourced project kept
    assert out["experience"]["proposed"][0]["employment_type"] == "internship"


# ------------------------------------------------------------------ saved answers
def test_saved_answers_can_be_scoped_disabled_and_deleted(container):
    c, api = container, dashboard_client(container)
    r = api.put("/api/answers", json={"question": "How did you hear about this opportunity?",
                                      "answer": "University career fair"})
    assert r.status_code == 200
    key = r.json()["key"]
    resolver = c.application.resolver
    q = Question("How did you hear about this opportunity?", "text", [])
    assert resolver.memory(q, "Example Co") is not None

    api.put("/api/answers", json={"question": "Why do you want to work here?", "answer": "Your robotics team",
                                  "company": "Example Robotics"})
    rows = {a["question"]: a for a in api.get("/api/answers").json()}
    scoped = rows["Why do you want to work here?"]
    assert scoped["scope"] == "company:example robotics" and scoped["company"]
    assert resolver.memory(Question("Why do you want to work here?", "text", []), "Other Co") is None

    assert api.post(f"/api/answers/enabled?key={key}", json={"enabled": False}).status_code == 200
    assert resolver.memory(q, "Example Co") is None  # switched off: never used
    assert api.delete(f"/api/answers?key={key}").status_code == 200
    assert api.delete(f"/api/answers?key={key}").status_code == 404


def test_sensitive_saved_answers_never_reach_a_prompt(container):
    c = container
    c.db.kb_put("Are you a U.S. person under export control rules?", "Yes", category="work_auth")
    row = next(r for r in c.db.kb_all() if r["category"] == "work_auth")
    assert row["sensitive"] == 1
    block, _ = c.application.resolver._verified_block(
        Question("Are you a US person for ITAR purposes?", "radio", ["Yes", "No"]), "Example Co")
    assert "export control" not in block


# ------------------------------------------------------------------ completeness, export, delete
def test_completeness_lists_what_applications_need_and_ignores_declined_disclosures(tmp_path):
    p = CandidateProfile()
    out = completeness.check(p, resume=False, self_id={})
    ids = {i["id"] for i in out["missing_required"]}
    assert {"resume", "name", "email", "authorized", "sponsorship_now"} <= ids and not out["ready"]
    declined = completeness.check(p, resume=False, self_id={k: {"value": None, "policy": "decline"}
                                                            for k in private_store.SELF_ID_ITEMS})
    assert declined["score"] == out["score"]  # declining voluntary questions never costs anything


def test_export_and_delete(container):
    c, api = container, dashboard_client(container)
    api.put("/api/answers", json={"question": "Preferred pronouns for interviews?", "answer": "they/them"})
    z = zipfile.ZipFile(io.BytesIO(api.get("/api/profile/export").content))
    names = set(z.namelist())
    assert {"profile.yaml", "saved_answers.json", "private.json"} <= names
    assert any(n.startswith("resumes/") for n in names)

    assert api.post("/api/profile/delete", json={"confirm": "yes"}).status_code == 400
    r = api.post("/api/profile/delete", json={"confirm": "DELETE MY PROFILE"})
    assert r.status_code == 200 and r.json()["deleted"]["saved_answers"] >= 1
    assert not Path(c.settings.profile_path).exists() and not Path(c.settings.application.resume_path).exists()
    view = api.get("/api/profile").json()
    assert view["completeness"]["ready"] is False and view["profile"]["education"] == []
    # With no resume or name the agent can't apply: the batch is refused with what's missing.
    r = api.post("/api/apply", json={"ids": [j.id for j in c.db.list_jobs(limit=5)]})
    assert r.status_code in (200, 409)
    if r.status_code == 409:
        assert {i["id"] for i in r.json()["profile_missing"]} >= {"resume"}


def test_career_preferences_drive_matching_targets(container):
    c, api = container, dashboard_client(container)
    prefs = c.profile.p.preferences.model_dump(mode="json")
    prefs.update(locations=["Atlanta"], excluded_companies=["Example Excluded"], roles=["embedded", "swe"],
                 target_terms=["Fall 2027"])
    assert api.put("/api/profile/preferences", json={"value": prefs}).status_code == 200
    t = c.settings.targets
    assert t.preferred_locations == ["Atlanta"] and "Example Excluded" in t.excluded_companies
    assert t.interests == ["embedded", "swe"] and t.terms == ["fall"] and t.target_year == 2027


def test_a_profile_edit_answers_waiting_questions_it_now_covers(container):
    from internpilot.models import JobStatus, PendingQuestion

    container.supervisor.run_cycle(apply=False)  # discover and score the simulated postings, no applying
    c, api = container, dashboard_client(container)
    a, b = [j["id"] for j in api.get("/api/explorer").json()["items"][:2]]
    for jid in (a, b):
        c.db._exec("UPDATE jobs SET status=:s WHERE id=:i", {"s": JobStatus.NEEDS_INPUT.value, "i": jid})
        c.db.add_question(PendingQuestion(job_id=jid, question="What is your current security clearance status?",
                                          field_type="select", options=["Active", "Inactive", "None"]))
    c.db.add_question(PendingQuestion(job_id=b, question="I certify the above is true", field_type="checkbox",
                                      reason="attestation"))
    wa = api.get("/api/profile").json()["profile"]["work_authorization"] | {"has_clearance": False}
    r = api.put("/api/profile/work_authorization", json={"value": wa})
    assert r.status_code == 200, r.text
    assert c.db.get_job(a).status == JobStatus.QUEUED_AUTO        # its only question is answered: resumes
    assert c.db.get_job(b).status == JobStatus.NEEDS_INPUT        # the attestation stays the person's
    open_b = [q.question for q in c.db.list_questions("open") if q.job_id == b]
    assert open_b == ["I certify the above is true"]
    done = [q for q in c.db.list_questions("answered") if q.job_id == a]
    assert [q.answer for q in done] == ["None"]


def test_a_failed_or_partial_reading_never_proposes_emptying_a_section():
    profile = {"personal": {"first_name": "Sam", "email": "old@example.edu"},
               "experience": [{"title": "Intern", "company": "Example Labs", "bullets": ["Built a thing"]}],
               "projects": [{"name": "Robot", "tech": ["C"]}], "skills": {"languages": ["C"]}}
    only_contact = ResumeExtract(personal=XPersonal(email="new@example.edu")).model_dump()  # what the fallback reads
    out = proposals(only_contact, profile)
    assert [k for k, v in out.items() if v["changed"]] == ["personal"]
    assert out["experience"]["proposed"] == profile["experience"] and out["projects"]["proposed"] == profile["projects"]
    assert out["personal"]["proposed"]["first_name"] == "Sam"  # a field the reading lacked is kept
    # The model sees every field as required (empty when unknown), which keeps the output grammar small.
    s = ResumeExtract.model_json_schema()
    assert set(s["required"]) == set(s["properties"]) and "gpa" in s["$defs"]["XEducation"]["required"]


def test_the_same_fact_written_differently_is_not_a_change():
    profile = {
        "personal": {"first_name": "Sam", "last_name": "Lee", "links": {"github": "https://github.com/samlee"},
                     "address": {"city": "Springfield", "state": "Illinois", "state_abbr": "IL"}},
        "education": [{"school": "Example Institute of Technology", "degree": "Bachelor of Science",
                       "start": "Aug 2026", "gpa": None, "gpa_status": "not_established", "current": True}],
        "experience": [{"title": "Intern", "company": "Example Labs", "start": "May 2025", "end": "Aug 2025",
                        "bullets": ["Built a thing"]}],
        "projects": [{"name": "Robot", "tech": ["C", "I2C", "SSH"], "url": "https://github.com/samlee/robot",
                      "dates": "Oct-Nov 2026", "bullets": ["Drove motors"], "source": ""}],
    }
    x = ResumeExtract(
        personal=XPersonal(first_name="SAM", last_name="LEE", state="IL", city="Springfield",
                           links=[XLink(kind="github", url="github.com/samlee")]),
        education=[XEducation(school="Example Institute of Technology", degree="B.S.", start="August 2026")],
        experience=[XExperience(title="Intern", company="Example Labs", start="May", end="August 2025",
                                bullets=["Built a thing"])],
        projects=[XProject(name="Robot", tech=["C"], dates="October - November 2026", bullets=["Drove motors"])],
    ).model_dump()
    out = proposals(x, profile)
    assert [k for k, v in out.items() if v["changed"]] == [], {k: v["proposed"] for k, v in out.items() if v["changed"]}
    # A new position read as "May" to "August 2025" takes the year.
    x["experience"][0]["title"] = "Research Assistant"
    assert out and proposals(x, profile)["experience"]["proposed"][0]["start"] == "May 2025"


def test_year_in_school_is_a_class_year_not_the_school(tmp_path):
    from internpilot.agents.profile import ProfileAgent

    (tmp_path / "profile.yaml").write_text(yaml.safe_dump({"education": [
        {"school": "Example Institute of Technology", "degree": "B.S.", "major": "Computer Engineering",
         "grad_year": 2099, "current": True}]}))
    pa = ProfileAgent(CandidateProfile.load(tmp_path / "profile.yaml"))
    for q in ("Current year in school", "What is your class standing?", "Year of study"):
        a = pa.answer(q, "text")
        assert a is not None and "Institute" not in a.value, (q, a)
    assert pa.answer("Are you in good academic standing?", "text") is None  # never assumed
    assert pa.answer("Which school do you attend?", "text").value == "Example Institute of Technology"


def test_authorized_without_sponsorship_is_not_inverted(tmp_path):
    from internpilot.agents.profile import ProfileAgent

    def agent(wa):
        (tmp_path / "profile.yaml").write_text(yaml.safe_dump({"work_authorization": wa}))
        return ProfileAgent(CandidateProfile.load(tmp_path / "profile.yaml"))

    qs = ["Are you legally authorized to work in the US without sponsorship?",
          "Are you eligible to work in the United States without requiring visa sponsorship now or in the future?"]
    ok = agent({"authorized_us": True, "needs_sponsorship": False, "needs_sponsorship_future": False})
    needs = agent({"authorized_us": True, "needs_sponsorship": True, "needs_sponsorship_future": True})
    unknown = agent({})
    for q in qs:
        assert ok.answer(q, "select").value == "Yes", q
        assert needs.answer(q, "select").value == "No", q
        assert unknown.answer(q, "select") is None, q   # never assumed
    assert ok.answer("Will you now or in the future require sponsorship?", "select").value == "No"


def test_profile_lists_all_waiting_prompts_and_splits_incompatible_choices(container):
    from internpilot.models import Job, JobStatus, PendingQuestion

    db = container.db
    for i in range(24):
        job = Job(source="test", external_id=str(i), company="Example", title=f"Internship {i}",
                  status=JobStatus.NEEDS_INPUT)
        db.save_job(job)
        question = "Applicant privacy notice" if i < 3 else f"Application prompt number {i}"
        options = ["Accept", "Decline"] if i < 2 else ["Accept", "Read first"]
        db.add_question(PendingQuestion(job_id=job.id, question=question, field_type="combobox",
                                        options=options, reason="attestation"))
    api = dashboard_client(container)
    waiting = api.get("/api/profile").json()["completeness"]["recurring_questions"]
    assert len(waiting) == 23
    assert waiting[0]["applications"] == 2 and waiting[0]["sensitive"]
    assert waiting[0]["scope"] == "company:example"
    assert api.post(f"/api/questions/{waiting[0]['id']}", json={"answer": "Accept"}).is_success
    remaining = api.get("/api/profile").json()["completeness"]["recurring_questions"]
    assert len(remaining) == 22 and any(q["question"] == "Applicant privacy notice" for q in remaining)
