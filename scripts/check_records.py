"""Start-of-session check: do the development records still match the repository?

    python scripts/check_records.py           # report, exit 1 on a problem
    python scripts/check_records.py --quiet   # print problems only (used by tests/test_memory_reliability.py)

Checks that every record exists and stays short, that every repo path a record names in backticks exists, that
docs/dev/ARCHITECTURE.md names the current Alembic head, that the subagent files are well formed, and that no
record holds anything that looks like a secret or personal contact detail. It also reports (without failing) how
many commits landed since the checkpoint in docs/dev/STATE.md, so a session knows how stale the handoff is.
A list item, table row or paragraph that says "uncommitted" may name files that have not landed yet.
"""
from __future__ import annotations

import re
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# record -> line cap (short on purpose: these are read at the start of every session)
RECORDS = {"AGENTS.md": 120, "docs/dev/STATE.md": 160, "docs/dev/ARCHITECTURE.md": 200,
           "docs/dev/REQUIREMENTS.md": 90, "docs/dev/KNOWN_ISSUES.md": 110}
AGENTS = ROOT / ".codex" / "agents"
CLAUDE_AGENTS = ROOT / ".claude" / "agents"
# Paths records may name that are never in git (local, personal or generated).
LOCAL_ONLY = ("data/", "config.yaml", ".env", "web/node_modules", "extension/dist", "users/", "catalog/")
PATH_RX = re.compile(r"`([A-Za-z0-9_.\-/]+/[A-Za-z0-9_.\-/]*|[A-Za-z0-9_\-]+\.(?:py|md|ts|tsx|yml|yaml|sh|json|toml))"
                     r"(?::\d+)?`")
SECRET_RX = re.compile(r"sk-ant-[A-Za-z0-9_-]{8,}|AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY|"
                       r"(?i:password|passwd|secret|token)\s*[:=]\s*['\"]?[A-Za-z0-9_\-]{12,}|"
                       r"[\w.+-]+@(?!users\.noreply\.github\.com|anthropic\.com|example\.(?:test|com))[\w-]+\.[a-z]{2,}|"
                       r"\(\d{3}\)\s?\d{3}-\d{4}|\b\d{3}-\d{3}-\d{4}\b")


def alembic_head() -> str:
    """The revision no other migration names as its down_revision."""
    revs, downs = {}, set()
    for f in (ROOT / "internpilot" / "migrations" / "versions").glob("*.py"):
        t = f.read_text()
        rev = re.search(r'^revision\s*[:=][^"\']*["\']([^"\']+)', t, re.M)
        down = re.search(r'^down_revision\s*[:=][^"\'N]*["\']?([^"\'\n]+)', t, re.M)
        if rev:
            revs[rev[1]] = f
            if down and down[1] != "None":
                downs.add(down[1])
    heads = sorted(set(revs) - downs)
    return heads[-1] if heads else ""


def item_at(text: str, pos: int) -> str:
    """The list item, table row or paragraph containing `pos`."""
    starts = [0] + [m.end() for m in re.finditer(r"\n(?=\s*\n|- |\d+\. |\||#)", text)]
    start = max(i for i in starts if i <= pos)
    nxt = [i for i in starts if i > pos]
    return text[start:nxt[0] if nxt else len(text)]


def git(*args: str) -> str | None:
    try:
        out = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out.stdout.strip() if out.returncode == 0 else None


def check() -> tuple[list[str], list[str]]:
    problems, notes = [], []
    for rel, cap in RECORDS.items():
        p = ROOT / rel
        if not p.exists():
            problems.append(f"{rel}: missing")
            continue
        text = p.read_text()
        n = text.count("\n") + 1
        if n > cap:
            problems.append(f"{rel}: {n} lines, over its cap of {cap}: summarize, move history to DEVELOPMENT_PROGRESS.md")
        for m in PATH_RX.finditer(text):
            path = m[1].rstrip("/.")
            if "uncommitted" in item_at(text, m.start()).lower():
                continue  # work in progress may name files that have not landed yet
            if (path.startswith(LOCAL_ONLY) or "*" in path or "<" in path or path.startswith(("http", "~", "/"))
                    or "." not in path and "/" not in path):
                continue
            # Short paths are relative to the package or scripts folder (`agents/resolver.py`, `check_records.py`).
            # A bare file name (`test_logos.py`) is fine when a file of that name exists anywhere in the repo.
            if "/" not in path and any(p for p in ROOT.rglob(path) if "node_modules" not in p.parts):
                continue
            if not any((base / path).exists() for base in (ROOT, ROOT / "internpilot", ROOT / "scripts")):
                problems.append(f"{rel}: names `{m[1]}`, which does not exist")
        for m in SECRET_RX.finditer(text):
            problems.append(f"{rel}: looks like a secret or personal contact detail: {m[0][:12]}…")
    head = alembic_head()
    arch = (ROOT / "docs/dev/ARCHITECTURE.md")
    if head and arch.exists() and head not in arch.read_text():
        problems.append(f"docs/dev/ARCHITECTURE.md: does not name the Alembic head {head} (new migration?)")
    for name, mode in (("qa-runner", "workspace-write"), ("security-reviewer", "read-only")):
        f = AGENTS / f"{name}.toml"
        try:
            raw = f.read_text()
            agent = tomllib.loads(raw)
        except (OSError, ValueError) as exc:
            problems.append(f"{f.name}: {exc}")
            continue
        if agent.get("name") != name or agent.get("sandbox_mode") != mode:
            problems.append(f"{f.name}: expected {name} with {mode} sandbox")
        for key in ("description", "developer_instructions"):
            value = agent.get(key)
            if not isinstance(value, str) or not value.strip():
                problems.append(f"{f.name}: missing or empty {key}")
        if SECRET_RX.search(raw):
            problems.append(f"{f.name}: possible secret or personal contact detail")
        # Claude Code loads the same role through a thin wrapper; the instructions stay in the .toml only.
        w = CLAUDE_AGENTS / f"{name}.md"
        wrapper = w.read_text() if w.exists() else ""
        if f"name: {name}" not in wrapper or f".codex/agents/{name}.toml" not in wrapper:
            problems.append(f".claude/agents/{name}.md: missing, or not pointing at .codex/agents/{name}.toml")
    state = ROOT / "docs/dev/STATE.md"
    if state.exists():
        checkpoint = re.search(r"Checkpoint:\s*`?([0-9a-f]{7,40})`?", state.read_text())
        if not checkpoint:
            problems.append("docs/dev/STATE.md: no 'Checkpoint: <commit>' line")
        else:
            count = git("rev-list", "--count", f"{checkpoint[1]}..HEAD")
            if count is None:
                notes.append(f"checkpoint {checkpoint[1]} is not in this clone's history (shallow clone?): not compared")
            elif count != "0":
                log = git("log", "--format=%h %s", f"{checkpoint[1]}..HEAD") or ""
                notes.append(f"{count} commit(s) since the checkpoint {checkpoint[1]}: read them before trusting STATE.md\n  "
                             + "\n  ".join(log.splitlines()[:15]))
    dirty = git("status", "--porcelain")
    if dirty:
        notes.append(f"{len(dirty.splitlines())} uncommitted path(s): other sessions may be mid-change; "
                     "commit only your own hunks")
    return problems, notes


def main() -> int:
    quiet = "--quiet" in sys.argv
    problems, notes = check()
    if not quiet:
        for n in notes:
            print("note:", n)
    for p in problems:
        print("PROBLEM:", p)
    if not quiet and not problems:
        print(f"records OK (Alembic head {alembic_head()})")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
