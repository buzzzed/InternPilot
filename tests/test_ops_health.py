"""Operations: the admin health report, its notifications, crash tracking, memory admission and the sandbox launcher.

Synthetic accounts only; no agent is started (subprocesses here are tiny stand-ins)."""
from __future__ import annotations

import json
import subprocess
import sys
import time

import pytest
from test_gateway import KEY, invite, make_admin, register

from internpilot import sandbox
from internpilot.db import Database
from internpilot.gateway import cells as cells_mod
from internpilot.gateway.cells import Cell
from internpilot.gateway.server import create_app
from internpilot.llm import provider_error_kind


@pytest.fixture()
def beta(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    app = create_app(tmp_path, KEY, "https://testserver", start_background=False)
    admin, _ = make_admin(app)
    user = register(app, invite(admin)["token"], "student@example.org").get("/gw/me").json()["user"]
    return app, admin, user["id"], tmp_path


def cards(rep):
    return {c["key"]: c for c in rep["cards"]}


def test_health_report_is_honest_without_evidence(beta):
    app, admin, uid, root = beta
    r = admin.get("/gw/admin/health")
    assert r.status_code == 200, r.text
    c = cards(r.json())
    assert c["backups"]["status"] == "unknown"           # no backup report yet: never shown as healthy
    assert c["applications"]["status"] == "unknown"      # nothing attempted
    assert c["ai"]["status"] == "degraded"               # a beta user exists but no platform key
    assert "ANTHROPIC_API_KEY" in c["ai"]["action"]
    assert c["email"]["status"] == "degraded"            # SMTP not set up
    assert {x["status"] for x in r.json()["cards"]} <= {"healthy", "degraded", "unavailable", "unknown"}
    # The page holds aggregates only: no account email anywhere in it.
    assert "student@example.org" not in r.text and "owner@example.org" not in r.text


def test_health_requires_the_admin(beta):
    app, admin, uid, root = beta
    from test_gateway import client
    assert client(app).get("/gw/admin/health").status_code == 401


def test_backups_card_follows_the_status_file(beta):
    app, admin, uid, root = beta
    now = time.time()
    path = root / ".backup_status.json"
    path.write_text(json.dumps({"last_ok_at": now - 3600, "offsite_at": now - 86400, "restore_drill_ok_at": now - 86400}))
    assert cards(admin.get("/gw/admin/health").json())["backups"]["status"] == "healthy"
    path.write_text(json.dumps({"last_ok_at": now - 3600}))   # never copied off the server
    b = cards(admin.get("/gw/admin/health").json())["backups"]
    assert b["status"] == "degraded" and "pull_backups" in b["action"]
    path.write_text(json.dumps({"last_ok_at": now - 7200, "last_failed_at": now - 60, "last_error": "disk full"}))
    assert cards(admin.get("/gw/admin/health").json())["backups"]["status"] == "unavailable"
    path.write_text(json.dumps({"last_ok_at": now - 3 * 86400, "offsite_at": now, "restore_drill_ok_at": now}))
    assert cards(admin.get("/gw/admin/health").json())["backups"]["status"] == "degraded"


def test_account_signals_show_outcomes_queue_and_ai_state(beta):
    app, admin, uid, root = beta
    cells = app.state.cells
    db = Database(str(cells.folder(uid) / "internpilot.db"))
    try:
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() - 600))
        with db.engine.begin() as conn:
            from internpilot.schema import applications, jobs
            conn.execute(jobs.insert(), [{"id": f"j{i}", "status": "queued_auto", "updated_at": stamp} for i in range(3)])
            conn.execute(applications.insert(), [{"job_id": "a", "status": s, "started_at": stamp}
                                                 for s in ("dry_run_ok", "dry_run_ok", "failed", "needs_input")])
        db.set_state("llm_health", json.dumps({"ok_at": time.time() - 30, "configured": True}))
    finally:
        db.close()
    c = cards(admin.get("/gw/admin/health").json())
    assert c["queue"]["facts"]["queued"] == 3
    assert c["applications"]["status"] == "healthy"
    assert c["applications"]["facts"]["last_7_days"] == {"filled (practice run)": 2, "failed": 1,
                                                          "waiting for the person": 1}
    # a recent provider failure after the last success is reported with its kind and what to do
    db = Database(str(cells.folder(uid) / "internpilot.db"))
    try:
        db.set_state("llm_health", json.dumps({"ok_at": time.time() - 300, "error_at": time.time() - 10,
                                               "error": "no_credit", "errors": 1}))
    finally:
        db.close()
    ai = cards(admin.get("/gw/admin/health").json())["ai"]
    assert ai["status"] == "unavailable" and "credit" in ai["action"].lower()


def test_notifications_on_change_recovery_and_not_repeated(beta):
    app, admin, uid, root = beta
    health = app.state.health
    path = root / ".backup_status.json"
    now = time.time()
    path.write_text(json.dumps({"last_ok_at": now - 7200, "last_failed_at": now - 60}))
    raised = health.notify(health.report())
    assert [a["key"] for a in raised if a["key"] == "backups"] == ["backups"]
    alerts = [m for m in admin.get("/gw/admin/outbox").json() if m["subject"].startswith("InternPilot: ")]
    assert alerts and all("Backups" in m["subject"] and m["to_addr"] == "owner@example.org" for m in alerts)
    assert not [a for a in health.notify(health.report()) if a["key"] == "backups"]      # unchanged: no repeat
    path.write_text(json.dumps({"last_ok_at": now, "offsite_at": now, "restore_drill_ok_at": now}))
    rec = [a for a in health.notify(health.report()) if a["key"] == "backups"]
    assert rec and rec[0]["kind"] == "recovered"
    assert admin.get("/gw/admin/health").json()["alerts"][0]["kind"] in ("recovered", "degraded", "unavailable")


def test_unexpected_exits_are_recorded_and_pause_background_runs(beta, monkeypatch):
    app, admin, uid, root = beta
    cells = app.state.cells
    started = []
    monkeypatch.setattr(cells, "get", lambda u, reason="visit", wait_s=60: started.append(u["id"]))
    monkeypatch.setattr(cells, "pending_work", lambda _uid: 1)
    for _ in range(3):
        proc = subprocess.Popen([sys.executable, "-c", "import sys; sys.exit(3)"])
        proc.wait()
        cells.cells[uid] = Cell(uid, 1, "s", proc)
        cells.tick()
    crashes = [e for e in cells.events if e["kind"] == "crashed"]
    assert len(crashes) == 3 and crashes[0]["detail"] == "exit code 3" and crashes[0]["account"] == uid[:6]
    assert cells.crashing(uid)
    time.sleep(0.2)
    assert uid not in started                       # no background restart while it keeps crashing
    agents = cards(admin.get("/gw/admin/health").json())["agents"]
    assert agents["status"] == "degraded" and agents["facts"]["unexpected_stops_1h"] == 3


def test_memory_admission(beta, monkeypatch):
    app, admin, uid, root = beta
    cells = app.state.cells
    monkeypatch.setattr(cells_mod, "memory_headroom_mb", lambda: 100.0)
    assert not cells._make_room(uid, "scheduled")           # background run waits for memory
    assert any(e["kind"] == "refused" for e in cells.events)
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)
    try:
        cells.cells["x" * 32] = Cell("x" * 32, 1, "s", other, reason="scheduled")
        assert cells._make_room(uid, "visit")               # a visit makes a background run give way
        assert "x" * 32 not in cells.cells
    finally:
        other.kill()
    monkeypatch.setattr(cells_mod, "memory_headroom_mb", lambda: 5000.0)
    assert cells._make_room(uid, "scheduled")


def test_sandbox_launcher_runs_and_sets_limits(tmp_path):
    out = subprocess.run([sys.executable, "-m", "internpilot.sandbox", "--rw", str(tmp_path), "--max-file-mb", "64",
                          "--", sys.executable, "-c",
                          "import os,resource;print(os.environ['INTERNPILOT_SANDBOX'], "
                          "resource.getrlimit(resource.RLIMIT_CORE)[0], resource.getrlimit(resource.RLIMIT_FSIZE)[0])"],
                         capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    mode, core, fsize = out.stdout.split()
    assert core == "0" and int(fsize) == 64 * 1024 * 1024
    assert mode == ("none" if sandbox.landlock_abi() < 1 else f"landlock-{sandbox.landlock_abi()}")


@pytest.mark.skipif(sandbox.landlock_abi() > 0, reason="this machine has Landlock")
def test_sandbox_refuses_to_run_unconfined_when_required(tmp_path):
    out = subprocess.run([sys.executable, "-m", "internpilot.sandbox", "--require", "--rw", str(tmp_path), "--",
                          sys.executable, "-c", "print('ran')"], capture_output=True, text=True, timeout=30)
    assert out.returncode == 70 and "ran" not in out.stdout


@pytest.mark.skipif(sandbox.landlock_abi() < 1, reason="needs Linux with Landlock (see scripts/isolation_check.py)")
def test_sandbox_blocks_other_folders(tmp_path):
    mine, theirs = tmp_path / "a", tmp_path / "b"
    mine.mkdir()
    theirs.mkdir()
    (theirs / "secret").write_text("x")
    out = subprocess.run([sys.executable, "-m", "internpilot.sandbox", "--require", "--rw", str(mine), "--",
                          sys.executable, "-c", f"open('{theirs / 'secret'}').read()"],
                         capture_output=True, text=True, timeout=30)
    assert out.returncode != 0 and "PermissionError" in out.stderr


@pytest.mark.parametrize(("exc", "kind"), [
    (type("APIStatusError", (Exception,), {"status_code": 400, "message": "Your credit balance is too low"})(), "no_credit"),
    (type("RateLimitError", (Exception,), {"status_code": 429, "message": "slow down"})(), "rate_limited"),
    (type("APIConnectionError", (Exception,), {})(), "unreachable"),
    (type("InternalServerError", (Exception,), {"status_code": 529, "message": "overloaded"})(), "provider_outage"),
    (type("AuthenticationError", (Exception,), {"status_code": 401, "message": "bad key"})(), "invalid_key"),
])
def test_provider_errors_are_classified_without_their_text(exc, kind):
    assert provider_error_kind(exc) == kind


def test_agents_winding_down_still_count_and_block_a_second_agent(beta, monkeypatch):
    """A stopped agent keeps its memory and its folder's lock until it exits: capacity and restarts respect that."""
    app, admin, uid, root = beta
    cells = app.state.cells
    monkeypatch.setattr(cells_mod, "memory_headroom_mb", lambda: 5000.0)
    cells.store.set_setting("max_running_agents", 1)
    # an agent that takes a few seconds to wind down after SIGTERM
    slow = subprocess.Popen([sys.executable, "-c", "import signal,time\n"
                             "signal.signal(signal.SIGTERM, lambda *a: (time.sleep(2), exit(0)))\ntime.sleep(60)"],
                            start_new_session=True)
    time.sleep(0.5)
    cells.cells["y" * 32] = Cell("y" * 32, 1, "s", slow, reason="scheduled")
    cells.stop("y" * 32, "test")
    assert not cells._make_room(uid, "scheduled")          # its slot isn't free until it has exited
    slow.wait(10)
    time.sleep(0.3)
    assert cells._make_room(uid, "scheduled")
    # The same person's next agent waits for their old one instead of colliding with it on the folder lock.
    again = subprocess.Popen([sys.executable, "-c", "import signal,time\n"
                              "signal.signal(signal.SIGTERM, lambda *a: (time.sleep(1), exit(0)))\ntime.sleep(60)"],
                             start_new_session=True)
    time.sleep(0.5)
    cells.cells[uid] = Cell(uid, 1, "s", again)
    cells.stop(uid, "test")
    monkeypatch.setattr(cells, "_spawn", lambda *a, **k: (_ for _ in ()).throw(AssertionError("spawned too early"))
                        if again.poll() is None else (_ for _ in ()).throw(RuntimeError("spawned after exit")))
    with pytest.raises(RuntimeError, match="spawned after exit"):
        cells.get(cells.store.user(uid), "visit", wait_s=10)
