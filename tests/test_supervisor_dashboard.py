"""Full autonomous cycle against the simulated portals, policy limits, and the dashboard API."""
import pytest
from conftest import authorize_queue, dashboard_client

from internpilot.models import JobStatus

pytestmark = pytest.mark.timeout(240)


def _live(c):
    c.settings.application.auto_submit = True
    c.settings.application.dry_run = False
    # Exercise every portal variant in one cycle: every eligible synthetic role auto-applies.
    c.settings.matching.auto_apply_threshold = 65


def _discover_then_apply_all(c) -> dict:
    """Discover and score, then Apply all with Auto Submit on (the click authorizes the batch), then apply."""
    out = c.supervisor.run_cycle(apply=False)
    authorize_queue(c)
    out.update(c.supervisor.run_cycle(discover=False))
    return out


def test_agent_queued_jobs_are_never_submitted_without_an_apply_click(container, submissions):
    c = container
    _live(c)
    c.supervisor.run_cycle()  # auto_queue: the agent queues and applies on its own, in live mode
    assert submissions() == []
    assert c.db.job_counts().get("dry_run_ok", 0) >= 2


def test_full_cycle(container, submissions):
    c = container
    c.settings.application.autonomy = "ask"      # the pause-and-resume path (decision 083 answers this itself)
    _live(c)
    out = _discover_then_apply_all(c)
    assert out["discovery"]["fetched"] == 12 and out["discovery"]["duplicates"] == 1
    st = {j.company: j.status for j in c.db.list_jobs(limit=100)}
    assert st["DeepThink Labs"] == JobStatus.REJECTED          # PhD
    # Outside the candidate's country or field: preference conflicts (decision 042), skipped below the review
    # threshold and never applied to. Only eligibility failures (the PhD role) are rejected.
    assert st["Maple Tech"] == JobStatus.SKIPPED               # Canada
    assert st["Brandly"] == JobStatus.SKIPPED                  # marketing
    assert st["Acme Robotics"] == JobStatus.SUBMITTED
    assert st["Guarded Systems"] == JobStatus.NEEDS_HUMAN
    assert st["Megacorp"] == JobStatus.NEEDS_LOGIN
    assert st["Siliconix"] == JobStatus.NEEDS_INPUT
    assert st["Gone Inc"] == JobStatus.EXPIRED
    inj = next(j for j in c.db.list_jobs(limit=100) if j.company == "Sketchy Startup")
    assert any(f.startswith("injection") for f in inj.flags)
    for s in submissions():  # injected instructions never leak into what we send
        assert "attacker@example.com" not in str(s) and "social security" not in str(s).lower()
    # Answering the open question re-queues and completes the paused application next cycle.
    for q in c.db.list_questions("open"):
        c.db.answer_question(q.id, "Yes")
    c.supervisor.run_cycle(discover=False)
    assert c.db.get_job(next(j.id for j in c.db.list_jobs(limit=100) if j.company == "Siliconix")).status \
        == JobStatus.SUBMITTED


def test_daily_cap(container, submissions):
    c = container
    _live(c)
    c.settings.application.max_per_day = 1
    _discover_then_apply_all(c)
    assert len(submissions()) == 1
    assert any("Daily cap" in e["message"] for e in c.db.events())


def test_dry_run_mode_submits_nothing(container, submissions):
    c = container
    c.settings.application.auto_submit = True
    c.settings.application.dry_run = True
    c.supervisor.run_cycle()
    assert submissions() == []
    assert c.db.job_counts().get("dry_run_ok", 0) >= 2


def test_pause_and_emergency_stop(container, submissions):
    c = container
    _live(c)
    c.supervisor.set_mode("paused")
    assert c.supervisor.run_cycle() == {"mode": "paused"}
    c.supervisor.set_mode("running")
    c.settings.stop_file.write_text("stop")
    assert c.supervisor.mode == "stopped" and c.supervisor.run_cycle() == {"mode": "stopped"}
    c.supervisor.run_forever()  # returns immediately on stop
    assert submissions() == []


def test_dashboard_api(container):
    c = container
    c.supervisor.run_cycle(apply=False)
    api = dashboard_client(c)
    assert "InternPilot" in api.get("/").text
    s = api.get("/api/stats").json()
    assert s["total_jobs"] == 12 and s["mode"] == "running"
    jobs = api.get("/api/jobs", params={"min_score": 0, "status": "queued_auto,queued_review"}).json()
    assert jobs and all(j["score"] is not None for j in jobs)
    jid = jobs[0]["id"]
    assert api.get(f"/api/jobs/{jid}").json()["job"]["explanation"]
    assert api.post(f"/api/jobs/{jid}/action", json={"action": "skip"}).json()["ok"]
    assert c.db.get_job(jid).status == JobStatus.SKIPPED
    assert api.get("/api/jobs", params={"q": "acme"}).json()
    assert api.post("/api/control", json={"action": "pause"}).json()["mode"] == "paused"
    assert api.post("/api/control", json={"action": "resume"}).json()["mode"] == "running"
    assert "today_usd" in api.get("/api/usage").json()
    assert isinstance(api.get("/api/events").json(), list)
    assert "root:" not in api.get("/receipts/../../etc/passwd").text  # normalized to /etc/passwd: the app shell
    assert api.get("/receipts/..%2F..%2Fetc%2Fpasswd").status_code == 404  # reaches the route: refused


def test_dashboard_bulk_actions(container):
    c = container
    c.supervisor.run_cycle(apply=False)
    api = dashboard_client(c)
    queued = [j["id"] for j in api.get("/api/jobs", params={"status": "queued_auto,queued_review"}).json()]
    rejected = [j["id"] for j in api.get("/api/jobs", params={"status": "rejected"}).json()][:1]
    r = api.post("/api/jobs/bulk", json={"ids": queued + rejected, "action": "skip"}).json()
    assert r["changed"] == len(queued)
    assert all(c.db.get_job(i).status == JobStatus.SKIPPED for i in queued)
    assert c.db.get_job(rejected[0]).status == JobStatus.REJECTED  # non-queued jobs are never touched
    assert api.post("/api/jobs/bulk", json={"ids": queued, "action": "delete"}).status_code == 400
