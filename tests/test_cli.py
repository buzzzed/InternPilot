"""Phase 5: the unified command line, the single-instance lock, and structured (redacted) logging."""
import json
import logging
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from internpilot import cli
from internpilot.db import Database
from internpilot.events import Redactor
from internpilot.logjson import set_redactor, setup_logging

ROOT = Path(__file__).resolve().parent.parent
pytestmark = pytest.mark.timeout(240)


@pytest.fixture
def cfg(settings, tmp_path, reset_portal):
    """A config file pointing at a throwaway data dir and the simulated portal."""
    data = {"data_dir": settings.data_dir, "profile_path": settings.profile_path, "db_path": settings.db_path,
            "llm": {"provider": "none"}, "matching": {"embedder": "hashing", "auto_queue": True},  # autonomous mode
            "discovery": {"fixture_url": f"{reset_portal}/api/jobs", "interval_minutes": 60, "directory": False,
                          "community": False},
            "application": {"resume_path": settings.application.resume_path, "dry_run": True, "auto_submit": True,
                            "min_seconds_between": 0, "per_host_start_seconds": 0}}
    p = tmp_path / "config.yaml"
    p.write_text(yaml.safe_dump(data))
    return str(p)


@pytest.fixture(autouse=True)
def _restore_logging():
    root = logging.getLogger()
    before = list(root.handlers), root.level
    yield
    for h in [h for h in root.handlers if h not in before[0]]:
        root.removeHandler(h)
        h.close()
    root.setLevel(before[1])
    set_redactor(Redactor())


@pytest.mark.parametrize("old,new", [
    (["--autonomous"], ["start"]),
    (["--autonomous", "--no-dashboard", "--config", "c.yaml"], ["start", "--no-dashboard", "--config", "c.yaml"]),
    (["--config", "c.yaml", "--once"], ["start", "--once", "--config", "c.yaml"]),
    (["--demo", "--no-dashboard"], ["demo", "--no-dashboard"]),
    (["--apply", "abc", "--live"], ["apply", "abc", "--live"]),
    (["--assist"], ["assist"]),
    (["--assist", "j1", "--dry-run"], ["assist", "j1", "--dry-run"]),
    (["--stop"], ["shutdown"]),
    (["--dashboard"], ["dashboard"]),
    (["--recheck"], ["recheck"]),
])
def test_legacy_flags_map_to_subcommands(old, new):
    assert cli.translate_legacy(old) == new
    cli.parser().parse_args(new)  # and the result parses


def test_legacy_demo_runs(monkeypatch, tmp_path):
    """Regression: `main.py --demo` crashed with UnboundLocalError (a function-local import shadowed `build`)."""
    monkeypatch.setattr(cli.tempfile, "tempdir", str(tmp_path))  # where the demo makes its data dir
    sys.path.insert(0, str(ROOT))
    import main

    assert main.main(["--demo", "--no-dashboard"]) == 0
    (demo,) = tmp_path.glob("internpilot-demo-*")
    db = Database(str(demo / "demo.db"))
    assert db.job_counts().get("submitted", 0) >= 1  # simulated portal only


def test_status_pause_resume_stop(cfg, settings, capsys):
    assert cli.main(["status", "--config", cfg]) == 0
    out = capsys.readouterr().out
    assert "not running" in out and "DRY RUN" in out
    db = Database(settings.db_path)
    assert cli.main(["pause", "--config", cfg]) == 0
    assert db.get_state("mode") == "paused"
    assert cli.main(["stop", "--config", cfg]) == 0
    assert db.get_state("mode") == "stopped" and db.get_state("halt_inflight") == "1"
    assert cli.main(["resume", "--config", cfg]) == 0
    assert db.get_state("mode") == "running" and db.get_state("halt_inflight") == "0"
    assert cli.main(["shutdown", "--config", cfg]) == 0
    assert (Path(settings.data_dir) / "STOP").exists()
    assert cli.main(["resume", "--config", cfg]) == 0
    assert not (Path(settings.data_dir) / "STOP").exists()


def test_start_once_is_a_dry_run(cfg, settings, submissions):
    """The single-command path end to end: discover, score, fill applications; nothing is submitted."""
    assert cli.main(["start", "--once", "--no-dashboard", "--skip-build", "--config", cfg]) == 0
    counts = Database(settings.db_path).job_counts()
    assert counts.get("dry_run_ok", 0) >= 1, counts
    assert counts.get("submitted", 0) == 0 and submissions() == []
    log = Path(settings.data_dir) / "logs" / "internpilot.jsonl"
    lines = [json.loads(x) for x in log.read_text().splitlines()]
    assert any(x["logger"] == "internpilot.cli" and "DRY RUN" in x["msg"] for x in lines)
    assert any(x["logger"] == "internpilot.audit" and x.get("agent") == "application" for x in lines)


def test_start_applies_to_nothing_unless_chosen(cfg, settings, submissions):
    """Default (auto_queue false): starting discovers and scores, but no application is opened for anything the
    person did not pick, however high it scores."""
    raw = yaml.safe_load(Path(cfg).read_text())
    raw["matching"]["auto_queue"] = False
    Path(cfg).write_text(yaml.safe_dump(raw))
    assert cli.main(["start", "--once", "--no-dashboard", "--skip-build", "--config", cfg]) == 0
    db = Database(settings.db_path)
    counts = db.job_counts()
    assert counts.get("queued_review", 0) >= 1 and not counts.get("queued_auto") and not counts.get("dry_run_ok")
    assert db.list_applications(limit=10) == [] and submissions() == []


def test_one_agent_per_data_dir(tmp_path):
    with cli.agent_lock(tmp_path), pytest.raises(SystemExit, match="already running"), cli.agent_lock(tmp_path):
        pass
    with cli.agent_lock(tmp_path):  # released on exit
        pass


def test_lock_released_when_the_holder_is_killed(tmp_path):
    code = (f"import sys,time; sys.path.insert(0, {str(ROOT)!r}); from internpilot.cli import agent_lock\n"
            f"with agent_lock(__import__('pathlib').Path({str(tmp_path)!r})):\n"
            " print('held', flush=True); time.sleep(60)")
    p = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
    try:
        assert p.stdout.readline().strip() == "held"
        with pytest.raises(SystemExit):
            with cli.agent_lock(tmp_path):
                pass
        p.kill()  # SIGKILL: no cleanup code runs
        p.wait(10)
        with cli.agent_lock(tmp_path):
            pass
    finally:
        if p.poll() is None:
            p.kill()


def test_json_logs_are_structured_and_redacted(tmp_path, db):
    path = setup_logging("INFO", json_console=False, log_dir=tmp_path)
    set_redactor(Redactor(["Alex Rivera-Moss"]))
    log = logging.getLogger("internpilot.test")
    log.info("Typed alex@example.edu for Alex Rivera-Moss", extra={"job_id": "j1", "api_key": "sk-live-123"})
    db.log("Submitted with token=abcdef123456&x=1", "application", job_id="j2")
    try:
        raise ValueError("call 404-555-0123")
    except ValueError:
        log.exception("boom")
    for h in logging.getLogger().handlers:
        h.flush()
    recs = [json.loads(x) for x in path.read_text().splitlines()]
    first = next(r for r in recs if r["logger"] == "internpilot.test" and r["level"] == "info")
    assert first["msg"] == "Typed [email] for [redacted]" and first["job_id"] == "j1"
    assert first["api_key"] == "[redacted]"
    audit = next(r for r in recs if r["logger"] == "internpilot.audit")
    assert audit["agent"] == "application" and audit["job_id"] == "j2" and "abcdef123456" not in audit["msg"]
    err = next(r for r in recs if r["level"] == "error")
    assert "ValueError" in err["exc"] and "404-555-0123" not in err["exc"]
    assert all(r["ts"].endswith("Z") for r in recs)


def test_log_file_rotates(tmp_path):
    path = setup_logging("INFO", json_console=False, log_dir=tmp_path, file_bytes=2000, backups=2)
    log = logging.getLogger("internpilot.test")
    for i in range(200):
        log.info("line %d %s", i, "x" * 50)
    files = sorted(p.name for p in tmp_path.iterdir())
    assert files == ["internpilot.jsonl", "internpilot.jsonl.1", "internpilot.jsonl.2"]
    assert path.stat().st_size <= 2000


def test_doctor_reports(cfg, capsys):
    rc = cli.main(["doctor", "--config", cfg])
    out = capsys.readouterr().out
    assert "Database" in out and "Submission mode: DRY RUN" in out
    assert rc in (0, 1)


def test_a_missing_profile_is_a_new_account(tmp_path):
    """No profile yet: the agent still starts (My Profile creates it from a resume) with an empty profile, and
    nothing about the person is assumed."""
    from internpilot.config import load_settings

    p = tmp_path / "c.yaml"
    p.write_text(yaml.safe_dump({"data_dir": str(tmp_path), "profile_path": str(tmp_path / "missing.yaml"),
                                 "db_path": str(tmp_path / "x.db")}))
    s = load_settings(str(p))
    assert cli._need_profile(s) is True
    c = cli._build(s)
    assert c.profile.p.personal.email == "" and c.profile.p.work_authorization.authorized_us is None
    assert not (tmp_path / "missing.yaml").exists()  # nothing written until the person saves something


def test_module_entry_point_help():
    out = subprocess.run([sys.executable, "-m", "internpilot", "--help"], capture_output=True, text=True, cwd=ROOT,
                         timeout=60)
    assert out.returncode == 0 and "start" in out.stdout and "doctor" in out.stdout
