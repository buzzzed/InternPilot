"""Application reliability: realistic portal structures (shadow DOM, section headings, review steps), deterministic
answer rules, the stop reasons the dashboard shows, and the safe recovery path for older stopped applications.

All synthetic: the example profile and `sim_portal/scenarios.py`. No submission happens anywhere in this file."""
from datetime import timedelta

import httpx
import pytest
from conftest import dashboard_client

from internpilot.agents.profile import choose_option
from internpilot.agents.recovery_review import execute, plan
from internpilot.dashboard.stops import stop_reason
from internpilot.models import Application, AppStatus, Job, JobStatus, PendingQuestion, utcnow
from sim_portal.scenarios import scen_url

pytestmark = pytest.mark.timeout(120)


def scen_job(c, portal: str, jid: str, ats: str):
    base = c.settings.discovery.fixture_url.rsplit("/api", 1)[0]
    httpx.post(f"{base}/api/scen/register", json={"jid": jid, "portal": portal, "title": "Mechanical Engineering Intern",
                                                  "company": "Example Systems", "autofill": "Alex Rivera"})
    j = Job(source=f"{ats}:test", external_id=jid, company="Example Systems", title="Mechanical Engineering Intern",
            location="Columbus, OH", description="SolidWorks, MATLAB, Python.", apply_url=scen_url(base, portal, jid),
            ats=ats)
    c.db.save_job(j)
    return j, base


def form_state(base: str, jid: str) -> dict:
    return httpx.get(f"{base}/api/scen/state/{jid}").json()


# ------------------------------------------------------------------ portal structures
def test_smartrecruiters_fields_inside_shadow_roots_are_found_and_filled(container):
    """SmartRecruiters' apply page renders every input inside open shadow roots of custom elements. Before, the
    scan saw nothing and the job failed with "no application form found"."""
    c = container
    j, base = scen_job(c, "sr", "t-sr-shadow", "smartrecruiters")
    app = c.application.apply(j, submit=False)
    assert app.status in {AppStatus.DRY_RUN_OK, AppStatus.NEEDS_INPUT}, app.error
    assert "no application form" not in (app.error or "")
    s = form_state(base, "t-sr-shadow")
    st = s["state"]
    assert st["first_name"] == "Alex" and st["last_name"] == "Rivera"
    assert st["email"] == "alex.rivera@example.edu" and st["email2"] == "alex.rivera@example.edu"
    assert st["resume"] == "resume.pdf"
    assert s["submitted"] == []  # a dry run never sends
    # The privacy agreement is the person's; once they answer, the wizard runs to its review step (only Submit).
    for q in [q for q in c.db.list_questions("open") if q.job_id == j.id]:
        c.application.resolver.remember(q.id, "Yes", j.company, q.question, q.field_type, q.options)
    app = c.application.apply(c.db.get_job(j.id), submit=False)
    assert app.status == AppStatus.DRY_RUN_OK, app.error
    s = form_state(base, "t-sr-shadow")
    assert s["state"]["authorized"] == "Yes" and s["state"]["sponsor"] == "No"
    assert s["state"]["major_q"] == "Computer Engineering"
    assert s["submitted"] == []  # stopped at Submit


def test_greenhouse_employment_block_is_filled_from_the_profile(container):
    """"Company name" and "Title" under an Employment heading are the résumé's experience entry, not questions."""
    c = container
    j, base = scen_job(c, "gh", "t-gh-emp", "greenhouse")
    c.application.apply(j, submit=False)
    st = form_state(base, "t-gh-emp")["state"]
    assert st["emp_company"] == "Example Firmware Co" and st["emp_title"] == "Software Engineering Intern"
    asked = [q.question for q in c.db.list_questions("open") if q.job_id == j.id]
    assert not any(q.lower().startswith(("company name", "title")) for q in asked), asked
    assert form_state(base, "t-gh-emp")["submitted"] == []


# ------------------------------------------------------------------ deterministic answer rules
def test_enrollment_during_the_internship_follows_the_graduation_date(profile_agent):
    pa = profile_agent
    pa.p.preferences.target_terms = ["Summer 2027"]
    grad = next((e for e in pa.p.education if e.current), pa.p.education[0])
    q = "Will you be enrolled in a university at the time of this internship?"
    grad.grad_year, grad.grad_month = 2028, "May"
    a = pa.answer(q, "radio")
    assert a is not None and a.value == "Yes"
    grad.grad_year, grad.grad_month = 2027, "December"  # a December graduate is still enrolled in the summer
    a = pa.answer(q, "radio")
    assert a is not None and a.value == "Yes"
    grad.grad_year, grad.grad_month = 2027, "May"       # graduates before a summer 2027 internship: not settled
    assert pa.answer(q, "radio") is None


@pytest.mark.parametrize("option", ["I do not want to answer", "I don't wish to answer", "Decline To Self Identify",
                                    "Prefer not to disclose"])
def test_declining_an_unprovided_eeo_question_picks_the_decline_option(profile_agent, option):
    opts = ["Yes, I have a disability (or previously had a disability)",
            "No, I do not have a disability and have not had one in the past", option]
    profile_agent.p.eeo.disability = None
    profile_agent.p.eeo.ask = []
    assert choose_option(opts, profile_agent.answer("Disability Status", "select")) == option


def test_a_masters_student_is_never_filled_in_as_a_bachelors(profile_agent):
    opts = ["High School Diploma", "Associate's Degree", "Bachelor's Degree", "Master's Degree", "Doctorate", "Other"]
    cur = profile_agent.current_edu
    for degree, want in [("Master of Science", "Master's Degree"), ("B.S. in ME", "Bachelor's Degree"),
                         ("Ph.D.", "Doctorate")]:
        cur.degree = degree
        assert choose_option(opts, profile_agent.answer("Degree", "combobox", section="education")) == want


def test_an_employment_block_without_experience_is_asked_not_guessed(profile_agent):
    profile_agent.p.experience = []
    for label in ["Start date month", "Start date year", "Company name", "Title"]:
        assert profile_agent.answer(label, "select", section="employment") is None, label


def test_a_decline_fits_a_dropdown_whose_options_load_when_opened(container):
    from internpilot.agents.resolver import Question
    res = container.application.resolver
    ans = container.profile.answer("Are you Hispanic/Latino?", "combobox")
    assert ans is not None and res.plausible(Question("Are you Hispanic/Latino?", "combobox", [], False), ans)
    assert not res.plausible(Question("Are you Hispanic/Latino?", "text", [], False), ans)


# ------------------------------------------------------------------ stop reasons
def test_stop_reasons_say_why_what_is_needed_and_what_happens_next():
    for status in ["needs_input", "needs_login", "needs_human", "submit_uncertain", "retry_scheduled", "failed",
                   "expired", "dry_run_ok"]:
        s = stop_reason(status, ats="greenhouse", questions=2, next_attempt_at=utcnow() + timedelta(minutes=5),
                        retry_count=1)
        assert s["why"] and s["next"], status
    u = stop_reason("submit_uncertain")
    assert "not" in u["next"].lower() or "never" in u["next"].lower()  # never retried automatically
    legacy = stop_reason("failed", {"status": "failed", "error": "no application form found"})
    assert "dry run" in (legacy["need"] + legacy["next"]).lower() or "retry" in (legacy["need"] + legacy["next"]).lower()
    raw = stop_reason("failed", {"status": "failed", "error": "transient: HTTP 503 (retry 3/3)"})
    assert "transient:" not in raw["why"] and "retry 3/3" not in raw["why"]


# ------------------------------------------------------------------ recovery of older stopped applications
def _old(c, company, status, app_status=None, error="", ats="ashby"):
    j = Job(source="test", external_id=f"rec-{company}", company=company, title="Engineering Intern",
            location="Remote", description="", apply_url=f"https://example.invalid/{company}", ats=ats)
    j.status = status
    c.db.save_job(j)
    if app_status:
        c.db.save_application(Application(job_id=j.id, ats=ats, status=app_status, error=error))
    return j


def _ask(c, j, question, field_type="text", options=None):
    return c.db.add_question(PendingQuestion(job_id=j.id, question=question, field_type=field_type,
                                             options=options or [])).id


def test_recovery_rechecks_legacy_failures_as_dry_runs_and_never_touches_possible_submissions(container):
    c, db = container, container.db
    c.settings.application.autonomy = "ask"      # the pause-and-resume path (decision 083 answers this itself)
    legacy = _old(c, "legacyco", JobStatus.QUEUED_REVIEW, AppStatus.FAILED, "no application form found")
    db.authorize([legacy.id], "old-batch", "test")
    uncertain = _old(c, "unsureco", JobStatus.SUBMIT_UNCERTAIN, AppStatus.UNCERTAIN, "no confirmation")
    db.authorize([uncertain.id], "old-batch", "test")
    gone = _old(c, "doneco", JobStatus.SUBMITTED, AppStatus.SUBMITTED)
    orphan = _ask(c, gone, "Do you have any relatives employed by this company?", "radio", ["Yes", "No"])
    paused = _old(c, "pausedco", JobStatus.NEEDS_INPUT, AppStatus.NEEDS_INPUT, "1 question")
    _ask(c, paused, "First Name")                       # the profile answers this today
    person = _old(c, "personco", JobStatus.NEEDS_INPUT, AppStatus.NEEDS_INPUT, "1 question")
    _ask(c, person, "Do you have any relatives employed by this company?", "radio", ["Yes", "No"])

    steps = {s.company: s for s in plan(c)}
    assert steps["legacyco"].action == "recheck_dry_run"
    assert steps["unsureco"].action == "person"
    assert steps["pausedco"].action == "recheck_dry_run"
    assert steps["personco"].action == "person"
    assert steps["doneco"].action == "dismiss_stale_questions" and orphan in steps["doneco"].questions_closed

    done = execute(c, list(steps.values()))
    assert done["recheck_dry_run"] == 2 and done["person"] == 0
    assert db.get_job(legacy.id).status == JobStatus.QUEUED_AUTO
    assert db.authorization(legacy.id) is None           # re-run is a dry run: Apply must be pressed again
    assert db.get_job(uncertain.id).status == JobStatus.SUBMIT_UNCERTAIN
    assert db.authorization(uncertain.id) is not None    # untouched
    assert db.get_job(person.id).status == JobStatus.NEEDS_INPUT
    assert db.get_job(gone.id).status == JobStatus.SUBMITTED
    assert orphan in {q.id for q in db.list_questions("dismissed")}


def test_recovery_skips_a_job_whose_submit_intent_appeared_after_planning(container):
    c, db = container, container.db
    legacy = _old(c, "racyco", JobStatus.QUEUED_REVIEW, AppStatus.FAILED, "no application form found")
    steps = plan(c)
    app = Application(job_id=legacy.id, ats="ashby", status=AppStatus.UNCERTAIN)
    db.save_application(app)
    assert db.begin_submit(app, legacy)          # another process started a submit after the plan was made
    db.resolve_submit(app.id, "uncertain")
    done = execute(c, steps)
    assert done["recheck_dry_run"] == 0
    assert db.get_job(legacy.id).status == JobStatus.QUEUED_REVIEW


def test_recovery_endpoint_plans_then_runs(container):
    c = container
    legacy = _old(c, "apico", JobStatus.QUEUED_REVIEW, AppStatus.FAILED, "no application form found")
    client = dashboard_client(c)
    p = client.get("/api/recovery").json()
    assert p["rechecks"] == 1 and p["actionable"] == 1
    c.application.s.forced["dry_run"] = True  # nothing in this test may reach a portal
    r = client.post("/api/recovery").json()
    assert r["done"]["recheck_dry_run"] == 1
    assert c.db.get_job(legacy.id).status in {JobStatus.QUEUED_AUTO, JobStatus.APPLYING, JobStatus.FAILED,
                                              JobStatus.NEEDS_HUMAN, JobStatus.EXPIRED, JobStatus.RETRY_SCHEDULED}
    assert c.db.authorization(legacy.id) is None


def test_a_button_that_may_submit_is_never_clicked_as_next():
    """A dry run clicks Next freely, so "Continue to submit" / "Review and submit" must count as Submit (and stop
    there in a dry run, or pass every Submit gate in a live one)."""
    from internpilot.ats.forms import NEXT_RX, SUBMIT_RX
    for label in ["Continue to submit", "Review and submit", "Proceed & submit", "Continue to apply"]:
        assert SUBMIT_RX.search(label) and not NEXT_RX.search(label), label
    for label in ["Next", "Continue", "Save and Continue", "Review application", "Next: Review"]:
        assert NEXT_RX.search(label) and not SUBMIT_RX.search(label), label


def test_recovery_leaves_a_job_a_worker_claimed_after_planning(container):
    c, db = container, container.db
    legacy = _old(c, "claimedco", JobStatus.QUEUED_REVIEW, AppStatus.FAILED, "no application form found")
    steps = plan(c)
    j = db.get_job(legacy.id)
    j.status = JobStatus.QUEUED_AUTO
    db.save_job(j)
    db.authorize([legacy.id], "fresh-click", "test")  # the person pressed Apply meanwhile
    assert db.claim_job(legacy.id)
    assert execute(c, steps)["recheck_dry_run"] == 0
    assert db.get_job(legacy.id).status == JobStatus.APPLYING
    assert db.authorization(legacy.id) is not None   # their fresh authorization is untouched


def test_a_question_asked_as_sensitive_is_never_closed_by_a_profile_rule(container):
    c = container
    j = _old(c, "sensitiveco", JobStatus.NEEDS_INPUT, AppStatus.NEEDS_INPUT, "1 question")
    c.db.add_question(PendingQuestion(job_id=j.id, question="First Name", field_type="text", reason="sensitive"))
    step = next(s for s in plan(c) if s.company == "sensitiveco")
    assert step.action == "person" and not step.questions_closed


def test_an_employment_answer_never_fills_the_education_block(container):
    """A student with no work history is asked for the Employment block's entry; their "Start date month" answer
    is saved for that block only, so the Education block's identically worded field still comes from the profile."""
    c = container
    c.profile.p.experience = []
    j, base = scen_job(c, "gh", "t-gh-sections", "greenhouse")
    app = c.application.apply(j, submit=False)
    assert app.status == AppStatus.NEEDS_INPUT
    asked = {q.question: q for q in c.db.list_questions("open") if q.job_id == j.id}
    assert any(k.startswith("Employment: Company name") for k in asked), list(asked)
    for text, q in asked.items():
        ans = {"Employment: Start date month": "January"}.get(text.rstrip(" *✱"), "N/A" if q.field_type == "text"
                                                             else (q.options[1] if q.options else "Yes"))
        c.application.resolver.remember(q.id, ans, j.company, q.question, q.field_type, q.options)
    c.application.apply(c.db.get_job(j.id), submit=False)
    st = form_state(base, "t-gh-sections")["state"]
    assert st["emp_sm"] == "January"
    assert st["edu_sm"] == "August"   # the profile's education start, not the employment answer


def test_missing_choices_refresh_once_and_only_never_authorized_dry_runs(container):
    from internpilot.agents.recovery_review import refresh_missing_choices

    db = container.db
    for name in ["active", "authorized", "past-live", "choices", "challenge"]:
        j = _old(container, name, JobStatus.NEEDS_INPUT)
        db.save_application(Application(job_id=j.id, status=AppStatus.NEEDS_INPUT, dry_run=True))
        _ask(container, j, "Pick a schedule", "combobox", ["A", "B"] if name == "choices" else [])
        if name == "authorized":
            db.authorize([j.id], "example", "dashboard")
        if name == "past-live":
            db.save_application(Application(job_id=j.id, status=AppStatus.NEEDS_INPUT, dry_run=False))
        if name == "challenge":
            db.save_application(Application(job_id=j.id, status=AppStatus.NEEDS_HUMAN, dry_run=True))
    db.set_state("mode", "paused")
    assert not refresh_missing_choices(db, apply=True)
    db.set_state("mode", "running")
    assert refresh_missing_choices(db) == refresh_missing_choices(db, apply=True) == 1
    queued = db.list_jobs(status="queued_auto")
    assert [j.company for j in queued] == ["active"]
    assert not db.authorization(queued[0].id)
    assert len(db.list_questions()) == 5
    db.set_job_status(queued[0].id, JobStatus.APPLYING)
    db.set_job_status(queued[0].id, JobStatus.NEEDS_INPUT)
    assert refresh_missing_choices(db, apply=True) == 0


def test_stop_after_guided_submit_never_requeues(container, monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock

    from internpilot.agents.application import Outcome

    c = container
    job = _old(c, "Example", JobStatus.APPLYING)
    app = c.db.save_application(Application(job_id=job.id, status=AppStatus.RUNNING, dry_run=False))
    assert c.db.begin_submit(app, job)
    agent = c.application
    monkeypatch.setattr(agent, "_click_submit", AsyncMock())
    monkeypatch.setattr(agent, "_uncertain_evidence", AsyncMock())
    monkeypatch.setattr(agent, "halted", lambda: True)
    with pytest.raises(Outcome) as exc:
        asyncio.run(agent._submit(AsyncMock(), job, app, {}, True, True, None))
    assert exc.value.status == AppStatus.UNCERTAIN
    assert c.db.intent_state(app.id) == "uncertain"
    stop = stop_reason("needs_human", {"error": "verification challenge after submit"})
    assert "No confirmation" in stop["why"]
