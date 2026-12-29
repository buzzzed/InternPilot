"""Auto Submit end to end against the simulated portals.

An Apply click made while Auto Submit is on authorizes exactly that batch. The agent fills each form, runs the
pre-submit checks, submits, verifies the confirmation and stores the evidence; anything it cannot finish pauses
alone in Needs Attention while the batch carries on, and resumes (through the final Submit) once resolved.
Jobs nobody authorized are filled and never submitted; an unconfirmed submit is Submission Uncertain and never
resubmitted automatically."""
from pathlib import Path

import pytest
from conftest import dashboard_client, live_apply
from test_extension import ext_client

from internpilot.agents.application import posting_match, presubmit_problems
from internpilot.agents.verification import VerificationAgent
from internpilot.models import Application, AppStatus, Job, JobStatus

pytestmark = pytest.mark.timeout(240)


@pytest.fixture
def scored(container):
    container.supervisor.run_cycle(apply=False)  # discover + score the simulated postings; nothing applied
    return container


def _force(c, job_id: str, status: JobStatus) -> None:
    c.db._exec("UPDATE jobs SET status=:s WHERE id=:i", {"s": status.value, "i": job_id})


def _by_path(c, path: str) -> Job:
    return next(j for j in c.db.list_jobs(limit=100) if j.apply_url.endswith(path))


def _extra_job(c, path: str, city: str = "Denver, CO", title="Software Engineering Intern (Summer 2027)",
               company="Acme Robotics") -> Job:
    """A posting at one of the extra simulated portals (the page shows Acme's Software Engineering Intern role).
    A different city keeps it a different role from /gh/1 for the duplicate check."""
    base = c.settings.discovery.fixture_url.rsplit("/api", 1)[0]
    j = Job(source="test", external_id=path, company=company, title=title, location=city,
            description="Python, C++, Linux.", apply_url=f"{base}{path}", ats="sim", status=JobStatus.QUEUED_REVIEW)
    c.db.save_job(j)
    return j


def _dry_run_then_switch_on(c, api) -> None:
    """The intended order: test with a dry run, then turn Auto Submit on (it refuses before a dry run)."""
    r = api.post("/api/auto-submit", json={"on": True})
    assert r.status_code == 409 and any("dry run" in x for x in r.json()["detail"]["reasons"])
    j = _by_path(c, "/gh/1")
    _force(c, j.id, JobStatus.QUEUED_REVIEW)
    assert api.post("/api/apply", json={"ids": [j.id]}).json()["count"] == 1
    c.supervisor.run_cycle(discover=False)
    assert c.db.get_job(j.id).status == JobStatus.DRY_RUN_OK
    v = api.post("/api/auto-submit", json={"on": True}).json()
    assert v["auto_submit"] is True and v["blocked"] == []
    assert c.settings.application.auto_submit and not c.settings.application.dry_run


def _skip_unpicked_queue(c, keep: set[str]) -> None:
    """Jobs the agent queued on its own (auto_queue) stay out of these scenarios unless named."""
    for j in c.db.list_jobs(status=JobStatus.QUEUED_AUTO.value, limit=100):
        if j.id not in keep:
            _force(c, j.id, JobStatus.SKIPPED)


# ------------------------------------------------------------------ the whole flow

def test_apply_click_submits_verifies_pauses_resumes_and_keeps_evidence(scored, submissions):
    c = scored
    c.settings.application.autonomy = "ask"      # the pause-and-resume path (decision 083 answers this itself)
    api = dashboard_client(c)
    _dry_run_then_switch_on(c, api)
    gh, lever, multi, captcha = (_by_path(c, p) for p in ("/gh/1", "/lever/2", "/multi/3", "/captcha/4"))
    picked = [gh.id, lever.id, multi.id, captcha.id]
    unpicked = next(j for j in c.db.list_jobs(limit=100) if j.apply_url.endswith("/flaky/10"))
    _force(c, unpicked.id, JobStatus.QUEUED_AUTO)  # queued by the agent itself: nobody authorized it
    _skip_unpicked_queue(c, set(picked) | {unpicked.id})
    for jid in (lever.id, multi.id, captcha.id):
        _force(c, jid, JobStatus.QUEUED_REVIEW)
    before = len(submissions())

    r = api.post("/api/apply", json={"ids": picked}).json()  # Apply selected, Auto Submit on
    assert r["count"] == 4 and r["auto_submit"] is True and r["batch_id"]
    assert c.db.authorized_ids(picked + [unpicked.id]) == set(picked)
    c.supervisor.run_cycle(discover=False)  # what the running agent does when the click wakes it

    st = {j: c.db.get_job(j).status for j in picked + [unpicked.id]}
    assert st[gh.id] == JobStatus.SUBMITTED and st[lever.id] == JobStatus.SUBMITTED
    assert st[multi.id] == JobStatus.NEEDS_INPUT        # a legal attestation only the candidate can make
    assert st[captcha.id] == JobStatus.NEEDS_HUMAN      # CAPTCHA: never bypassed
    assert st[unpicked.id] == JobStatus.DRY_RUN_OK      # not in the batch: filled, never submitted
    sent = submissions()[before:]
    assert sorted(s["variant"] for s in sent) == ["gh", "lever"]

    # Evidence: what confirmed it, the receipt, the checks that ran, and the batch that authorized it.
    a = c.db.list_applications(gh.id)[0]
    assert a.status == AppStatus.SUBMITTED and not a.dry_run
    v = a.evidence["verification"]
    assert v["verdict"] == "confirmed" and {"confirmation_message", "reference_number"} <= set(v["kinds"])
    assert a.confirmation == v["confirmation"] and a.confirmation.startswith("SIM-")
    assert a.confirmation in Path(a.receipt_path).read_text() and Path(v["screenshot"]).exists()
    assert a.evidence["checks"]["passed"] is True and a.evidence["posting"]["ok"] is True
    assert a.evidence["authorization"]["batch_id"] == r["batch_id"]
    assert a.answers["First Name *"] == "Alex" and a.answer_sources["First Name *"] == "profile"
    assert any(s["confirmation"] == a.confirmation for s in sent)

    b = api.get("/api/batch").json()
    assert b["submitted"] == 2 and b["needs_you"] == 2 and b["authorized"] == 4

    # Resolve the paused one in Needs Attention: answering resumes it, through the final Submit, by itself.
    att = api.get("/api/attention").json()
    group = next(g for g in att["questions"] if g["job_id"] == multi.id)
    resumed = []
    for q in group["questions"]:
        resumed += api.post(f"/api/questions/{q['id']}", json={"answer": "Yes"}).json()["resumed"]
    assert multi.id in resumed and c.db.get_job(multi.id).status == JobStatus.QUEUED_AUTO
    c.supervisor.run_cycle(discover=False)
    assert c.db.get_job(multi.id).status == JobStatus.SUBMITTED
    m = c.db.list_applications(multi.id)[0]
    assert m.evidence["verification"]["verdict"] == "confirmed" and m.evidence["checks"]["passed"]
    assert submissions()[-1]["variant"] == "multi" and submissions()[-1]["data"]["att"] == "on"
    assert c.db.get_job(captcha.id).status == JobStatus.NEEDS_HUMAN  # still waiting for the person
    assert len(submissions()) == before + 3

    # The Applications view's groups.
    page = api.get("/api/applications/page", params={"status": "submitted"}).json()
    assert {r["job_id"] for r in page["items"]} >= {gh.id, lever.id, multi.id}
    detail = api.get(f"/api/applications/{a.id}").json()
    assert detail["application"]["evidence"]["verification"]["confirmation"] == a.confirmation


def test_unconfirmed_submit_is_uncertain_and_never_resubmitted(scored, submissions):
    c = scored
    api = dashboard_client(c)
    _dry_run_then_switch_on(c, api)
    _skip_unpicked_queue(c, set())
    j = _extra_job(c, "/quiet/21")
    before = len(submissions())
    api.post("/api/apply", json={"ids": [j.id]})
    c.supervisor.run_cycle(discover=False)
    assert c.db.get_job(j.id).status == JobStatus.SUBMIT_UNCERTAIN
    a = c.db.list_applications(j.id)[0]
    assert a.status == AppStatus.UNCERTAIN and a.evidence["verification"]["verdict"] == "uncertain"
    assert a.evidence["verification"]["kinds"] == [] and Path(a.receipt_path).exists()
    assert c.db.intent_state(a.id) == "uncertain"
    assert len(submissions()) == before + 1  # the portal did get it; InternPilot could not confirm it

    # Not resubmitted: not by Apply, not by retry, not by running the queue again.
    assert api.post(f"/api/jobs/{j.id}/action", json={"action": "retry"}).status_code == 409
    assert api.post("/api/apply", json={"ids": [j.id]}).json()["count"] == 0
    c.supervisor.run_cycle(discover=False)
    again = live_apply(c, j)
    assert again.status == AppStatus.FAILED and "duplicate" in again.error
    assert len(submissions()) == before + 1
    assert c.db.get_job(j.id).status == JobStatus.SUBMIT_UNCERTAIN


def test_turning_auto_submit_off_withdraws_the_batch(scored, submissions):
    c = scored
    api = dashboard_client(c)
    _dry_run_then_switch_on(c, api)
    _skip_unpicked_queue(c, set())
    lever = _by_path(c, "/lever/2")
    _force(c, lever.id, JobStatus.QUEUED_REVIEW)
    api.post("/api/apply", json={"ids": [lever.id]})
    assert c.db.authorization(lever.id) is not None
    v = api.post("/api/auto-submit", json={"on": False}).json()
    assert v["auto_submit"] is False and c.settings.application.dry_run
    assert c.db.authorization(lever.id) is None
    before = len(submissions())
    c.supervisor.run_cycle(discover=False)
    assert c.db.get_job(lever.id).status == JobStatus.DRY_RUN_OK and len(submissions()) == before
    # Back on: the earlier click does not count any more; a new Apply click is needed.
    api.post("/api/auto-submit", json={"on": True})
    assert c.db.authorization(lever.id) is None


def test_live_mode_never_submits_an_unauthorized_job(container, submissions):
    c = container
    c.settings.application.auto_submit, c.settings.application.dry_run = True, False
    j = _extra_job(c, "/gh/1", city="Austin, TX")
    before = len(submissions())
    app = c.application.apply(j)  # the worker's call: live settings, but no Apply click authorized it
    assert app.status == AppStatus.DRY_RUN_OK and app.dry_run and len(submissions()) == before


@pytest.mark.parametrize("path,kind", [("/assess/22", "assessment"), ("/gh/1", "posting")])
def test_pre_submit_checks_pause_instead_of_submitting(container, submissions, path, kind):
    c = container
    c.settings.application.auto_submit, c.settings.application.dry_run = True, False
    title = "Hardware Verification Intern" if kind == "posting" else "Software Engineering Intern (Summer 2027)"
    j = _extra_job(c, path, title=title)
    before = len(submissions())
    app = live_apply(c, j)
    assert app.status == AppStatus.NEEDS_HUMAN and "paused before Submit" in app.error, app.error
    assert {p["kind"] for p in app.evidence["checks"]["problems"]} == {kind}
    assert len(submissions()) == before
    assert c.db.intent_state(app.id) is None  # Submit was never clicked


def test_side_panel_switch_and_apply(scored):
    c = scored
    api = dashboard_client(c)
    ext = ext_client(c)
    r = ext.post("/api/ext/auto-submit", json={"on": True})
    assert r.status_code == 409  # same gate as the dashboard: no dry run yet
    _dry_run_then_switch_on(c, api)
    s = ext.get("/api/summary").json()
    assert s["auto_submit"] is True and s["blocked"] == []
    lever = _by_path(c, "/lever/2")
    _force(c, lever.id, JobStatus.QUEUED_REVIEW)
    out = ext.post("/api/ext/apply", json={"ids": [lever.id]}).json()
    assert out["auto_submit"] is True
    assert c.db.authorization(lever.id)["source"] == "side panel"
    off = ext.post("/api/ext/auto-submit", json={"on": False}).json()
    assert off["auto_submit"] is False and c.db.authorization(lever.id) is None


def test_auto_submit_respects_a_forced_dry_run(scored):
    c = scored
    c.settings.forced["dry_run"] = True
    r = dashboard_client(c).post("/api/auto-submit", json={"on": True})
    assert r.status_code == 409 and any("--dry-run" in x for x in r.json()["detail"]["reasons"])


# ------------------------------------------------------------------ the checks themselves

def _job(**kw) -> Job:
    d = dict(source="t", company="Acme Robotics", title="Software Engineering Intern (Summer 2027)",
             apply_url="https://boards.greenhouse.io/acme/jobs/4242")
    return Job(**{**d, **kw})


def test_posting_match():
    j = _job()
    page = "Software Engineering Intern - Summer 2027\nAcme Robotics\nApply for this job"
    assert posting_match(page, "https://job-boards.greenhouse.io/acme/jobs/4242", j)["ok"]
    assert posting_match("Software Engineering Intern", "https://boards.greenhouse.io/acme/jobs/4242", j)["ok"]
    other_role = posting_match("Marketing Intern\nAcme Robotics", "https://boards.greenhouse.io/acme/jobs/9", j)
    assert not other_role["ok"] and not other_role["role_on_page"]
    elsewhere = posting_match("Software Engineering Intern", "https://evil.example/apply", j)
    assert not elsewhere["ok"] and not elsewhere["same_site"]


def test_presubmit_problems(profile_agent, tmp_path):
    from internpilot.pdfutil import write_minimal_pdf

    resume = tmp_path / "resume.pdf"
    write_minimal_pdf(resume, "x")
    good = {"ok": True}
    j = _job()

    def run(answers, sources=None, fields=(), posting=good, path=str(resume)):
        a = Application(job_id=j.id, answers=answers, answer_sources=sources or {k: "profile" for k in answers})
        return {k for k, _ in presubmit_problems(j, a, profile_agent, path, list(fields), posting)}

    ok = {"First Name *": "Alex", "Last Name *": "Rivera", "Email *": "alex.rivera@example.edu",
          "Phone *": "+1 555-010-0199", "Resume/CV *": "resume.pdf", "School *": "Example Institute of Technology"}
    assert run(ok) == set()
    assert run({**ok, "First Name *": "Jordan"}) == {"profile"}
    assert run({**ok, "Email *": "someone@else.com"}) == {"profile"}
    assert run({**ok, "School *": "Other"}) == set()  # the school is not in the portal's list
    assert run({**ok, "First Name *": "Jordan"}, sources={**{k: "profile" for k in ok}, "First Name *": "kb"}) == set()
    assert run({**ok, "Resume/CV *": "old_resume.pdf"}) == {"resume"}
    assert run(ok, path=str(tmp_path / "missing.pdf")) == {"resume"}
    assert run(ok, posting={"ok": False, "role_on_page": False}) == {"posting"}
    assert run(ok, fields=[{"kind": "text", "label": "City *", "required": True, "value": ""},
                           {"kind": "combobox", "label": "School", "required": True, "value": ""}]) == {"required"}
    essay = {**ok, "Why us? *": "I admire [Company Name] because"}
    assert run(essay, sources={**{k: "profile" for k in ok}, "Why us? *": "llm"}) == {"answers"}
    salary = {**ok, "What are your salary expectations? *": "$40/hour"}
    assert run(salary, sources={**{k: "profile" for k in ok}, "What are your salary expectations? *": "llm"}) == {"answers"}


def test_verdict_names_what_confirmed_it():
    v = VerificationAgent.judge("Thank you for applying! Confirmation number: ABC-1234", "https://x/apply",
                                form_still_present=False, captcha=False)
    assert v.outcome == "success" and set(v.kinds) == {"confirmation_message", "reference_number"}
    u = VerificationAgent.judge("Loading…", "https://x/apply", form_still_present=False, captcha=False)
    assert u.outcome == "unknown" and u.kinds == ()


def test_an_emailed_code_after_a_long_page_is_a_pause_not_an_uncertain_submission():
    # Greenhouse (Samsung, 2026-12-06): after Submit the form stays and asks for an emailed code, below ~11 kB of
    # job description. Nothing has been submitted yet, so this is a pause for the person, not SUBMIT_UNCERTAIN.
    page = ("Intern, AI Storage Systems Engineering\n" + "About the role. " * 800 +
            "\nA verification code was sent to someone@example.edu. To submit your application, enter the "
            "8-character code to confirm you're a human.\nSecurity code\nSubmit application")
    v = VerificationAgent.judge(page, "https://job-boards.greenhouse.io/x/jobs/1", form_still_present=True,
                                captcha=False)
    assert v.outcome == "captcha"
