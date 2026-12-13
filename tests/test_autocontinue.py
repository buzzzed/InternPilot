"""scripts/autocontinue.py: zero-token detection of sessions a usage limit stopped (synthetic transcripts only)."""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import time
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location("autocontinue", Path(__file__).parents[1] / "scripts" / "autocontinue.py")
ac = importlib.util.module_from_spec(SPEC)  # type: ignore[arg-type]
sys.modules["autocontinue"] = ac
SPEC.loader.exec_module(ac)  # type: ignore[union-attr]

HOST = "local_00000000-0000-0000-0000-000000000001"
CLI = "11111111-2222-3333-4444-555555555555"


def msg(kind: str, **extra) -> str:
    return json.dumps({"type": kind, "timestamp": "2026-12-13T07:00:00Z", "message": {"content": "x"}, **extra})


def limit_msg(resets_at: float) -> str:
    return msg("assistant", apiError="usage_limit_reached",
               apiErrorParams={"rate_limit_info": {"resetsAt": resets_at, "rateLimitType": "five_hour"}})


@pytest.fixture
def env(tmp_path, monkeypatch):
    claude = tmp_path / "claude"
    (claude / "sessions").mkdir(parents=True)
    (claude / "projects" / "-tmp-repo").mkdir(parents=True)
    monkeypatch.setattr(ac, "CLAUDE", claude)
    monkeypatch.setenv("AUTOCONTINUE_REGISTRY", str(tmp_path / "registry.json"))

    def write(lines: list[str], live: str | None = "idle") -> None:
        (claude / "projects" / "-tmp-repo" / f"{CLI}.jsonl").write_text("\n".join(lines) + "\n")
        proc = claude / "sessions" / "1.json"
        if live:
            proc.write_text(json.dumps({"pid": os.getpid(), "sessionId": CLI, "hostSessionId": HOST,
                                        "status": live, "startedAt": 1}))
        elif proc.exists():
            proc.unlink()

    ac.save({"tasks": {"t": {"session": HOST, "cli_session": CLI, "status": "active", "watchdog": True}}})
    return write


def due() -> list[dict]:
    reg, out = ac.load(), []
    for name, task in reg["tasks"].items():
        ok, why = ac.evaluate(task, ac.live_processes(), time.time())
        if ok:
            out.append({"task": name, "why": why})
    return out


def test_limit_stop_is_due_only_after_reset_and_grace(env):
    env([msg("user"), limit_msg(time.time() + 600)])
    assert due() == []
    env([msg("user"), limit_msg(time.time() - 10 * 60)])  # live with watchdog: its own cron goes first
    assert due() == []
    env([msg("user"), limit_msg(time.time() - 50 * 60)])
    assert [d["task"] for d in due()] == ["t"]


def test_dead_process_is_nudged_after_short_grace(env):
    env([msg("user"), limit_msg(time.time() - 10 * 60)], live=None)
    assert [d["task"] for d in due()] == ["t"]


def test_resumed_busy_finished_or_recently_nudged_sessions_are_left_alone(env):
    old = time.time() - 3600
    env([limit_msg(old), msg("user"), msg("assistant")])  # the watchdog already resumed it
    assert due() == []
    env([msg("user"), limit_msg(old)], live="busy")
    assert due() == []
    env([msg("user"), limit_msg(old)])
    reg = ac.load()
    reg["tasks"]["t"]["last_nudge_at"] = time.time() - 60
    ac.save(reg)
    assert due() == []
    reg["tasks"]["t"].update(status="done", last_nudge_at=0)
    ac.save(reg)
    assert due() == []


def test_due_command_marks_nudges_so_they_are_not_repeated(env, capsys):
    env([msg("user"), limit_msg(time.time() - 3600)])
    ac.cmd_due(ac.parser().parse_args(["due", "--json", "--mark"]))
    first = json.loads(capsys.readouterr().out)
    assert [d["task"] for d in first["due"]] == ["t"] and "finish --task t" in first["due"][0]["message"]
    ac.cmd_due(ac.parser().parse_args(["due", "--json", "--mark"]))
    assert json.loads(capsys.readouterr().out)["due"] == []


def test_sidechain_messages_do_not_hide_the_limit(env):
    env([msg("user"), limit_msg(time.time() - 3600), msg("assistant", isSidechain=True)])
    assert [d["task"] for d in due()] == ["t"]
