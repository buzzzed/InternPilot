"""Phase 4: dashboard API. Session/CSRF/host protection, explorer paging, lifecycle-validated actions, the human
action center, guarded configuration (live-submission gate), profile edits and their invalidation, redaction."""
import pytest
import yaml
from conftest import dashboard_client
from fastapi.testclient import TestClient

from internpilot.dashboard.app import create_app
from internpilot.dashboard.manage import LIVE_PHRASE
from internpilot.models import JobStatus, PendingQuestion
from internpilot.pdfutil import write_minimal_pdf

pytestmark = pytest.mark.timeout(180)


@pytest.fixture
def scored(container):
    container.supervisor.run_cycle(apply=False)  # discover + score the 12 simulated postings, no applying
    return container


def _force(c, job_id: str, status: JobStatus) -> None:
    """Put a job in a state directly (bypassing the state machine) to set up a scenario."""
    c.db._exec("UPDATE jobs SET status=:s WHERE id=:i", {"s": status.value, "i": job_id})


# ------------------------------------------------------------------ security

def test_session_csrf_and_host_protection(scored):
    app = create_app(scored)
    raw = TestClient(app, base_url="http://127.0.0.1:8765")
    assert raw.get("/api/health").status_code == 200  # the only open API path
    assert raw.get("/api/overview").status_code == 401  # no session cookie yet

    page = raw.get("/")
    assert page.status_code == 200
    cookie = page.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    for h in ("x-content-type-options", "x-frame-options", "content-security-policy", "referrer-policy"):
        assert h in page.headers
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]

    assert raw.get("/api/overview").status_code == 200  # cookie now set
    assert raw.post("/api/control", json={"action": "pause"}).status_code == 403  # no X-InternPilot header
    assert raw.post("/api/control", json={"action": "pause"},
                    headers={"X-InternPilot": "1", "Origin": "http://evil.example"}).status_code == 403
    assert scored.supervisor.mode == "running"  # none of the refused requests did anything

    foreign = TestClient(app, base_url="http://attacker.example")  # DNS rebinding: wrong Host header
    assert foreign.get("/").status_code == 400
    assert foreign.get("/api/overview").status_code == 400

    other = TestClient(create_app(scored), base_url="http://127.0.0.1:8765")
    other.cookies.set("ip_session", "guessed")
    assert other.get("/api/overview").status_code == 401


def test_no_credentials_or_cookies_exposed(scored):
    api = dashboard_client(scored)
    cfg = api.get("/api/config").json()
    flat = repr(cfg).lower()
    assert "api_key" not in flat and "storage_state" not in flat and "secret" not in flat
    assert api.get("/api/session").json()["ok"]
    # There is no endpoint that runs arbitrary code or returns the session file.
    for path in ("/api/exec", "/api/shell", "/data/storage_state.json", "/api/storage_state"):
        r = api.get(path)
        assert r.status_code in (404, 405) or "text/html" in r.headers.get("content-type", "")


# ------------------------------------------------------------------ explorer & details

def test_explorer_pagination_sort_and_filters(scored):
    api = dashboard_client(scored)
    first = api.get("/api/explorer", params={"limit": 5, "offset": 0, "sort": "score", "desc": "true"}).json()
    second = api.get("/api/explorer", params={"limit": 5, "offset": 5, "sort": "score", "desc": "true"}).json()
    assert first["total"] == 12 and len(first["items"]) == 5
    assert not {r["id"] for r in first["items"]} & {r["id"] for r in second["items"]}
    scores = [r["score"] for r in first["items"] + second["items"] if r["score"] is not None]
    assert scores == sorted(scores, reverse=True)
    assert sum(first["facets"]["status"].values()) == 12

    asc = api.get("/api/explorer", params={"sort": "company", "desc": "false", "limit": 200}).json()["items"]
    names = [r["company"].lower() for r in asc]
    assert names == sorted(names)

    status = next(iter(first["facets"]["status"]))
    only = api.get("/api/explorer", params={"status": status, "limit": 200}).json()
    assert only["total"] == first["facets"]["status"][status] and all(r["status"] == status for r in only["items"])

    some = first["items"][0]
    hit = api.get("/api/explorer", params={"q": some["company"][:5]}).json()["items"]
    assert any(r["id"] == some["id"] for r in hit)
    assert all(r["score"] >= 70 for r in api.get("/api/explorer", params={"min_score": 70}).json()["items"])

    assert api.get("/api/explorer", params={"limit": 1000}).status_code == 422  # pages are capped at 200
    assert api.get("/api/explorer", params={"sort": "id; DROP TABLE jobs"}).status_code == 200  # whitelisted
    assert api.get("/api/explorer").json()["total"] == 12


def test_job_detail_explains_the_score(scored):
    api = dashboard_client(scored)
    row = api.get("/api/explorer", params={"min_score": 1}).json()["items"][0]
    d = api.get(f"/api/jobs/{row['id']}").json()
    assert d["job"]["id"] == row["id"]
    assert d["explain"]["components"] and sum(c["max"] for c in d["explain"]["components"]) == 100
    assert d["transitions"], "scoring is a recorded transition"
    assert set(d["usage"]) >= {"calls", "usd", "input_tokens", "output_tokens"}
    assert api.get("/api/jobs/does-not-exist").status_code == 404
    pipe = api.get("/api/pipeline").json()
    assert len(pipe["states"]) == 17 and sum(s["count"] for s in pipe["states"]) == 12


# ------------------------------------------------------------------ actions go through the lifecycle rules

def test_invalid_actions_are_rejected(scored):
    c = scored
    api = dashboard_client(c)
    jid = api.get("/api/explorer").json()["items"][0]["id"]

    assert api.post(f"/api/jobs/{jid}/action", json={"action": "launch_missiles"}).status_code == 400
    assert api.post(f"/api/jobs/{jid}/action", json={"action": "mark_submitted"}).status_code == 409
    assert api.post("/api/jobs/nope/action", json={"action": "skip"}).status_code == 404

    _force(c, jid, JobStatus.SUBMITTED)
    for a in ("approve", "retry", "human", "not_submitted"):
        r = api.post(f"/api/jobs/{jid}/action", json={"action": a})
        assert r.status_code == 409, (a, r.text)
    assert c.db.get_job(jid).status == JobStatus.SUBMITTED  # a verified submission can't be re-queued
    # Hiding it is allowed (lifecycle USER_EXITS); it still counts as submitted for duplicate protection.
    assert api.post(f"/api/jobs/{jid}/action", json={"action": "skip"}).status_code == 200


def test_uncertain_submission_needs_an_explicit_answer(scored):
    c = scored
    api = dashboard_client(c)
    jid = api.get("/api/explorer").json()["items"][0]["id"]
    _force(c, jid, JobStatus.SUBMIT_UNCERTAIN)
    assert api.get("/api/attention").json()["counts"]["uncertain"] == 1
    for a in ("approve", "retry"):
        assert api.post(f"/api/jobs/{jid}/action", json={"action": a}).status_code == 409
    assert c.db.get_job(jid).status == JobStatus.SUBMIT_UNCERTAIN

    r = api.post(f"/api/jobs/{jid}/action", json={"action": "not_submitted"})
    assert r.status_code == 200 and r.json()["status"] == "queued_auto"
    assert c.db.get_state("apply_now") == "1"  # resumes without waiting for the next cycle
    # Only once: it is no longer uncertain.
    assert api.post(f"/api/jobs/{jid}/action", json={"action": "not_submitted"}).status_code == 409


def test_answering_the_last_question_resumes_the_application(scored):
    c = scored
    api = dashboard_client(c)
    jid = api.get("/api/explorer").json()["items"][0]["id"]
    _force(c, jid, JobStatus.NEEDS_INPUT)
    q1 = c.db.add_question(PendingQuestion(job_id=jid, question="Favourite sorting algorithm?", field_type="text",
                                           reason="unknown"))
    q2 = c.db.add_question(PendingQuestion(job_id=jid, question="I certify the above is true", field_type="checkbox",
                                           reason="attestation"))
    att = api.get("/api/attention").json()
    group = next(g for g in att["questions"] if g["job_id"] == jid)
    assert {q["sensitive"] for q in group["questions"]} == {True, False}
    assert att["counts"]["sensitive"] == 1

    assert api.post(f"/api/questions/{q1.id}", json={"answer": "  "}).status_code == 400
    r = api.post(f"/api/questions/{q1.id}", json={"answer": "Merge sort"}).json()
    assert r["resumed"] == [] and c.db.get_job(jid).status == JobStatus.NEEDS_INPUT  # one still open
    r = api.post(f"/api/questions/{q2.id}", json={"answer": "Yes"}).json()
    assert r["resumed"] == [jid] and c.db.get_job(jid).status == JobStatus.QUEUED_AUTO
    assert c.db.get_state("apply_now") == "1"
    assert any(k["answer"] == "Merge sort" for k in api.get("/api/kb").json())


# ------------------------------------------------------------------ configuration & the live gate

def test_live_submissions_need_the_phrase_and_the_operating_rules(scored, tmp_path):
    c = scored
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(yaml.safe_dump({"application": {"dry_run": True, "auto_submit": False}}))
    c.settings.config_path = str(cfg_path)
    c.settings.application.dry_run, c.settings.application.auto_submit = True, False
    api = dashboard_client(c)
    go_live = {"patch": {"application": {"dry_run": False, "auto_submit": True}}}

    r = api.put("/api/config", json=go_live)
    assert r.status_code == 409
    reasons = r.json()["detail"]["reasons"]
    assert any(LIVE_PHRASE in x for x in reasons) and any("dry run" in x for x in reasons)

    r = api.put("/api/config", json={**go_live, "confirm": LIVE_PHRASE})
    assert r.status_code == 409 and "no successful dry run" in " ".join(r.json()["detail"]["reasons"])
    assert c.settings.application.dry_run is True
    assert yaml.safe_load(cfg_path.read_text())["application"]["dry_run"] is True  # file untouched

    view = api.get("/api/config").json()
    assert view["live"] is False and view["live_gate"]


def test_forced_dry_run_cannot_be_lifted_from_the_dashboard(scored):
    c = scored
    c.settings.forced["dry_run"] = True
    c.settings.apply_forced()
    api = dashboard_client(c)
    r = api.put("/api/config", json={"patch": {"application": {"dry_run": False, "auto_submit": True}},
                                      "confirm": LIVE_PHRASE})
    assert r.status_code == 409 and any("--dry-run" in x for x in r.json()["detail"]["reasons"])


def test_config_validation(scored):
    api = dashboard_client(scored)
    assert api.put("/api/config", json={"patch": {"llm": {"provider": "anthropic"}}}).status_code == 400
    assert api.put("/api/config", json={"patch": {"secrets": {"x": 1}}}).status_code == 400
    assert api.put("/api/config", json={"patch": {"application": {"workers": 64}}}).status_code == 422
    assert api.put("/api/config", json={"patch": {"matching": {"auto_apply_threshold": 10}}}).status_code == 422
    ok = api.put("/api/config", json={"patch": {"application": {"workers": 3, "max_per_day": 7}}})
    assert ok.status_code == 200
    assert scored.settings.application.workers == 3 and scored.settings.application.max_per_day == 7
    assert scored.settings.application.dry_run is True  # untouched


# ------------------------------------------------------------------ candidate profile

def test_profile_edits_invalidate_answers_and_scores(scored):
    """A matching-relevant edit clears generated answers at once and asks for a re-score, which the agent runs
    once edits are quiet; postings keep their status until their new score lands."""
    from internpilot import profile_changes

    c = scored
    api = dashboard_client(c)
    c.db.answer_cache_put("generic", "Why do you want this role?", "an old generated answer")
    queued = c.db.list_jobs(status=["queued_auto", "queued_review"], limit=100)
    assert queued

    p = api.get("/api/profile").json()
    assert "personal" in p["profile"] and "personal" in p["editable"]
    skills = dict(p["profile"]["skills"])
    skills["languages"] = sorted(set(skills.get("languages", [])) | {"Rust"})
    r = api.put("/api/profile/skills", json={"value": skills})
    assert r.status_code == 200, r.text
    inv = r.json()["invalidated"]
    assert inv["generated_answers_cleared"] >= 1 and inv["rescore_requested"] is True
    assert "Rust" in c.profile.p.skills["languages"]  # the running agent sees the change without a restart
    assert all(c.db.get_job(j.id).status == j.status for j in queued)  # nothing disappears while editing
    assert profile_changes.rescore_pending(c.db) and not profile_changes.rescore_due(c.db)
    assert profile_changes.rescore_due(c.db, quiet=0)
    profile_changes.rescore(c.db, c.matching)
    assert not profile_changes.rescore_pending(c.db)
    assert all(c.db.get_job(j.id).status != JobStatus.NEW for j in queued)  # scored again, in place

    # Contact details don't re-score.
    r = api.put("/api/profile/personal", json={"value": {**p["profile"]["personal"], "phone": "555-010-0100"}})
    assert r.status_code == 200 and r.json()["invalidated"]["rescore_requested"] is False
    assert api.put("/api/profile/unknown", json={"value": {}}).status_code == 400
    assert api.put("/api/profile/education", json={"value": "not a list"}).status_code == 422


def test_resume_upload_validation(scored, tmp_path):
    api = dashboard_client(scored)
    r = api.post("/api/profile/resume", files={"file": ("r.pdf", b"<html>not a pdf</html>", "application/pdf")})
    assert r.status_code == 422
    pdf = tmp_path / "new.pdf"
    write_minimal_pdf(pdf, "Updated synthetic resume")
    r = api.post("/api/profile/resume", files={"file": ("r.pdf", pdf.read_bytes(), "application/pdf")})
    assert r.status_code == 200
    assert api.get("/api/profile/resume").content == pdf.read_bytes()


# ------------------------------------------------------------------ redaction

def test_logs_and_events_are_redacted(scored):
    c = scored
    api = dashboard_client(c)
    c.db.log("Filled email alex.rivera@example.edu and phone 555-010-0199 at 100 Example Ave", "application")
    c.db.log("auth header Bearer sk-ant-abcdefghijklmnopqrstuvwxyz0123456789 cookie=sessionid123456", "application")
    c.db.log("Opened https://portal.example/apply?token=abc123def456&job=7", "application")
    msgs = " ".join(e["message"] for e in api.get("/api/events", params={"limit": 50}).json())
    for secret in ("alex.rivera@example.edu", "555-010-0199", "100 Example Ave", "sk-ant-abcdefghij",
                   "sessionid123456", "abc123def456"):
        assert secret not in msgs, secret
    assert "job=7" in msgs  # only the sensitive parts are masked


# ------------------------------------------------------------------ overview, analytics, monitor

def test_summary_endpoints_use_real_data(scored):
    api = dashboard_client(scored)
    o = api.get("/api/overview").json()
    assert o["discovered"] == 12 and o["verified"] == 0 and o["total_usd"] == 0
    assert o["usd_per_verified"] is None  # no fabricated ratio without data
    a = api.get("/api/analytics").json()
    assert a["outcomes"] == [] and a["applications_over_time"] == []
    scored_jobs = [j for j in scored.db.list_jobs(limit=100) if j.score is not None and j.status != JobStatus.DUPLICATE]
    assert sum(b["eligible"] + b["ineligible"] for b in a["score_distribution"]) == len(scored_jobs)
    m = api.get("/api/monitor").json()
    assert {"workers", "resources", "recent_errors", "retries", "stream", "queue_depth"} <= set(m)
    assert m["resources"]["dashboard_rss_mb"] > 0


def test_action_center_is_one_query_per_section_not_per_job(db):
    """Regression (Phase 6): the action center looked up each blocked job's last application separately (N+1)."""
    from sqlalchemy import event, update

    from internpilot.dashboard import queries
    from internpilot.models import Application, AppStatus, Job
    from internpilot.schema import jobs

    ids = []
    for i in range(30):
        j = Job(source="t", external_id=f"n{i}", company=f"Co {i}", title="SWE Intern", apply_url=f"https://x/{i}")
        db.save_job(j)
        first = Application(job_id=j.id, status=AppStatus.FAILED, error="first try")
        db.save_application(first)
        db.save_application(Application(job_id=j.id, status=AppStatus.NEEDS_LOGIN, error=f"latest {i}"))
        with db._tx() as conn:  # fixture data: put the job straight into its blocked state
            conn.execute(update(jobs).where(jobs.c.id == j.id).values(
                status=(JobStatus.NEEDS_LOGIN if i % 2 else JobStatus.FAILED).value))
        ids.append(j.id)
    n = [0]
    event.listen(db.engine, "before_cursor_execute", lambda *a, **k: n.__setitem__(0, n[0] + 1))
    out = queries.attention(db)
    assert n[0] <= 15, n[0]  # was 30 + a handful
    rows = out["authentication"] + out["failed"]
    assert len(rows) == 30
    assert all(r["last_application"]["error"] == f"latest {ids.index(r['id'])}" for r in rows)


# ------------------------------------------------------------------ apply batches (Explore)

def test_apply_selected_queues_exactly_the_picked_jobs(scored):
    c = scored
    api = dashboard_client(c)
    jobs = c.db.list_jobs(limit=50)
    picked = [j.id for j in jobs if j.status == JobStatus.QUEUED_REVIEW][:2]
    if len(picked) < 2:  # scoring put everything in auto; move two back to review for the scenario
        picked = [j.id for j in jobs[:2]]
        for jid in picked:
            _force(c, jid, JobStatus.QUEUED_REVIEW)
    done = next(j for j in jobs if j.id not in picked)
    _force(c, done.id, JobStatus.SUBMITTED)
    c.supervisor.set_mode("paused")  # nothing gets applied while we look

    before = {j.id: j.status for j in c.db.list_jobs(limit=50)}
    r = api.post("/api/apply", json={"ids": [*picked, done.id]}).json()
    assert r["count"] == 2 and r["excluded"] == {"submitted": 1}  # never re-applies to a submitted job
    after = {j.id: j.status for j in c.db.list_jobs(limit=50)}
    assert all(after[i] == JobStatus.QUEUED_AUTO for i in picked)
    assert after[done.id] == JobStatus.SUBMITTED
    assert {i for i in after if after[i] != before[i]} <= set(picked)  # nothing else moved

    b = api.get("/api/batch").json()
    assert b["total"] == 2 and b["active"] == 2 and b["done"] == 0
    assert b["live"] is False and b["mode"] == "paused"


def test_apply_all_counts_first_and_respects_filters_and_safeguards(scored):
    c = scored
    api = dashboard_client(c)
    c.supervisor.set_mode("paused")
    jobs = c.db.list_jobs(limit=50)
    for j in jobs:
        _force(c, j.id, JobStatus.QUEUED_REVIEW)
    _force(c, jobs[0].id, JobStatus.SUBMIT_UNCERTAIN)  # locked until the user says what happened
    _force(c, jobs[1].id, JobStatus.DRY_RUN_OK)        # filled already; only re-run once submissions are live
    _force(c, jobs[2].id, JobStatus.REJECTED)          # ineligible: Apply All leaves it alone

    preview = api.post("/api/apply", json={"preview": True}).json()
    assert preview["count"] == len(jobs) - 3
    assert preview["excluded"] == {"submit_uncertain": 1, "dry_run_ok": 1, "rejected": 1}
    assert all(j.status != JobStatus.QUEUED_AUTO for j in c.db.list_jobs(limit=50))  # preview changes nothing

    company = jobs[5].company
    some = api.post("/api/apply", json={"q": company, "preview": True}).json()
    expected = sum(1 for j in jobs[3:] if company.lower() in f"{j.company} {j.title} {j.location}".lower())
    assert some["count"] == expected

    r = api.post("/api/apply", json={}).json()
    assert r["count"] == len(jobs) - 3
    st = {j.id: j.status for j in c.db.list_jobs(limit=50)}
    assert st[jobs[0].id] == JobStatus.SUBMIT_UNCERTAIN and st[jobs[1].id] == JobStatus.DRY_RUN_OK
    assert st[jobs[2].id] == JobStatus.REJECTED
    assert api.get("/api/batch").json()["total"] == len(jobs) - 3


def test_apply_batch_runs_to_completion_in_dry_run(scored, submissions):
    c = scored
    api = dashboard_client(c)
    assert c.settings.application.dry_run
    before = len(submissions())
    target = [j.id for j in c.db.list_jobs(limit=50) if "/gh/" in j.apply_url][:2]
    for jid in target:
        _force(c, jid, JobStatus.QUEUED_REVIEW)
    assert api.post("/api/apply", json={"ids": target}).json()["count"] == 2
    c.supervisor.run_cycle(discover=False)  # what the running agent does when woken
    b = api.get("/api/batch").json()
    assert b["total"] == 2 and b["done"] == 2 and b["filled"] == 2 and b["submitted"] == 0
    assert len(submissions()) == before  # dry run: filled, never submitted
    app = c.db.list_applications(target[0])[0]
    assert app.answer_sources and set(app.answer_sources) == set(app.answers)  # every entered value has a source
    assert set(app.answer_sources.values()) <= {"profile", "kb", "rule", "llm"}


def test_map_locations_follow_latest_submitted_job(db):
    from internpilot.dashboard import queries
    from internpilot.models import Application, AppStatus, Job

    for i in range(2):
        j = Job(source="t", external_id=f"map{i}", company="Example", title="Intern",
                location="Austin, TX", workplace="remote", apply_url=f"https://example.invalid/{i}")
        db.save_job(j)
        db.save_application(Application(job_id=j.id, status=AppStatus.FAILED))
        db.save_application(Application(job_id=j.id, status=AppStatus.SUBMITTED, dry_run=False))
        if i == 0:
            db._exec("UPDATE jobs SET status=:s WHERE id=:i", {"s": "submitted", "i": j.id})
    result = queries.applications_page(db, job_status=["submitted"])
    assert result["total"] == 1
    row = result["items"][0]
    assert (row["location"], row["workplace"], row["status"]) == ("Austin, TX", "remote", "submitted")


def test_clear_drafts_only_changes_board_and_new_attempt_reappears(container):
    from internpilot.models import Application, AppStatus, Job

    db = container.db
    api = dashboard_client(container)
    url = "/api/applications/page"
    action = "/api/applications/drafts"

    def add(name, current="dry_run_ok", status=AppStatus.DRY_RUN_OK, dry=True):
        j = Job(source="test", external_id=name, company=name, title="Intern")
        db.save_job(j)
        _force(container, j.id, JobStatus(current))
        return db.save_application(Application(job_id=j.id, status=status, dry_run=dry))

    older = add("running", status=AppStatus.RUNNING)
    draft = add("filled")
    add("queued", "queued_auto")
    add("sent", "submitted", AppStatus.SUBMITTED, False)
    add("unknown", "submit_uncertain", AppStatus.UNCERTAIN, False)
    add("answer", "needs_input")
    add("live", dry=False)
    page = api.get(url + "?board=active").json()
    assert page["drafts"] == 1 and page["cleared"] == 0
    assert api.post(action, json={"snapshot": "stale"}).status_code == 409
    for _ in range(2):
        assert api.post(action, json={"snapshot": page["snapshot"]}).status_code == 200
    older.status = AppStatus.DRY_RUN_OK
    db.save_application(older)
    assert api.post(action, json={"snapshot": page["snapshot"]}).status_code == 409
    visible = api.get(url + "?board=active").json()
    assert visible["total"] == 6 and visible["cleared"] == 1 and visible["drafts"] == 1
    assert api.get(url + "?board=cleared").json()["items"][0]["id"] == draft.id
    assert api.get(url).json()["total"] == 7
    assert db.get_job(draft.job_id).status == JobStatus.DRY_RUN_OK
    assert api.post(action, json={"snapshot": visible["snapshot"]}).is_success
    db.save_application(Application(job_id=draft.job_id, status=AppStatus.DRY_RUN_OK, dry_run=True))
    assert api.get(url + "?board=cleared").json()["total"] == 1
    assert api.post(action, json={"snapshot": None}).is_success
    assert api.get(url + "?board=active").json()["total"] == 8
