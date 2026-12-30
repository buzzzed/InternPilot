"""The Chrome extension's side of the backend: the summary it polls, its narrow control endpoint, token and origin
checks, the stable extension ID, and the native messaging host that hands it the token."""
import base64
import hashlib
import io
import json
from pathlib import Path

import pytest
from conftest import dashboard_client
from fastapi.testclient import TestClient

from internpilot import native_host
from internpilot.dashboard.app import create_app
from internpilot.dashboard.security import EXTENSION_ID, EXTENSION_ORIGIN, load_secret
from internpilot.models import JobStatus

pytestmark = pytest.mark.timeout(120)
ROOT = Path(__file__).resolve().parents[1]


def ext_client(c, token=None, origin=EXTENSION_ORIGIN):
    token = token or load_secret(c.settings.data_path, ".extension_token")
    h = {"Authorization": f"Bearer {token}"}
    if origin:
        h["Origin"] = origin
    return TestClient(create_app(c), base_url="http://127.0.0.1:8765", headers=h)


def test_extension_id_matches_the_manifest_key():
    key = json.loads((ROOT / "extension" / "manifest.json").read_text())["key"]
    digest = hashlib.sha256(base64.b64decode(key)).hexdigest()[:32]
    assert "".join(chr(ord("a") + int(ch, 16)) for ch in digest) == EXTENSION_ID


def test_manifest_asks_only_for_what_it_uses():
    m = json.loads((ROOT / "extension" / "manifest.json").read_text())
    assert m["manifest_version"] == 3
    assert sorted(m["permissions"]) == ["alarms", "nativeMessaging", "notifications", "sidePanel", "storage"]
    # The backend, plus employer job boards only so the side panel can see that the active tab is a posting. No
    # content scripts, no scripting permission, no "tabs": it cannot read or change any page, or see other URLs.
    assert m["host_permissions"] == ["http://127.0.0.1:8765/*", "https://*.greenhouse.io/*", "https://jobs.lever.co/*",
                                     "https://jobs.eu.lever.co/*", "https://jobs.ashbyhq.com/*"]
    assert "content_scripts" not in m and not {"tabs", "scripting", "cookies", "webRequest"} & set(m["permissions"])
    assert not any("runway" in h for h in m["host_permissions"])
    assert m["side_panel"]["default_path"] == "panel.html" and (ROOT / "extension/static/panel.html").exists()


def test_summary_has_what_the_popup_and_badge_need(container):
    c = container
    c.supervisor.run_cycle(apply=False)
    jid = c.db.list_jobs(limit=1)[0].id
    c.db._exec("UPDATE jobs SET status=:s WHERE id=:i", {"s": JobStatus.NEEDS_HUMAN.value, "i": jid})
    s = ext_client(c).get("/api/summary").json()
    assert set(s) >= {"agent_alive", "mode", "activity", "live", "dry_run", "available", "attention", "batch",
                      "last_discovery", "dashboard"}
    assert s["dry_run"] is True and s["live"] is False
    assert s["available"] == c.db.job_counts().get("queued_review", 0)
    assert s["attention"]["count"] == 1
    assert s["attention"]["items"][0]["job_id"] == jid and s["attention"]["items"][0]["kind"] == "verification"
    assert s["last_discovery"] is not None
    assert dashboard_client(c).get("/api/summary").status_code == 200  # the dashboard session works too


def test_extension_token_rules(container):
    c = container
    assert ext_client(c, token="wrong").get("/api/summary").status_code == 401
    assert ext_client(c, origin="chrome-extension://someotherextensionid").get("/api/summary").status_code == 403
    assert ext_client(c, origin="http://evil.example").get("/api/summary").status_code == 403
    assert ext_client(c, origin=None).get("/api/summary").status_code == 200  # Chrome sends no Origin on GET
    ok = ext_client(c)
    for path in ("/api/config", "/api/attention", "/api/profile", "/api/applications"):
        assert ok.get(path).status_code == 403, path  # the token opens only the extension's endpoints
    assert ok.post("/api/control", json={"action": "pause"}).status_code == 403
    assert ok.post("/api/apply", json={"ids": []}).status_code == 403
    assert ok.get("/api/explorer").status_code == 403
    assert c.supervisor.mode == "running"


def test_extension_control_is_narrow(container, submissions):
    c = container
    api = ext_client(c)
    assert api.post("/api/ext/control", json={"action": "pause"}).json()["mode"] == "paused"
    assert api.post("/api/ext/control", json={"action": "resume"}).json()["mode"] == "running"
    assert api.post("/api/ext/control", json={"action": "discover"}).status_code == 200
    assert c.db.get_state("discover_now") == "1"
    for a in ("emergency_stop", "stop", "run_now", "start"):
        assert api.post("/api/ext/control", json={"action": a}).status_code == 400, a
    assert submissions() == []


def test_native_host_protocol(container, monkeypatch, tmp_path):
    c = container
    cfg = tmp_path / "config.yaml"
    import yaml
    cfg.write_text(yaml.safe_dump({"data_dir": str(c.settings.data_path), "dashboard_port": 8765}))
    monkeypatch.setenv("INTERNPILOT_CONFIG", str(cfg))
    inp = io.BytesIO()
    for msg in ({"cmd": "hello"}, {"cmd": "nope"}):
        native_host.write_message(inp, msg)
    inp.seek(0)
    out = io.BytesIO()
    monkeypatch.setattr("sys.stdin", type("S", (), {"buffer": inp})())
    monkeypatch.setattr("sys.stdout", type("S", (), {"buffer": out})())
    assert native_host.main() == 0
    out.seek(0)
    hello, unknown = native_host.read_message(out), native_host.read_message(out)
    assert hello == {"ok": True, "base": "http://127.0.0.1:8765",
                     "token": load_secret(c.settings.data_path, ".extension_token")}
    assert unknown == {"ok": False, "error": "unknown command"}
    assert set(hello) == {"ok", "base", "token"}  # nothing else leaves the host
    tok = Path(c.settings.data_path) / ".extension_token"
    assert oct(tok.stat().st_mode & 0o777) == "0o600"


def test_native_host_rejects_oversized_messages():
    buf = io.BytesIO((10**6).to_bytes(4, "little") + b"{}")
    with pytest.raises(ValueError):
        native_host.read_message(buf)


# ------------------------------------------------------------------ side panel
def test_side_panel_lists_and_applies_with_the_dashboard_rules(container, submissions):
    c = container
    c.settings.matching.auto_queue = False
    c.supervisor.run_cycle(apply=False)
    api = ext_client(c)
    open_ = api.get("/api/ext/jobs").json()
    assert open_["total"] == c.db.job_counts().get("queued_review", 0) > 1
    assert set(open_["items"][0]) == {"id", "company", "title", "location", "score", "status", "ats", "posted_at",
                                      "priority", "cancelling"}  # no descriptions, explanations or application data
    assert api.get("/api/ext/jobs", params={"view": "eligible"}).json()["total"] >= open_["total"]
    assert api.get("/api/ext/jobs", params={"view": "everything"}).status_code == 400
    assert api.post("/api/ext/apply", json={}).status_code == 400
    assert api.post("/api/ext/apply", json={"ids": ["x"], "all": True}).status_code == 400
    pick = open_["items"][0]["id"]
    out = api.post("/api/ext/apply", json={"ids": [pick]}).json()
    assert out["count"] == 1 and out["live"] is False
    assert c.db.get_job(pick).status.value == "queued_auto"
    prev = api.post("/api/ext/apply", json={"all": True, "preview": True}).json()
    assert prev["count"] == open_["total"]  # the one just queued is still not applied to
    assert c.db.job_counts().get("queued_review", 0) == open_["total"] - 1  # a preview changes nothing
    assert api.post("/api/ext/apply", json={"all": True}).json()["count"] == open_["total"]
    assert c.db.job_counts().get("queued_review", 0) == 0
    assert submissions() == []  # queued only; the agent (in dry run) does the rest


GH_URL = "https://job-boards.greenhouse.io/acme/jobs/4242"


def gh_board(request):
    import httpx
    if request.url.path == "/v1/boards/acme/jobs":
        return httpx.Response(200, json={"jobs": [
            {"id": 4242, "title": "Embedded Software Intern (Summer 2027)", "absolute_url": GH_URL,
             "location": {"name": "Atlanta, GA"}, "company_name": "Acme Robotics",
             "content": "&lt;p&gt;Write C and Python for sensors.&lt;/p&gt;", "first_published": "2026-12-01T00:00:00Z"},
            {"id": 7, "title": "Office Manager", "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/7"}]})
    return httpx.Response(404)


def test_side_panel_adds_the_employer_posting_from_its_public_board(container, monkeypatch):
    import httpx

    from internpilot.dashboard import imports
    real = httpx.Client
    monkeypatch.setattr(imports.httpx, "Client", lambda **k: real(transport=httpx.MockTransport(gh_board)))
    api = ext_client(container)
    r = api.post("/api/ext/import", json={"url": GH_URL + "?utm_source=jobsite"})
    assert r.status_code == 200, r.text
    job = r.json()["job"]
    assert r.json()["added"] is True and job["company"] == "Acme Robotics" and job["status"] != "new"
    stored = container.db.get_job(job["id"])
    assert "imported" in stored.flags and stored.source == "import:greenhouse"
    again = api.post("/api/ext/import", json={"url": GH_URL}).json()
    assert again["added"] is False and again["job"]["id"] == job["id"]  # never a second copy
    for url, msg in (("https://app.joinrunway.io/jobs/123", "not a Greenhouse"),
                     ("https://acme.wd5.myworkdayjobs.com/en-US/careers/job/x", "Workday"),
                     ("https://job-boards.greenhouse.io/acme/jobs/9999", "no longer listed"),
                     ("javascript:alert(1)", "not a web link")):
        r = api.post("/api/ext/import", json={"url": url})
        assert r.status_code == 422 and msg in r.json()["detail"], (url, r.text)


@pytest.mark.parametrize("url,parsed", [
    ("https://job-boards.greenhouse.io/acme/jobs/4242?gh_src=x", ("greenhouse", "acme", "4242")),
    ("https://boards.greenhouse.io/embed/job_app?for=acme&token=4242", ("greenhouse", "acme", "4242")),
    ("https://jobs.lever.co/acme/0f1e-22/apply", ("lever", "acme", "0f1e-22")),
    ("https://jobs.ashbyhq.com/acme/9a8b-77/application", ("ashby", "acme", "9a8b-77")),
])
def test_posting_links_are_parsed(url, parsed):
    from internpilot.dashboard.imports import parse_posting
    assert parse_posting(url) == parsed


def test_side_panel_lists_verification_and_opens_the_guided_session(container):
    """Needs you: an application parked on a CAPTCHA shows in the side panel; Verify asks the agent to open it in its
    window, one window at a time, and the panel learns how it ended."""
    import time

    from internpilot.models import Application, AppStatus, Job

    c = container
    job = Job(source="test", external_id="v1", company="Clera", title="Product Engineer Intern", location="US",
              apply_url="https://jobs.ashbyhq.com/Clera/1/application", ats="ashby", status=JobStatus.NEEDS_HUMAN)
    c.db.save_job(job)
    app = Application(job_id=job.id, ats="ashby", status=AppStatus.NEEDS_HUMAN, dry_run=False,
                      error="reCAPTCHA image challenge after Submit: the application is filled and nothing was sent",
                      answers={"Name": "x", "Email": "y"},
                      evidence={"challenge": {"kind": "reCAPTCHA image challenge", "stage": "after_submit"}})
    c.db.save_application(app)
    other = Job(source="test", external_id="v2", company="Other", title="Intern", apply_url="https://x.example/2",
                status=JobStatus.QUEUED_REVIEW)
    c.db.save_job(other)
    api = ext_client(c)
    c.supervisor.heartbeat(force=True)
    out = api.get("/api/ext/attention").json()
    assert [i["job_id"] for i in out["items"]] == [job.id]
    item = out["items"][0]
    assert item["challenge"] == "reCAPTCHA image challenge" and item["stage"] == "after_submit"
    assert item["filled"] == 2 and item["kind"] == "verification" and out["session"] is None
    assert api.post("/api/ext/verify", json={"job_id": other.id}).status_code == 409
    assert api.post("/api/ext/verify", json={"job_id": "nope"}).status_code == 404
    c.db.set_state("human_session", "someone-else")
    assert api.post("/api/ext/verify", json={"job_id": job.id}).status_code == 409
    c.db.set_state("human_session", "")
    c.db.set_state("human_request", "someone-else")
    assert api.post("/api/ext/verify", json={"job_id": job.id}).status_code == 409
    assert dashboard_client(c).post(f"/api/jobs/{job.id}/action", json={"action": "human"}).status_code == 409
    assert c.db.get_state("human_request") == "someone-else"
    c.db.set_state("human_request", "")
    # The agent runs the guided session; here a stand-in that "submits" it.
    seen = []

    def runner(jid):
        seen.append(c.db.get_state("human_session"))
        c.db.set_job_status(jid, JobStatus.APPLYING, reason="test")
        c.db.set_job_status(jid, JobStatus.SUBMITTED, reason="test")

    c.supervisor.human_runner = runner
    assert api.post("/api/ext/verify", json={"job_id": job.id}).json()["ok"] is True
    assert c.db.get_state("human_request") == job.id
    c.supervisor._handle_human_requests()
    for _ in range(50):
        if c.db.get_state("human_session_last"):
            break
        time.sleep(0.05)
    assert seen == [job.id]
    out = api.get("/api/ext/attention").json()
    assert out["items"] == [] and out["session"] is None
    assert out["last"]["status"] == "submitted" and out["last"]["company"] == "Clera"
    c.db.set_state("agent_heartbeat", "0")
    stuck = Job(source="test", external_id="v3", company="Third", title="Intern", apply_url="https://x.example/3",
                status=JobStatus.NEEDS_HUMAN)
    c.db.save_job(stuck)
    assert api.post("/api/ext/verify", json={"job_id": stuck.id}).status_code == 503  # nobody to open the window
