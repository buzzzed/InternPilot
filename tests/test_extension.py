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
    assert sorted(m["permissions"]) == ["alarms", "nativeMessaging", "notifications", "storage"]
    assert m["host_permissions"] == ["http://127.0.0.1:8765/*"]
    assert "content_scripts" not in m and "tabs" not in m["permissions"]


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
        assert ok.get(path).status_code == 403, path  # the token opens only the extension's two endpoints
    assert ok.post("/api/control", json={"action": "pause"}).status_code == 403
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
