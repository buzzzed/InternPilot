"""Resume InternPilot work that a Claude usage limit interrupted, without spending tokens to wait.

A session registers its task when it starts long work and finishes it when the work is done or canceled:

    python scripts/autocontinue.py register --task design-refinement --session local_... \
        --objective "..." [--remaining "..."]          # worktree and branch default to the current checkout
    python scripts/autocontinue.py checkpoint --task design-refinement --remaining "..." --validation "..."
    python scripts/autocontinue.py finish --task design-refinement [--canceled]
    python scripts/autocontinue.py status              # what is registered and what each session is doing
    python scripts/autocontinue.py due [--json] [--mark]  # sessions to nudge now (used by the scheduled backstop)

Detection reads only local files, so it costs no tokens: `~/.claude/sessions/<pid>.json` (live desktop
processes, mapping the app's `local_...` id to the CLI session id) and the session transcript under
`~/.claude/projects/`. A session is *due* when its last message is the synthetic "You've hit your ... limit"
reply (`apiError: usage_limit_reached`), its `resetsAt` has passed by the grace period, it is not busy, its
task is still active, and it was not nudged in the last 30 minutes. The registry lives in the main checkout's
git-ignored `.continuation/registry.json`, so every worktree sees the same one. AGENTS.md has the protocol.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

CLAUDE = Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home() / ".claude"))
NUDGE_SPACING_S = 30 * 60
GRACE_WITH_WATCHDOG_S = 45 * 60  # in-session cron fires every 20 min (+ up to 10 min jitter); let it go first
GRACE_WITHOUT_WATCHDOG_S = 5 * 60
NUDGE_TEXT = (
    "[autocontinue] The usage limit that stopped this session has reset. Continue the registered InternPilot task "
    "`{task}` from where it stopped: run `.venv/bin/python scripts/check_records.py` and `git status`, re-read your "
    "last steps, then carry on. If the task is already done or canceled, run `.venv/bin/python scripts/autocontinue.py "
    "finish --task {task}` (add --canceled if so), delete your watchdog with CronDelete and stop. Do not start new "
    "sessions for this."
)


def main_checkout() -> Path:
    out = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
                         cwd=Path(__file__).resolve().parent, capture_output=True, text=True, check=True)
    return Path(out.stdout.strip()).parent


def registry_path() -> Path:
    override = os.environ.get("AUTOCONTINUE_REGISTRY")
    return Path(override) if override else main_checkout() / ".continuation" / "registry.json"


def load() -> dict:
    p = registry_path()
    return json.loads(p.read_text()) if p.exists() else {"tasks": {}}


def save(reg: dict) -> None:
    p = registry_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(reg, indent=2, sort_keys=True) + "\n")
    tmp.replace(p)


def live_processes() -> dict[str, dict]:
    """local_... id -> the newest live desktop process record for it."""
    found: dict[str, dict] = {}
    for f in (CLAUDE / "sessions").glob("*.json"):
        try:
            d = json.loads(f.read_text())
            os.kill(int(d["pid"]), 0)
        except (OSError, ValueError, KeyError, json.JSONDecodeError):
            continue
        host = d.get("hostSessionId")
        if host and d.get("startedAt", 0) >= found.get(host, {}).get("startedAt", 0):
            found[host] = d
    return found


def transcript(cli_id: str | None) -> Path | None:
    if not cli_id:
        return None
    hits = sorted((CLAUDE / "projects").glob(f"*/{cli_id}.jsonl"), key=lambda p: p.stat().st_mtime)
    return hits[-1] if hits else None


@dataclass
class Tail:
    limited: bool = False
    resets_at: float = 0.0
    limit_type: str = ""
    last_at: str = ""


def read_tail(path: Path | None, max_bytes: int = 400_000) -> Tail:
    """The state of the last user/assistant message in a transcript."""
    if not path or not path.exists():
        return Tail()
    with path.open("rb") as fh:
        size = fh.seek(0, 2)
        fh.seek(max(0, size - max_bytes))
        lines = fh.read().decode("utf-8", "replace").splitlines()
    for line in reversed(lines):
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            continue
        if e.get("type") not in ("user", "assistant") or e.get("isSidechain"):
            continue
        if e.get("apiError") == "usage_limit_reached":
            info = (e.get("apiErrorParams") or {}).get("rate_limit_info") or e.get("quotaLimits") or {}
            return Tail(True, float(info.get("resetsAt") or 0), str(info.get("rateLimitType") or ""),
                        e.get("timestamp", ""))
        return Tail(False, 0.0, "", e.get("timestamp", ""))
    return Tail()


def evaluate(task: dict, procs: dict[str, dict], now: float) -> tuple[bool, str]:
    """Whether to nudge this task's session now, and why."""
    if task.get("status") != "active":
        return False, f"task {task.get('status')}"
    proc = procs.get(task["session"])
    if proc:
        task["cli_session"] = proc["sessionId"]  # refreshed: a restarted process may have a new CLI id
        if proc.get("status") == "busy":
            return False, "working"
    tail = read_tail(transcript(task.get("cli_session")))
    if not tail.limited:
        return False, "not stopped on a limit" if tail.last_at else "no transcript found"
    grace = GRACE_WITH_WATCHDOG_S if (proc and task.get("watchdog")) else GRACE_WITHOUT_WATCHDOG_S
    if now < tail.resets_at + grace:
        return False, f"{tail.limit_type or 'limit'} resets {time.strftime('%a %H:%M', time.localtime(tail.resets_at))}"
    if now - task.get("last_nudge_at", 0) < NUDGE_SPACING_S:
        return False, "nudged recently"
    return True, f"{tail.limit_type or 'limit'} reset {int((now - tail.resets_at) // 60)} min ago"


def current_branch() -> str:
    out = subprocess.run(["git", "branch", "--show-current"], capture_output=True, text=True)
    return out.stdout.strip()


def cmd_register(a: argparse.Namespace) -> int:
    reg = load()
    procs = live_processes()
    task = reg["tasks"].get(a.task, {})
    task.update({"session": a.session, "status": "active", "objective": a.objective,
                 "worktree": a.worktree or os.getcwd(), "branch": a.branch or current_branch(),
                 "watchdog": not a.no_watchdog, "registered_at": time.time()})
    if a.remaining:
        task["remaining"] = a.remaining
    if a.session in procs:
        task["cli_session"] = procs[a.session]["sessionId"]
    reg["tasks"][a.task] = task
    save(reg)
    print(f"registered {a.task} -> {a.session} ({'CLI ' + task['cli_session'] if 'cli_session' in task else 'no live process found'})")
    return 0


def cmd_checkpoint(a: argparse.Namespace) -> int:
    reg = load()
    task = reg["tasks"].get(a.task)
    if not task:
        print(f"no task {a.task}", file=sys.stderr)
        return 1
    for key in ("remaining", "validation"):
        if getattr(a, key):
            task[key] = getattr(a, key)
    task["checkpoint_at"] = time.time()
    save(reg)
    print(f"checkpointed {a.task}")
    return 0


def cmd_finish(a: argparse.Namespace) -> int:
    reg = load()
    task = reg["tasks"].get(a.task)
    if not task:
        print(f"no task {a.task}", file=sys.stderr)
        return 1
    task["status"] = "canceled" if a.canceled else "done"
    task["finished_at"] = time.time()
    save(reg)
    active = [k for k, t in reg["tasks"].items() if t.get("status") == "active"]
    print(f"{a.task} {task['status']}; active tasks left: {', '.join(active) or 'none'}")
    return 0


def cmd_status(a: argparse.Namespace) -> int:
    reg, procs, now = load(), live_processes(), time.time()
    if not reg["tasks"]:
        print("no registered tasks")
    for name, task in sorted(reg["tasks"].items()):
        due, why = evaluate(dict(task), procs, now)
        live = "live" if task.get("session") in procs else "not live"
        print(f"{name}: {task.get('status')} · {task.get('session')} ({live}) · {why}{' · DUE' if due else ''}")
        for key in ("worktree", "branch", "remaining", "validation"):
            if task.get(key):
                print(f"    {key}: {task[key]}")
    return 0


def cmd_due(a: argparse.Namespace) -> int:
    reg, procs, now = load(), live_processes(), time.time()
    due = []
    for name, task in sorted(reg["tasks"].items()):
        ok, why = evaluate(task, procs, now)
        if ok:
            due.append({"task": name, "session": task["session"], "why": why,
                        "message": NUDGE_TEXT.format(task=name)})
            if a.mark:
                task["last_nudge_at"] = now
    if a.mark:
        save(reg)
    active = sum(t.get("status") == "active" for t in reg["tasks"].values())
    if a.json:
        print(json.dumps({"due": due, "active_tasks": active}))
    elif due:
        for d in due:
            print(f"DUE {d['task']} {d['session']} ({d['why']})")
    else:
        print(f"NOTHING_DUE (active tasks: {active})")
    return 0


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("register")
    r.add_argument("--task", required=True)
    r.add_argument("--session", required=True, help="the app's local_... session id")
    r.add_argument("--objective", required=True)
    r.add_argument("--remaining")
    r.add_argument("--worktree")
    r.add_argument("--branch")
    r.add_argument("--no-watchdog", action="store_true", help="the session did not arm an in-session cron")
    r.set_defaults(fn=cmd_register)
    c = sub.add_parser("checkpoint")
    c.add_argument("--task", required=True)
    c.add_argument("--remaining")
    c.add_argument("--validation")
    c.set_defaults(fn=cmd_checkpoint)
    f = sub.add_parser("finish")
    f.add_argument("--task", required=True)
    f.add_argument("--canceled", action="store_true")
    f.set_defaults(fn=cmd_finish)
    s = sub.add_parser("status")
    s.set_defaults(fn=cmd_status)
    d = sub.add_parser("due")
    d.add_argument("--json", action="store_true")
    d.add_argument("--mark", action="store_true", help="record the nudge so it is not repeated for 30 minutes")
    d.set_defaults(fn=cmd_due)
    return p


if __name__ == "__main__":
    args = parser().parse_args()
    sys.exit(args.fn(args))
