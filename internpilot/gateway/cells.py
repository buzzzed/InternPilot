"""One InternPilot agent process per person ("cell"), started on demand and stopped when idle.

Each cell is the ordinary single-user app (`python -m internpilot start`) pointed at users/<id>/:

* its own config, database, profile, resume, receipts, browser session and encrypted secrets file;
* its own secret key, derived from the master key, so it cannot read another cell's secrets;
* listening on 127.0.0.1 only, accepting requests solely from the gateway (a random per-start shared secret);
* for beta users: dry run (unless the administrator has enabled live submissions), capped limits, and settings
  sections it may not change (INTERNPILOT_TENANT_POLICY).

The server is small, so only a few cells run at once. A scheduler wakes cells that have work in turn.
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
import secrets
import signal
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .. import sandbox
from ..tenant import LOCKED
from . import display
from .crypto import Keys
from .store import Store

log = logging.getLogger(__name__)

# Do not pass the gateway environment (mail, setup credentials, deployment keys) to children.
_RUNTIME = ("PATH", "LANG", "LC_ALL", "TZ", "DISPLAY", "XAUTHORITY", "PLAYWRIGHT_BROWSERS_PATH",
            "SSL_CERT_FILE", "SSL_CERT_DIR", "PYTHONUNBUFFERED", "INTERNPILOT_LOG_LEVEL", "INTERNPILOT_LOG_FORMAT")
_PROVIDER_KEYS = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY")
_AGENT = (*_PROVIDER_KEYS, "INTERNPILOT_LLM", "INTERNPILOT_LLM_PROFILE",
          "INTERNPILOT_LLM_FAILOVER", "INTERNPILOT_OUTLOOK_CLIENT_ID",
          "INTERNPILOT_OUTLOOK_TENANT")

# Memory planning, measured on the 1.6 GB beta server (docs/dev/STATE.md): an agent is ~0.45-0.6 GB once its local
# embedding model has run, plus ~0.2-0.4 GB per browser. A scheduled (background) start needs this much headroom; a
# visit needs at least VISIT_MB, after background runs have made way. An agent whose process tree stays above
# CELL_MAX_MB is restarted (its queue is recovered at start) before it can push the gateway out of memory.
CELL_MB = int(os.environ.get("INTERNPILOT_CELL_MB", "650"))
VISIT_MB = int(os.environ.get("INTERNPILOT_VISIT_MB", "300"))
CELL_MAX_MB = int(os.environ.get("INTERNPILOT_CELL_MAX_MB", "1100"))
CRASH_WINDOW, CRASH_LIMIT, CRASH_PAUSE = 1800, 3, 1800   # 3 unexpected exits in 30 min: no background runs for 30 min
AGENT_OOM_SCORE, CATALOG_OOM_SCORE = 500, 300            # the kernel stops browsers and agents before the gateway


def gmail_client() -> dict[str, str]:
    """The service's own Google OAuth client for reading Gmail, shared by every account: it identifies InternPilot,
    not a person, and opens no mailbox by itself (each person's sign-in token stays in their own encrypted file).
    Both halves or neither: a missing or mistyped value turns Gmail off instead of stopping every agent."""
    from ..config import GOOGLE_CLIENT_ID

    cid = os.environ.get("INTERNPILOT_GMAIL_CLIENT_ID", "").strip()
    secret = os.environ.get("INTERNPILOT_GMAIL_CLIENT_SECRET", "").strip()
    if not cid and not secret:
        return {}
    if not GOOGLE_CLIENT_ID.fullmatch(cid) or not re.fullmatch(r"[A-Za-z0-9_-]{8,200}", secret):
        log.error("Gmail is off: INTERNPILOT_GMAIL_CLIENT_ID and _SECRET must both be set and valid")
        return {}
    return {"INTERNPILOT_GMAIL_CLIENT_ID": cid, "INTERNPILOT_GMAIL_CLIENT_SECRET": secret}


def _child_env(home: Path, *, agent: bool) -> dict[str, str]:
    allowed = _RUNTIME + _AGENT if agent else _RUNTIME
    env = {k: os.environ[k] for k in allowed if k in os.environ}
    if agent:
        env.update(gmail_client())
    # -P and a fixed import path exclude the writable working directory and user site.
    env.update(HOME=str(home), PYTHONNOUSERSITE="1", PYTHONPATH=str(Path(__file__).resolve().parents[2]))
    return env


def _check_folder(d: Path, log_name: str) -> None:
    """Reject pre-existing links at the gateway boundary. This cannot contain an active same-UID process."""
    if d.is_symlink():
        raise ValueError("linked data folder")
    for name in ("config.yaml", "internpilot.db", "internpilot.db-wal", "internpilot.db-shm", log_name,
                 "profile.yaml", "candidate.yaml", "secrets.enc", "private.enc", "storage_state.json"):
        p = d / name
        if p.is_symlink() or (p.exists() and (not p.is_file() or p.stat().st_nlink != 1)):
            raise ValueError("unsafe data file")


def _read_private(path: Path) -> str | None:
    """Read a file in a folder an agent can write, without following a link it planted."""
    if path.is_symlink():  # planted: treated as missing, so the caller replaces the link itself
        return None
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except FileNotFoundError:
        return None
    with os.fdopen(fd) as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            raise ValueError("unsafe data file")
        return f.read()


def _write_private(path: Path, text: str) -> None:
    """Replace a file in a folder an agent can write: a fresh temporary file, then a rename, which replaces a
    planted link itself and never writes through it."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w") as f:
            os.fchmod(f.fileno(), 0o600)
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _open_log(path: Path) -> int:
    """Append-only descriptor for an agent's log, refusing links and hard links (it is handed to the child)."""
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        os.close(fd)
        raise ValueError("unsafe log file")
    return fd


def _ro_db(db: Path) -> sqlite3.Connection:
    """A read-only connection to a database an agent writes: no links, no trusted schema code."""
    if db.is_symlink():
        raise sqlite3.DatabaseError("linked database")
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2)
    con.execute("PRAGMA trusted_schema = OFF")
    return con


# What an agent may read of the app's own folder: its code and data files, never config.yaml, .env or data/.
CODE_ALLOW = ("internpilot", "profiles", "sim_portal", "alembic.ini", "pyproject.toml")


@dataclass
class Cell:
    user_id: str
    port: int
    secret: str
    proc: subprocess.Popen
    started: float = field(default_factory=time.time)
    last_used: float = field(default_factory=time.time)
    ready: bool = False
    reason: str = "visit"           # visit | scheduled
    keep_until: float = 0.0
    display: display.Display | None = None
    heavy_ticks: int = 0            # consecutive scheduler ticks above CELL_MAX_MB


class CellManager:
    def __init__(self, root: Path, store: Store, keys: Keys, public_url: str | None) -> None:
        self.root, self.store, self.keys, self.public_url = Path(root), store, keys, public_url
        self.users_dir = self.root / "users"
        self.users_dir.mkdir(parents=True, exist_ok=True)
        self.catalog_db = self.root / "catalog" / "internpilot.db"
        self.cells: dict[str, Cell] = {}
        self.lock = threading.RLock()
        self.spend_lock = threading.Lock()
        self._paid_starts: deque[tuple[float, str]] = deque()
        self._billing_active = False
        # Concurrent paid-call reservations (protocol "R/S/U", see _permit_calls): (channel, id) -> (user, USD).
        self._reserved: dict[tuple[int, str], tuple[str, float]] = {}
        self._scan: tuple[float, float] | None = None   # platform (30-day, today) spend at the last scan
        self._scan_at = 0.0
        self._since_scan = 0.0                           # settled since that scan
        from . import plans

        if store is not None:
            plans.ensure(store)
        self.starting: dict[str, threading.Event] = {}
        # Agents told to stop keep their memory (and their data folder's lock) while they wind down, for up to a
        # minute: they still count against capacity, and the same person's next agent waits for them to exit.
        self.stopping: dict[str, Cell] = {}
        self._stop = threading.Event()
        self.last_run: dict[str, float] = {}
        self.catalog_proc: subprocess.Popen[bytes] | None = None
        self.catalog_started = 0.0
        # What the admin dashboard's health page reads: recent lifecycle events (no personal data: a short account
        # reference, a kind and a plain reason), unexpected exits per account, and starts refused for capacity.
        self.events: deque[dict[str, Any]] = deque(maxlen=300)
        self.crashes: dict[str, list[float]] = {}
        self.refused: deque[float] = deque(maxlen=500)
        mode = os.environ.get("INTERNPILOT_SANDBOX_CELLS", "auto")
        self.sandbox_abi = 0 if mode == "off" else sandbox.landlock_abi()
        self.sandbox_required = mode == "require" or self.sandbox_abi > 0

    def event(self, kind: str, user_id: str | None, detail: str = "") -> None:
        self.events.append({"ts": time.time(), "kind": kind, "account": (user_id or "")[:6], "detail": detail[:160]})

    # ------------------------------------------------------------ paths
    def folder(self, user_id: str) -> Path:
        if not user_id.isalnum() or len(user_id) > 64:  # ids are uuid hex: never a path
            raise ValueError("bad user id")
        if self.users_dir.is_symlink():
            raise ValueError("linked users folder")
        d = self.users_dir / user_id
        _check_folder(d, "agent.log")
        return d

    def provision(self, user_id: str) -> Path:
        """An empty folder and config for a new person (nothing copied from anyone else)."""
        d = self.folder(user_id)
        d.mkdir(mode=0o700, parents=True, exist_ok=True)
        cfg = d / "config.yaml"
        if not cfg.exists() and not cfg.is_symlink():
            _write_private(cfg, yaml.safe_dump(self._base_config(d), sort_keys=False))
        return d

    @staticmethod
    def _base_config(d: Path) -> dict[str, Any]:
        return {"data_dir": str(d), "profile_path": str(d / "profile.yaml"), "db_path": str(d / "internpilot.db"),
                "candidate_facts_path": str(d / "candidate.yaml"),
                "application": {"dry_run": True, "workers": 1, "max_per_day": 15}}

    def _fix_paths(self, d: Path) -> Path:
        """Pin a config's file locations to its own folder (a migrated config may name the old ones)."""
        cfg = d / "config.yaml"
        raw = _read_private(cfg)
        data = (yaml.safe_load(raw) if raw else None) or {}
        if not isinstance(data, dict):
            data = {}
        want = self._base_config(d)
        changed = False
        for k in ("data_dir", "profile_path", "db_path", "candidate_facts_path"):
            if data.get(k) != want[k]:
                data[k], changed = want[k], True
        if changed or raw is None:
            _write_private(cfg, yaml.safe_dump(data, sort_keys=False))
        return cfg

    # ------------------------------------------------------------ policy
    def policy(self, user: dict[str, Any], estimate: float = 0, scan: bool = True) -> dict[str, Any] | None:
        """None for the administrator (the owner's own agent runs as before). `scan=False` skips the platform-wide
        budget scan (the paid-call admission checks the platform totals itself, from a cached scan)."""
        if user["role"] == "admin":
            return None
        from . import plans

        st = self.store.settings()
        lim = {**{k: st[k] for k in ("max_per_day", "workers", "daily_ai_usd", "outreach_per_day")},
               **json.loads(user.get("limits") or "{}")}
        ent = plans.entitlement(self.store, user)
        hold = (not st["agents_enabled"] or not user["agent_authorized"] or user["status"] != "active"
                or (scan and self.platform_over_budget(estimate)))
        # Older administrator overrides stored whole counts as JSON floats.
        for key in ("workers", "outreach_per_day", "max_per_day"):
            if isinstance(lim[key], float) and lim[key].is_integer():
                lim[key] = int(lim[key])
        ai = 0.0 if hold else float(lim["daily_ai_usd"])  # held: no AI spend at all, whatever starts it
        # Research is a sublimit of the shared daily budget.
        return {"role": "user", "locked": LOCKED, "hold": hold, "plan": ent["plan"],
                "caps": {"application.max_per_day": lim["max_per_day"], "application.workers": lim["workers"],
                         "llm.daily_budget_usd": ai, "outreach.daily_cap": lim["outreach_per_day"],
                         "outreach.research_budget": int(ai),
                         "application.max_per_month": int(ent["applications_month"]),
                         "application.max_total": int(ent["trial_total"] or 1_000_000),
                         "llm.monthly_budget_usd": 0.0 if hold else float(ent["ai_usd_month"]),
                         "llm.per_application_usd": float(st["per_application_ai_usd"])}}

    def env(self, user: dict[str, Any], port: int, secret: str) -> dict[str, str]:
        d = self.folder(user["id"])
        env = _child_env(d, agent=True)
        # A public deployment must never lend the owner's provider credentials to a beta account.
        if user["role"] != "admin":
            for name in _PROVIDER_KEYS:
                env.pop(name, None)
                value = os.getenv("INTERNPILOT_BETA_" + name, "").strip()
                if value and all(value != os.getenv(k, "").strip() for k in _PROVIDER_KEYS):
                    env[name] = value
            if not any(name in env for name in _PROVIDER_KEYS):
                env["INTERNPILOT_LLM"] = "none"
        env.update({
            "INTERNPILOT_CONFIG": str(self._fix_paths(d)),
            "INTERNPILOT_DASHBOARD_HOST": "127.0.0.1", "INTERNPILOT_DASHBOARD_PORT": str(port),
            "INTERNPILOT_GATEWAY_SECRET": secret,
            "INTERNPILOT_CELL_ROLE": user["role"],
            "INTERNPILOT_SECRET_KEY": self.keys.agent_key(user["id"]),
            "INTERNPILOT_SECRETS_FILE": str(d / "secrets.enc"),
            "INTERNPILOT_MODEL_CACHE": str(self.root / "models"),
            "TMPDIR": str(d / "tmp"),
        })
        if user["role"] == "admin" and os.getenv("INTERNPILOT_RESEARCH_OWNER") == user["id"]:
            env["INTERNPILOT_AUTO_RESEARCH"] = "1"
        if user["role"] == "admin" and os.getenv("INTERNPILOT_RECEIPT_OWNER") == user["id"]:
            env["INTERNPILOT_IMPORT_RECEIPTS"] = "1"
        self._pythonpath(env)
        if self.public_url:
            env["INTERNPILOT_PUBLIC_URL"] = self.public_url
        # Always the shared catalog, even before it exists: no agent reads employer boards itself.
        env["INTERNPILOT_CATALOG_DB"] = str(self.catalog_db)
        pol = self.policy(user)
        if pol is not None:
            env["INTERNPILOT_TENANT_POLICY"] = json.dumps(pol)
            if not self.store.setting("live_submissions"):
                env["INTERNPILOT_DRY_RUN"] = "1"
        return env

    # ------------------------------------------------------------ lifecycle
    def get(self, user: dict[str, Any], reason: str = "visit", wait_s: float = 60) -> Cell | None:
        """The person's running cell, starting it if needed. None if the server is too busy right now."""
        uid = user["id"]
        old = self.stopping.get(uid)
        if old is not None and old.proc.poll() is None:
            try:  # two agents on one folder would collide on its lock: let the old one finish first
                old.proc.wait(wait_s)
            except subprocess.TimeoutExpired:
                return None
        while True:
            with self.lock:
                cell = self.cells.get(uid)
                if cell and cell.proc.poll() is None:
                    cell.last_used = time.time()
                    if reason == "visit":
                        cell.reason = "visit"
                    if cell.ready:
                        return cell
                    ev = self.starting.get(uid)
                elif cell:
                    self._exited(cell)
                    ev = None
                else:
                    ev = None
                if ev is None:
                    if not self._make_room(uid, reason):
                        return None
                    ev = threading.Event()
                    self.starting[uid] = ev
                    cell = self._spawn(user, reason)
                    threading.Thread(target=self._await_ready, args=(cell, ev), daemon=True).start()
            if not ev.wait(wait_s):
                return None
            with self.lock:
                cell = self.cells.get(uid)
                if not cell or not cell.ready:
                    return None
                return cell

    def _make_room(self, uid: str, reason: str) -> bool:
        ok = self._make_slot(uid, reason)
        if ok:
            ok = self._make_memory(uid, reason)
        if not ok:
            self.refused.append(time.time())
            self.event("refused", uid, "no free agent slot or memory" + (" (background run)" if reason == "scheduled" else ""))
        return ok

    def _make_memory(self, uid: str, reason: str) -> bool:
        need = CELL_MB if reason == "scheduled" else VISIT_MB
        free = self.memory_headroom_mb()
        if free is None or free >= need:
            return True
        if reason == "scheduled":
            return False
        for c in sorted(self.cells.values(), key=lambda c: c.last_used):  # background runs make way for a visit
            if c.reason == "scheduled" and c.user_id != uid and c.proc.poll() is None:
                self.stop(c.user_id, "making room (memory)")
                return True  # the stopping agent frees its memory within seconds; the visit waits for readiness
        return False

    def _make_slot(self, uid: str, reason: str) -> bool:
        cap = max(1, int(self.store.setting("max_running_agents")))
        running = [c for c in self.cells.values() if c.proc.poll() is None and c.user_id != uid]
        winding_down = [c for c in self.stopping.values() if c.proc.poll() is None and c.user_id != uid]
        if len(running) + len(winding_down) < cap:
            return True
        if len(running) < cap:
            return False  # a slot frees when a stopping agent exits (within a minute); the page retries
        # Make room: a scheduled background run gives way first, then the visit idle longest (2+ minutes).
        now = time.time()
        order = sorted(running, key=lambda c: (c.reason != "scheduled", c.last_used))
        for c in order:
            if c.reason == "scheduled" or (reason == "visit" and now - c.last_used > 120):
                self.stop(c.user_id, "making room")
                return True
        return False

    def _spawn(self, user: dict[str, Any], reason: str) -> Cell:
        d = self.provision(user["id"])
        port = _free_port()
        secret = secrets.token_urlsafe(32)
        logf = d / "agent.log"
        if logf.exists() and logf.stat().st_size > 5_000_000:
            logf.replace(d / "agent.log.1")
        env = self.env(user, port, secret)
        (d / "tmp").mkdir(mode=0o700, exist_ok=True)
        screen = display.start(d, {c.display.number for c in self.cells.values() if c.display}, self._display_wrap,
                               {"PYTHONPATH": str(self.code_view())})
        if screen:
            env["DISPLAY"], env["XAUTHORITY"] = screen.name, str(screen.authority)
        elif display.available():  # never fall back to a display another account could see
            env.pop("DISPLAY", None)
            env.pop("XAUTHORITY", None)
            self.event("no_display", user["id"], "private display did not start; assisted sessions unavailable")
        parent, child = socket.socketpair()
        managed = user["role"] == "user"
        if managed:
            env["INTERNPILOT_BUDGET_FD"] = str(child.fileno())
        try:
            with child, os.fdopen(_open_log(logf), "ab") as out:
                proc = subprocess.Popen(
                    self._confined(d, [sys.executable, "-P", "-m", "internpilot", "start", "--skip-build"],
                                   AGENT_OOM_SCORE, ro=self._shared_ro(), rw_files=self._catalog_files()),
                    cwd=str(d), env=env, stdout=out, stderr=subprocess.STDOUT,
                    pass_fds=(child.fileno(),) if managed else (),
                    stdin=subprocess.DEVNULL, start_new_session=True, umask=0o077)
        except Exception:
            parent.close()
            if screen:
                screen.stop()
            raise
        if managed:
            threading.Thread(target=self._permit_calls, args=(user["id"], parent), daemon=True).start()
        else:
            parent.close()
        cell = Cell(user["id"], port, secret, proc, reason=reason, display=screen)
        self.cells[user["id"]] = cell
        self.last_run[user["id"]] = time.time()
        self.event("started", user["id"], reason)
        log.info("agent started for an account (%s)", reason)
        return cell

    # ------------------------------------------------------------ confinement (internpilot/sandbox.py)
    def _code_dirs(self) -> list[str]:
        """The app's code and interpreter, readable by every agent; never the data root inside them."""
        code = Path(__file__).resolve().parents[2]
        data = self.root.resolve()
        out = {sys.prefix, sys.base_prefix, sys.exec_prefix}
        for name in CODE_ALLOW:
            c = (code / name).resolve()
            if (code / name).exists() and c != data and c not in data.parents and data not in c.parents:
                out.add(str(code / name))
        venv = code / ".venv"  # a development checkout's interpreter lives under the code root
        if venv.exists() and str(Path(sys.prefix).resolve()).startswith(str(venv.resolve())):
            out.add(str(venv))
        return sorted(out)

    def code_view(self) -> Path:
        """A folder of links to the app's code, used as a confined agent's PYTHONPATH.

        In the image the data root sits inside the code root (/app/data in /app). An agent may not list /app (that
        would show every account's folder name), and Python's importer lists each PYTHONPATH entry, so agents import
        from this view instead; Landlock checks each link's target (/app/internpilot, ...) as usual."""
        view = self.root / ".code"
        view.mkdir(mode=0o700, exist_ok=True)
        code = Path(__file__).resolve().parents[2]
        data = self.root.resolve()
        for name in CODE_ALLOW:
            child = code / name
            c = child.resolve()
            if not child.exists() or c == data or c in data.parents or data in c.parents:
                continue
            link = view / child.name
            if link.is_symlink() and link.resolve() == c:
                continue
            if link.is_symlink() or link.exists():
                link.unlink()
            link.symlink_to(c)
        return view

    def _pythonpath(self, env: dict[str, str]) -> None:
        if self.sandbox_abi > 0:
            env["PYTHONPATH"] = str(self.code_view())

    def _shared_ro(self) -> list[str]:
        out = [str(self.catalog_db.parent), str(self.root / "models"), str(self.root / ".code")]
        if os.environ.get("PLAYWRIGHT_BROWSERS_PATH"):
            out.append(os.environ["PLAYWRIGHT_BROWSERS_PATH"])
        return out

    def _catalog_files(self) -> list[str]:
        # A read-only connection to a WAL database maps its -shm index; nothing else in the catalog is writable.
        # The rule is fixed when an agent starts, so the index must exist then: the gateway holds the catalog open
        # (SQLite deletes -shm when the last connection closes, e.g. while the crawler restarts).
        self._hold_catalog()
        return [str(self.catalog_db) + "-shm"]

    def _hold_catalog(self) -> None:
        held = getattr(self, "_catalog_hold", None)
        shm = Path(str(self.catalog_db) + "-shm")
        if held is not None and shm.exists():
            return
        if held is not None:
            held.close()
            self._catalog_hold = None
        if not self.catalog_db.exists() or self.catalog_db.is_symlink():
            return
        try:
            con = sqlite3.connect(str(self.catalog_db), timeout=5, check_same_thread=False)
            con.execute("PRAGMA trusted_schema = OFF")
            if str(con.execute("PRAGMA journal_mode").fetchone()[0]).lower() != "wal":
                con.close()
                return
            con.execute("SELECT count(*) FROM sqlite_master").fetchone()
            self._catalog_hold = con
        except sqlite3.Error:
            log.warning("could not open the listing catalog to keep its index for agents")

    def _confined(self, d: Path, cmd: list[str], oom: int, ro: Sequence[str], rw_files: Sequence[str] = (),
                  rw: Sequence[str] = ()) -> list[str]:
        """The command, run through the sandbox launcher: its own folder writable, the rest read-only or hidden."""
        if os.name != "posix":
            return cmd
        args = [sys.executable, "-P", "-m", "internpilot.sandbox", "--oom", str(oom), "--max-file-mb", "2048"]
        if self.sandbox_abi > 0:
            args += ["--rw", str(d)] + [f"--rw={p}" for p in rw]
            for p in [*self._code_dirs(), *ro]:
                args.append(f"--ro={p}")
            for p in rw_files:
                args.append(f"--rw-file={p}")
            if self.sandbox_required:
                args.append("--require")
        return args + ["--"] + cmd

    def _display_wrap(self, auth: Path, cmd: list[str]) -> list[str]:
        """Xvfb under its own Landlock domain: /tmp (socket and lock) and its cookie, nothing of any account."""
        if os.name != "posix" or self.sandbox_abi <= 0:
            return cmd
        args = [sys.executable, "-P", "-m", "internpilot.sandbox", "--oom", str(AGENT_OOM_SCORE), "--grace", "3",
                "--rw=/tmp", f"--ro={auth}"]
        if self.sandbox_required:
            args.append("--require")
        return args + ["--"] + cmd

    def memory_headroom_mb(self) -> float | None:
        """Memory still available to this container (cgroup v2), or to the machine; None when unknown."""
        return memory_headroom_mb()

    def crashing(self, user_id: str) -> bool:
        now = time.time()
        recent = [t for t in self.crashes.get(user_id, []) if now - t < CRASH_WINDOW + CRASH_PAUSE]
        self.crashes[user_id] = recent
        window = [t for t in recent if recent and recent[-1] - t < CRASH_WINDOW]
        return len(window) >= CRASH_LIMIT and now - recent[-1] < CRASH_PAUSE

    def _exited(self, cell: Cell) -> None:
        """A cell that stopped without being asked to: record it (OOM kills show as signal 9)."""
        with self.lock:
            if self.cells.get(cell.user_id) is cell:
                self.cells.pop(cell.user_id, None)
        try:  # leftovers of the dead agent (Playwright driver, browsers) go with it
            os.killpg(cell.proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        if cell.display:
            cell.display.stop()
        code = cell.proc.returncode
        why = ("stopped by the system (likely out of memory)" if code == -signal.SIGKILL
               else f"signal {-code}" if code is not None and code < 0 else f"exit code {code}")
        if code == 70:
            why = "refused to start without its sandbox"
        elif code == 128 + signal.SIGKILL:  # the sandbox launcher reports a killed agent this way
            why = "stopped by the system (likely out of memory)"
        self.crashes.setdefault(cell.user_id, []).append(time.time())
        self.event("crashed", cell.user_id, why)
        log.warning("an agent stopped unexpectedly (%s)", why)

    def _await_ready(self, cell: Cell, ev: threading.Event) -> None:
        deadline = time.time() + 90
        while time.time() < deadline and cell.proc.poll() is None:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{cell.port}/api/health", timeout=2) as r:
                    if r.status == 200:
                        cell.ready = True
                        break
            except OSError:
                pass
            time.sleep(0.5)
        if not cell.ready:
            log.warning("an agent did not become ready")
            if cell.proc.poll() is not None:
                self._exited(cell)
            else:
                self.event("not_ready", cell.user_id, "did not answer within 90 seconds")
                self.stop(cell.user_id, "not ready")
        with self.lock:
            self.starting.pop(cell.user_id, None)
        ev.set()

    def stop(self, user_id: str, why: str = "") -> None:
        with self.lock:
            cell = self.cells.pop(user_id, None)
        if not cell or cell.proc.poll() is not None:
            return
        log.info("stopping an agent (%s)", why)
        self.event("stopped", user_id, why)
        self.stopping[user_id] = cell
        try:
            os.killpg(cell.proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            if cell.display:
                cell.display.stop()
            self.stopping.pop(user_id, None)
            return
        threading.Thread(target=self._reap, args=(cell,), daemon=True).start()

    def _reap(self, cell: Cell) -> None:
        try:
            cell.proc.wait(60)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(cell.proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            cell.proc.wait(5)
        finally:
            if cell.display:
                cell.display.stop()
            if self.stopping.get(cell.user_id) is cell:
                self.stopping.pop(cell.user_id, None)

    def restart_users(self) -> None:
        """After a control changes (kill switch, live submissions): beta users' agents pick it up on restart."""
        for uid in list(self.cells):
            u = self.store.user(uid)
            if u and u["role"] != "admin":
                self.stop(uid, "settings changed")

    def stop_all(self) -> None:
        live = [c for c in self.cells.values() if c.proc.poll() is None]
        for c in live:
            self.stop(c.user_id, "gateway stopping")
        for c in live:
            self._reap(c)

    def running(self) -> list[dict[str, Any]]:
        now = time.time()
        return [{"user_id": c.user_id, "since": c.started, "idle_s": int(now - c.last_used), "reason": c.reason,
                 "ready": c.ready, "rss_mb": _rss_mb(c.proc.pid), "browsers": _browsers(c.proc.pid)}
                for c in self.cells.values() if c.proc.poll() is None]

    # ------------------------------------------------------------ cost and storage
    def usage(self, user_id: str, since_ts: float) -> dict[str, float | None]:
        """AI spend and applications from the person's own database (read-only; aggregate numbers only)."""
        db = self.folder(user_id) / "internpilot.db"
        out: dict[str, float | None] = {"ai_usd": 0.0, "ai_calls": 0, "applications": 0}
        if not db.exists():
            # A newly provisioned account has no database until first start.
            return dict.fromkeys(out) if self.store.get_kv(f"usage_seen:{user_id}") else out
        since = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(since_ts))
        try:
            con = _ro_db(db)
            try:
                r = con.execute("SELECT COALESCE(SUM(cost_usd),0), COUNT(*) FROM llm_usage WHERE ts >= ?",
                                (since,)).fetchone()
                out["ai_usd"], out["ai_calls"] = float(r[0] or 0), int(r[1] or 0)
                r = con.execute("SELECT COUNT(*) FROM applications WHERE started_at >= ?", (since,)).fetchone()
                out["applications"] = int(r[0] or 0)
                if not self.store.get_kv(f"usage_seen:{user_id}"):
                    self.store.set_kv(f"usage_seen:{user_id}", "1")
            finally:
                con.close()
        except (sqlite3.Error, ValueError, TypeError):
            log.warning("Account usage unavailable")
            return dict.fromkeys(out)
        return out

    def pending_work(self, user_id: str) -> int:
        db = self.folder(user_id) / "internpilot.db"
        if not db.exists():
            return 0
        try:
            con = _ro_db(db)
            try:
                now = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())
                r = con.execute("SELECT COUNT(*) FROM jobs WHERE status = 'queued_auto' OR (status = "
                                "'retry_scheduled' AND (next_attempt_at IS NULL OR next_attempt_at <= ?))",
                                (now,)).fetchone()
                return int(r[0] or 0)
            finally:
                con.close()
        except sqlite3.Error:
            return 0

    def cycle_done_at(self, user_id: str) -> float | None:
        """When the agent last finished a full cycle (its `state.last_cycle`), read-only; None if unknown or busy."""
        db = self.folder(user_id) / "internpilot.db"
        if not db.exists():
            return None
        try:
            con = _ro_db(db)
            try:
                rows = dict(con.execute("SELECT key, value FROM state WHERE key IN ('last_cycle', 'activity')"))
            finally:
                con.close()
            if rows.get("activity") not in (None, "idle"):
                return None
            return float(rows["last_cycle"]) if rows.get("last_cycle") else None
        except (sqlite3.Error, ValueError):
            return None

    def storage_mb(self, user_id: str) -> float:
        d = self.folder(user_id)
        total = 0
        for p in d.rglob("*"):
            try:
                if p.is_file() and not p.is_symlink():
                    total += p.stat().st_size
            except OSError:
                pass
        return round(total / 1_048_576, 1)

    def platform_ai_month(self) -> float | None:
        return self._platform_ai(time.time() - 30 * 86400)

    def platform_ai_day(self) -> float | None:
        now = time.time()
        return self._platform_ai(now - now % 86400)

    def _platform_ai(self, start: float) -> float | None:
        from sqlalchemy import select

        from .store import users

        if not self._billing_active and self.store.get_kv("unsettled_call"):
            return None
        # Deleted accounts retain only anonymous aggregate costs, conservatively for 30 days; so do paid calls whose
        # agent vanished before reporting them.
        history = json.loads(self.store.get_kv("retired_costs") or "[]")
        history += json.loads(self.store.get_kv("uncertain_costs") or "[]")
        total = sum(amount for when, amount in history if when >= start)
        for u in self.store.all(select(users.c.id).where(users.c.role != "admin")):
            spend = self.usage(u["id"], start)["ai_usd"]
            if spend is None or not math.isfinite(spend) or spend < 0:
                return None
            total += spend
        return total

    def platform_over_budget(self, estimate: float = 0) -> bool:
        spent = self.platform_ai_month()
        limit = float(self.store.setting("monthly_ai_usd_platform"))
        return spent is None or not (spent + estimate < limit)

    def _platform_totals(self) -> tuple[float, float] | None:
        """(30-day, today) platform spend: a scan of every account at most every 30 s, plus what settled since.
        Called with spend_lock held. None when any account's spend is unknown (then nothing is admitted)."""
        now = time.time()
        if self._scan is None or now - self._scan_at > 30:
            self._since_scan = 0.0
            month, day = self.platform_ai_month(), self.platform_ai_day()
            self._scan = None if month is None or day is None else (month, day)
            self._scan_at = now
        if self._scan is None:
            return None
        return self._scan[0] + self._since_scan, self._scan[1] + self._since_scan

    def _take_paid_slot(self, uid: str) -> bool:
        """Rolling minute shared by all managed channels. Called under spend_lock after dollar checks."""
        now = time.monotonic()
        while self._paid_starts and self._paid_starts[0][0] <= now - 60:
            self._paid_starts.popleft()
        if len(self._paid_starts) >= 120 or sum(owner == uid for _, owner in self._paid_starts) >= 20:
            return False
        self._paid_starts.append((now, uid))
        return True

    def _admit(self, uid: str, key: tuple[int, str], estimate: float) -> bool:
        """Admit one paid call if recorded spend + every reservation in flight + this estimate fits the person's
        daily and monthly caps and the platform's daily and 30-day budgets. Holds spend_lock only for the check."""
        if not 0 < estimate < math.inf:
            return False
        with self.spend_lock:
            user = self.store.user(uid)
            pol = self.policy(user, scan=False) if user and user["role"] == "user" else None
            if not pol or pol["hold"]:
                return False
            caps, st, now = pol["caps"], self.store.settings(), time.time()
            mine = sum(usd for u, usd in self._reserved.values() if u == uid)
            everyone = sum(usd for _, usd in self._reserved.values())
            today = self.usage(uid, now - now % 86400)["ai_usd"]
            if today is None or today + mine + estimate > caps["llm.daily_budget_usd"]:
                return False
            month = self.usage(uid, _month_start(now))["ai_usd"]
            if month is None or month + mine + estimate > caps["llm.monthly_budget_usd"]:
                return False
            plat = self._platform_totals()
            if plat is None or not plat[0] + everyone + estimate < float(st["monthly_ai_usd_platform"]) \
                    or plat[1] + everyone + estimate > float(st["daily_ai_usd_platform"]):
                return False
            if key in self._reserved or not self._take_paid_slot(uid):
                return False
            self._reserved[key] = (uid, estimate)
            return True

    def _settle(self, key: tuple[int, str], usd: float) -> None:
        with self.spend_lock:
            if self._reserved.pop(key, None) is not None and math.isfinite(usd) and usd > 0:
                self._since_scan += usd

    def _abandon(self, channel_id: int) -> None:
        """A channel closed with calls still reserved (the agent exited mid-call): their cost is unknown, so each
        counts at its estimate for 30 days."""
        with self.spend_lock:
            lost = [k for k in self._reserved if k[0] == channel_id]
            if not lost:
                return
            history = json.loads(self.store.get_kv("uncertain_costs") or "[]")
            now = time.time()
            history = [h for h in history if h[0] >= now - 30 * 86400]
            for k in lost:
                usd = self._reserved.pop(k)[1]
                history.append([now, usd])
                self._since_scan += usd
            self.store.set_kv("uncertain_costs", json.dumps(history))

    def _permit_calls(self, uid: str, channel: socket.socket) -> None:
        """One private socket per cell. Two protocols:

        * Reservations (current agents): `R <id> <usd>` -> `Y <id>` / `N <id>`; then `S <id> <actual usd>` or
          `U <id> <usd>` (outcome unknown; the agent recorded it at its estimate). Calls run concurrently; each is
          admitted against recorded spend plus every reservation in flight.
        * Legacy (older agents): `<usd>` -> `Y`/`N`, then `D` (done) or `?` (unknown): serialized through usage
          recording, and an unknown outcome blocks all spending until an administrator checks it."""
        cid = id(channel)
        try:
            with channel, channel.makefile("rb") as reader:
                while line := reader.readline(64):
                    parts = line.split()
                    if parts[:1] in ([b"R"], [b"S"], [b"U"]) and len(parts) == 3:
                        key = (cid, parts[1].decode()[:16])
                        if parts[0] == b"R":
                            ok = self._admit(uid, key, float(parts[2]))
                            channel.sendall((b"Y " if ok else b"N ") + parts[1] + b"\n")
                        else:
                            self._settle(key, float(parts[2]))
                        continue
                    if not self._permit_legacy(uid, channel, reader, float(line)):
                        return
        except (OSError, ValueError):
            return
        finally:
            self._abandon(cid)

    def _permit_legacy(self, uid: str, channel: socket.socket, reader: Any, estimate: float) -> bool:
        with self.spend_lock:
            user = self.store.user(uid)
            pol = self.policy(user, estimate) if user and user["role"] == "user" else None
            now = time.time()
            today = self.usage(uid, now - now % 86400)["ai_usd"]
            if (not pol or pol["hold"] or today is None or not 0 < estimate < math.inf
                    or today + estimate > pol["caps"]["llm.daily_budget_usd"] or not self._take_paid_slot(uid)):
                channel.sendall(b"N")
                return True
            self._billing_active = True
            try:
                self.store.set_kv("unsettled_call", str(int(now)))
                channel.settimeout(180)
                channel.sendall(b"Y")
                if reader.read(1) != b"D":
                    return False
                self.store.set_kv("unsettled_call", None)
                channel.settimeout(None)
                return True
            finally:
                self._billing_active = False

    # ------------------------------------------------------------ background
    def start_background(self, catalog: bool = True) -> None:
        if catalog:
            self.ensure_catalog()
        threading.Thread(target=self._loop, daemon=True, name="cells").start()

    def shutdown(self) -> None:
        self._stop.set()
        self.stop_catalog()
        self.stop_all()

    # ------------------------------------------------------------ the shared listing catalog
    def catalog_config(self) -> Path:
        """The catalog's own folder and config: no profile, no AI, no applications. Discovery settings only."""
        d = self.catalog_db.parent
        _check_folder(d, "catalog.log")
        d.mkdir(mode=0o700, parents=True, exist_ok=True)
        cfg = d / "config.yaml"
        raw = _read_private(cfg)
        data = (yaml.safe_load(raw) if raw else None) or {}
        data.update({"data_dir": str(d), "profile_path": str(d / "profile.yaml"), "db_path": str(self.catalog_db),
                     "candidate_facts_path": str(d / "candidate.yaml")})
        data["llm"] = {**(data.get("llm") or {}), "provider": "none"}
        data["application"] = {**(data.get("application") or {}), "dry_run": True}
        _write_private(cfg, yaml.safe_dump(data, sort_keys=False))
        return cfg

    def ensure_catalog(self) -> None:
        """Keep the one crawler running (restarted at most every 5 minutes if it exits)."""
        p = self.catalog_proc
        if p is not None and p.poll() is None:
            return
        if time.time() - self.catalog_started < 300:
            return
        d = self.catalog_db.parent
        cfg = self.catalog_config()
        env = _child_env(d, agent=False)
        env.update({"INTERNPILOT_CONFIG": str(cfg), "INTERNPILOT_MODEL_CACHE": str(self.root / "models"),
                    "INTERNPILOT_DRY_RUN": "1"})
        self._pythonpath(env)
        logf = d / "catalog.log"
        if logf.exists() and logf.stat().st_size > 5_000_000:
            logf.replace(d / "catalog.log.1")
        out = os.fdopen(_open_log(logf), "ab")
        cmd = self._confined(d, [sys.executable, "-P", "-m", "internpilot", "catalog"], CATALOG_OOM_SCORE,
                             ro=[p for p in self._shared_ro() if p != str(d)], rw=[str(self.root / "models")])
        self.catalog_proc = subprocess.Popen(cmd, cwd=str(d), env=env,
                                             stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                             start_new_session=True, umask=0o077)
        out.close()
        self.catalog_started = time.time()
        self.event("catalog_started", None)
        log.info("listing catalog started")

    def stop_catalog(self) -> None:
        p = self.catalog_proc
        if p is None or p.poll() is not None:
            return
        try:
            os.killpg(p.pid, signal.SIGTERM)
            p.wait(30)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    def _loop(self) -> None:
        while not self._stop.wait(30):
            try:
                self.tick()
            except Exception:  # noqa: BLE001 - the loop must survive anything
                log.exception("cell scheduler")

    def tick(self) -> None:
        now = time.time()
        if self.catalog_started:
            self.ensure_catalog()
        over = self.platform_over_budget()
        if over != getattr(self, "_was_over", over):  # crossed the platform budget: agents restart under it
            log.warning("platform AI budget %s: restarting beta agents", "reached" if over else "clear again")
            self.restart_users()
        self._was_over = over
        idle = int(self.store.setting("idle_minutes")) * 60
        for c in list(self.cells.values()):
            if c.proc.poll() is not None:
                self._exited(c)
                continue
            rss = _rss_mb(c.proc.pid)
            c.heavy_ticks = c.heavy_ticks + 1 if rss > CELL_MAX_MB else 0
            if c.heavy_ticks >= 2:  # a minute above the ceiling: restart it before it takes the gateway down
                self.stop(c.user_id, f"using {rss:.0f} MB, over the {CELL_MAX_MB} MB limit")
                self.crashes.setdefault(c.user_id, []).append(now)
                continue
            busy = self.pending_work(c.user_id) > 0
            # A background run frees its slot a minute after its cycle finished (measured 2026-12-17 on the beta
            # server: discovery + scoring took 27 s median, 155 s p90, but the run held the slot for 15 minutes).
            if (c.reason == "scheduled" and not busy and c.last_used <= c.started + 1 and now > c.keep_until
                    and (done := self.cycle_done_at(c.user_id)) and done > c.started and now - done > 60):
                self.stop(c.user_id, "background run finished")
                continue
            limit = 900 if c.reason == "scheduled" else idle
            if now - c.last_used > limit and not (busy and now - c.started < 3600) and now > c.keep_until:
                self.stop(c.user_id, "idle")
        # Wake one account in turn: the one that has waited longest, if it has queued work or hasn't refreshed its
        # listings for six hours. Fair: each run is bounded and every account gets a turn before any gets two.
        st = self.store.settings()
        from sqlalchemy import select

        from .store import users

        rows = self.store.all(select(users).where(users.c.status == "active"))
        cap = int(st["max_running_agents"])
        if len([c for c in self.cells.values() if c.proc.poll() is None]) >= cap:
            return
        due = []
        for u in rows:
            if u["id"] in self.cells or not self.folder(u["id"]).exists():
                continue
            if u["role"] != "admin" and (not st["agents_enabled"] or not u["agent_authorized"]):
                continue
            if self.crashing(u["id"]):  # repeated unexpected exits: wait before trying in the background again
                continue
            last = self.last_run.get(u["id"], 0)
            if self.pending_work(u["id"]) or now - last > 6 * 3600:
                due.append((last, u))
        if due:
            due.sort(key=lambda t: t[0])
            u = due[0][1]
            threading.Thread(target=self.get, args=(u, "scheduled"), daemon=True).start()


def _month_start(now: float) -> float:
    import calendar

    t = time.gmtime(now)
    return float(calendar.timegm((t.tm_year, t.tm_mon, 1, 0, 0, 0)))


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _tree(pid: int) -> list[Any]:
    import psutil

    try:
        root = psutil.Process(pid)
        return [root, *root.children(recursive=True)]
    except psutil.Error:
        return []


def _rss_mb(pid: int) -> float:
    """Resident memory of a cell and everything under it (the sandbox launcher's exec, Playwright, Chromium).

    Use proportional shares of Chromium shared pages for enforcement. Fall back to RSS where unavailable."""
    import psutil

    total = 0
    for p in _tree(pid):
        try:
            try:
                total += p.memory_full_info().pss
            except (AttributeError, NotImplementedError, psutil.AccessDenied):
                total += p.memory_info().rss
        except psutil.Error:
            pass
    return round(total / 1_048_576, 1)


def _browsers(pid: int) -> int:
    """Browser windows open in a cell: Chromium's top-level processes (renderers carry --type=)."""
    import psutil

    n = 0
    for p in _tree(pid):
        try:
            cmd = p.cmdline()
        except psutil.Error:
            continue
        if cmd and ("chrom" in Path(cmd[0]).name or "headless_shell" in cmd[0]) and not any(
                a.startswith("--type=") for a in cmd):
            n += 1
    return n


def memory_headroom_mb() -> float | None:
    """Memory this container may still use: cgroup v2 limit minus usage (reclaimable file cache counted as free);
    the machine's MemAvailable when there is no limit. None when neither can be read (macOS)."""
    cg = Path("/sys/fs/cgroup")
    try:
        limit = (cg / "memory.max").read_text().strip()
        if limit != "max":
            used = int((cg / "memory.current").read_text())
            stat = dict(line.split() for line in (cg / "memory.stat").read_text().splitlines())
            reclaim = int(stat.get("inactive_file", 0))
            return round((int(limit) - used + reclaim) / 1_048_576, 1)
    except (OSError, ValueError):
        pass
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return round(int(line.split()[1]) / 1024, 1)
    except (OSError, ValueError):
        pass
    return None


def memory_status() -> dict[str, Any]:
    """Container memory for the health page: limit, used, swap, and OOM kills since the container started."""
    cg = Path("/sys/fs/cgroup")
    out: dict[str, Any] = {"limit_mb": None, "used_mb": None, "oom_kills": None, "headroom_mb": memory_headroom_mb()}
    try:
        limit = (cg / "memory.max").read_text().strip()
        out["limit_mb"] = None if limit == "max" else round(int(limit) / 1_048_576)
        out["used_mb"] = round(int((cg / "memory.current").read_text()) / 1_048_576)
        ev = dict(line.split() for line in (cg / "memory.events").read_text().splitlines())
        out["oom_kills"] = int(ev.get("oom_kill", 0))
    except (OSError, ValueError):
        pass
    return out
