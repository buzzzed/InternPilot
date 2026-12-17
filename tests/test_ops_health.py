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


def test_an_agent_cannot_break_the_health_page_with_its_own_values(beta):
    """Everything in an account's database is written by its agent: bad types and unknown words are dropped."""
    app, admin, uid, root = beta
    db = Database(str(app.state.cells.folder(uid) / "internpilot.db"))
    try:
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() - 600))
        with db.engine.begin() as conn:
            from internpilot.schema import applications
            conn.execute(applications.insert(), [{"job_id": "a", "status": "<b>Acme rejected you</b>",
                                                  "started_at": stamp}])
        db.set_state("llm_health", json.dumps({"ok_at": "x", "error_at": [1], "error": "Jane Doe's key sk-123",
                                               "errors": "many"}))
    finally:
        db.close()
    r = admin.get("/gw/admin/health")
    assert r.status_code == 200
    assert "Acme" not in r.text and "Jane" not in r.text and "sk-123" not in r.text
    db = Database(str(app.state.cells.folder(uid) / "internpilot.db"))
    try:
        db.set_state("llm_health", json.dumps({"ok_at": 1, "error_at": time.time() - 5, "error": "Jane Doe"}))
    finally:
        db.close()
    r = admin.get("/gw/admin/health")
    assert r.status_code == 200 and "Jane" not in r.text


def test_gateway_never_writes_through_a_link_an_agent_planted(beta, tmp_path):
    app, admin, uid, root = beta
    victim = tmp_path / "someone-else.yaml"
    victim.write_text("name: someone else\n")
    d = app.state.cells.folder(uid)
    cfg = d / "config.yaml"
    cfg.unlink()
    cfg.symlink_to(victim)
    app.state.cells._fix_paths(d)  # rewrites this account's own config
    assert victim.read_text() == "name: someone else\n"
    assert not cfg.is_symlink()
    log = d / "agent.log"
    log.unlink(missing_ok=True)
    log.symlink_to(victim)
    with pytest.raises(OSError):
        cells_mod._open_log(log)
    assert victim.read_text() == "name: someone else\n"


def test_scoring_stops_between_batches_on_shutdown(settings, db, profile_agent):
    """A new account's first pass embeds thousands of postings: a shutdown must not wait for all of them."""
    from datetime import datetime, timedelta, timezone

    from internpilot.agents.matching import MatchingAgent
    from internpilot.models import Job, JobStatus

    desc = ("We are looking for a software engineering intern to build backend services in Python and SQL. "
            "Open to students pursuing a BS in Computer Science or Computer Engineering. " * 2)
    for i in range(10):
        db.save_job(Job(source="t", company=f"Co{i}", title=f"Software Engineering Intern {i}",
                          location="San Francisco, CA", description=desc, apply_url=f"https://x/{i}",
                          posted_at=datetime.now(timezone.utc) - timedelta(days=1)))
    m = MatchingAgent(settings, db, profile_agent, llm=None)
    m.SCORE_BATCH = 3
    batches: list[int] = []
    real = m.prepare

    def prepare(jobs):
        batches.append(len(jobs))
        real(jobs)

    m.prepare = prepare  # type: ignore[method-assign]
    m.stopping = lambda: len(batches) >= 1
    m.score_pending()
    assert batches == [3]
    assert len(db.list_jobs(status=JobStatus.NEW.value)) == 10  # nothing half-scored: all wait for the next start
    m.stopping = lambda: False
    m.score_pending()
    assert not db.list_jobs(status=JobStatus.NEW.value)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the launcher supervises on Linux only")
def test_launcher_kills_processes_that_left_the_group(tmp_path):
    """An agent that calls setsid() leaves the group the gateway signals; the launcher still kills it on exit."""
    pidfile = tmp_path / "pid"
    code = ("import os,subprocess,sys;"
            "p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(300)'],start_new_session=True);"
            f"open({str(pidfile)!r},'w').write(str(p.pid))")
    out = subprocess.run([sys.executable, "-m", "internpilot.sandbox", "--rw", str(tmp_path), "--", sys.executable,
                          "-c", code], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    pid = int(pidfile.read_text())
    deadline = time.time() + 5
    while time.time() < deadline:
        try:
            with open(f"/proc/{pid}/stat") as f:
                if f.read().rsplit(")", 1)[1].split()[0] == "Z":
                    break
        except FileNotFoundError:
            break
        time.sleep(0.1)
    else:
        raise AssertionError("a process that left the group outlived the launcher")


def test_the_catalog_index_exists_when_an_agent_starts(beta):
    """Agents may write only the catalog's -shm index, a rule fixed at start: the gateway keeps it present."""
    import sqlite3

    app, admin, uid, root = beta
    cells = app.state.cells
    cells.catalog_db.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(cells.catalog_db)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE IF NOT EXISTS jobs (id TEXT)")
    con.commit()
    con.close()  # the last connection: SQLite removes -shm, as when the crawler restarts
    shm = cells.catalog_db.parent / (cells.catalog_db.name + "-shm")
    assert not shm.exists()
    assert cells._catalog_files() == [str(shm)]
    assert shm.exists()


def test_ai_card_follows_the_chosen_provider(beta, monkeypatch):
    app, admin, uid, root = beta
    monkeypatch.setenv("INTERNPILOT_LLM_PROFILE", "openai")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "synthetic")      # the wrong provider's key doesn't count
    c = cards(admin.get("/gw/admin/health").json())["ai"]
    assert c["status"] == "degraded" and "OPENAI_API_KEY" in c["action"]
    assert c["facts"]["provider"] == "openai" and c["facts"]["keys_present"] == ["anthropic"]
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic")
    c = cards(admin.get("/gw/admin/health").json())["ai"]
    assert c["status"] != "degraded" and c["facts"]["platform_key"] is True


def test_a_finished_background_run_frees_its_slot(beta, monkeypatch):
    """Measured 2026-12-17: background work took 27 s median but held a slot 15 minutes. Now it frees it."""
    app, admin, uid, root = beta
    cells = app.state.cells
    monkeypatch.setattr(cells_mod, "memory_headroom_mb", lambda: 5000.0)
    db = cells.folder(uid) / "internpilot.db"
    db.parent.mkdir(parents=True, exist_ok=True)

    def state(**kv):
        import sqlite3
        con = sqlite3.connect(db)
        con.execute("CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT)")
        con.execute("CREATE TABLE IF NOT EXISTS jobs (status TEXT, next_attempt_at TEXT)")
        for k, v in kv.items():
            con.execute("INSERT OR REPLACE INTO state VALUES (?, ?)", (k, v))
        con.commit()
        con.close()

    def run(reason, visited=False):
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
        cell = Cell(uid, 1, "s", proc, reason=reason)
        cell.started -= 300
        cell.last_used = cell.started + (200 if visited else 0)
        cells.cells[uid] = cell
        return proc

    now = time.time()
    state(activity="applying", last_cycle=str(now - 120))       # still working: kept
    p = run("scheduled")
    cells.tick()
    assert uid in cells.cells
    state(activity="idle", last_cycle=str(now - 120))           # finished two minutes ago, nothing queued: freed
    cells.tick()
    assert uid not in cells.cells
    p.kill()
    p = run("scheduled", visited=True)                          # the person opened it meanwhile: their session stays
    cells.tick()
    assert uid in cells.cells
    cells.cells.pop(uid)
    p.kill()
