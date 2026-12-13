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
import secrets
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from ..tenant import LOCKED
from .crypto import Keys
from .store import Store

log = logging.getLogger(__name__)

# Do not pass the gateway environment (mail, setup credentials, deployment keys) to children.
_RUNTIME = ("PATH", "LANG", "LC_ALL", "TZ", "DISPLAY", "XAUTHORITY", "PLAYWRIGHT_BROWSERS_PATH",
            "SSL_CERT_FILE", "SSL_CERT_DIR", "PYTHONUNBUFFERED", "INTERNPILOT_LOG_LEVEL", "INTERNPILOT_LOG_FORMAT")
_AGENT = ("ANTHROPIC_API_KEY", "INTERNPILOT_LLM", "INTERNPILOT_GMAIL_CLIENT_ID",
          "INTERNPILOT_OUTLOOK_CLIENT_ID", "INTERNPILOT_OUTLOOK_TENANT")


def _child_env(home: Path, *, agent: bool) -> dict[str, str]:
    allowed = _RUNTIME + _AGENT if agent else _RUNTIME
    env = {k: os.environ[k] for k in allowed if k in os.environ}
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


class CellManager:
    def __init__(self, root: Path, store: Store, keys: Keys, public_url: str | None) -> None:
        self.root, self.store, self.keys, self.public_url = Path(root), store, keys, public_url
        self.users_dir = self.root / "users"
        self.users_dir.mkdir(parents=True, exist_ok=True)
        self.catalog_db = self.root / "catalog" / "internpilot.db"
        self.cells: dict[str, Cell] = {}
        self.lock = threading.RLock()
        self.spend_lock = threading.Lock()
        self._billing_active = False
        self.starting: dict[str, threading.Event] = {}
        self._stop = threading.Event()
        self.last_run: dict[str, float] = {}
        self.catalog_proc: subprocess.Popen[bytes] | None = None
        self.catalog_started = 0.0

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
        if not cfg.exists():
            cfg.write_text(yaml.safe_dump(self._base_config(d), sort_keys=False))
            cfg.chmod(0o600)
        return d

    @staticmethod
    def _base_config(d: Path) -> dict[str, Any]:
        return {"data_dir": str(d), "profile_path": str(d / "profile.yaml"), "db_path": str(d / "internpilot.db"),
                "candidate_facts_path": str(d / "candidate.yaml"),
                "application": {"dry_run": True, "workers": 1, "max_per_day": 15}}

    def _fix_paths(self, d: Path) -> Path:
        """Pin a config's file locations to its own folder (a migrated config may name the old ones)."""
        cfg = d / "config.yaml"
        data = yaml.safe_load(cfg.read_text()) if cfg.exists() else {}
        data = data or {}
        want = self._base_config(d)
        changed = False
        for k in ("data_dir", "profile_path", "db_path", "candidate_facts_path"):
            if data.get(k) != want[k]:
                data[k], changed = want[k], True
        if changed or not cfg.exists():
            cfg.write_text(yaml.safe_dump(data, sort_keys=False))
            cfg.chmod(0o600)
        return cfg

    # ------------------------------------------------------------ policy
    def policy(self, user: dict[str, Any], estimate: float = 0) -> dict[str, Any] | None:
        """None for the administrator (the owner's own agent runs as before)."""
        if user["role"] == "admin":
            return None
        st = self.store.settings()
        lim = {**{k: st[k] for k in ("max_per_day", "workers", "daily_ai_usd", "outreach_per_day")},
               **json.loads(user.get("limits") or "{}")}
        hold = (not st["agents_enabled"] or not user["agent_authorized"] or user["status"] != "active"
                or self.platform_over_budget(estimate))
        # Older administrator overrides stored whole counts as JSON floats.
        for key in ("workers", "outreach_per_day", "max_per_day"):
            if isinstance(lim[key], float) and lim[key].is_integer():
                lim[key] = int(lim[key])
        ai = 0.0 if hold else float(lim["daily_ai_usd"])  # held: no AI spend at all, whatever starts it
        # Research is a sublimit of the shared daily budget.
        return {"role": "user", "locked": LOCKED, "hold": hold,
                "caps": {"application.max_per_day": lim["max_per_day"], "application.workers": lim["workers"],
                         "llm.daily_budget_usd": ai, "outreach.daily_cap": lim["outreach_per_day"],
                         "outreach.research_budget": int(ai)}}

    def env(self, user: dict[str, Any], port: int, secret: str) -> dict[str, str]:
        d = self.folder(user["id"])
        env = _child_env(d, agent=True)
        env.update({
            "INTERNPILOT_CONFIG": str(self._fix_paths(d)),
            "INTERNPILOT_DASHBOARD_HOST": "127.0.0.1", "INTERNPILOT_DASHBOARD_PORT": str(port),
            "INTERNPILOT_GATEWAY_SECRET": secret,
            "INTERNPILOT_CELL_ROLE": user["role"],
            "INTERNPILOT_SECRET_KEY": self.keys.agent_key(user["id"]),
            "INTERNPILOT_SECRETS_FILE": str(d / "secrets.enc"),
            "INTERNPILOT_MODEL_CACHE": str(self.root / "models"),
        })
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
                    self.cells.pop(uid, None)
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
        cap = max(1, int(self.store.setting("max_running_agents")))
        running = [c for c in self.cells.values() if c.proc.poll() is None and c.user_id != uid]
        if len(running) < cap:
            return True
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
        parent, child = socket.socketpair()
        managed = user["role"] == "user"
        if managed:
            env["INTERNPILOT_BUDGET_FD"] = str(child.fileno())
        try:
            with child, open(logf, "ab") as out:
                proc = subprocess.Popen(
                    [sys.executable, "-P", "-m", "internpilot", "start", "--skip-build"],
                    cwd=str(d), env=env, stdout=out, stderr=subprocess.STDOUT,
                    pass_fds=(child.fileno(),) if managed else (),
                    stdin=subprocess.DEVNULL, start_new_session=True, umask=0o077)
        except Exception:
            parent.close()
            raise
        if managed:
            threading.Thread(target=self._permit_calls, args=(user["id"], parent), daemon=True).start()
        else:
            parent.close()
        cell = Cell(user["id"], port, secret, proc, reason=reason)
        self.cells[user["id"]] = cell
        self.last_run[user["id"]] = time.time()
        log.info("agent started for an account (%s)", reason)
        return cell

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
        try:
            os.killpg(cell.proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            return
        threading.Thread(target=self._reap, args=(cell,), daemon=True).start()

    @staticmethod
    def _reap(cell: Cell) -> None:
        try:
            cell.proc.wait(60)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(cell.proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            cell.proc.wait(5)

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
                 "ready": c.ready, "rss_mb": _rss_mb(c.proc.pid)}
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
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2)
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
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2)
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
        from sqlalchemy import select

        from .store import users

        start = time.time() - 30 * 86400
        if not self._billing_active and self.store.get_kv("unsettled_call"):
            return None
        # Deleted accounts retain only anonymous aggregate costs, conservatively for 30 days.
        history = json.loads(self.store.get_kv("retired_costs") or "[]")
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

    def _permit_calls(self, uid: str, channel: socket.socket) -> None:
        """One private socket per cell. Serialize paid calls through durable usage recording."""
        with channel, channel.makefile("rb") as reader:
            try:
                while line := reader.readline(64):
                    estimate = float(line)
                    with self.spend_lock:
                        user = self.store.user(uid)
                        pol = self.policy(user, estimate) if user and user["role"] == "user" else None
                        now = time.time()
                        today = self.usage(uid, now - now % 86400)["ai_usd"]
                        if (not pol or pol["hold"] or today is None or not 0 < estimate < math.inf
                                or today + estimate > pol["caps"]["llm.daily_budget_usd"]):
                            channel.sendall(b"N")
                            continue
                        self._billing_active = True
                        try:
                            self.store.set_kv("unsettled_call", str(int(now)))
                            channel.settimeout(180)
                            channel.sendall(b"Y")
                            if reader.read(1) != b"D":
                                return
                            self.store.set_kv("unsettled_call", None)
                            channel.settimeout(None)
                        finally:
                            self._billing_active = False
            except (OSError, ValueError):
                return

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
        data = (yaml.safe_load(cfg.read_text()) if cfg.exists() else None) or {}
        data.update({"data_dir": str(d), "profile_path": str(d / "profile.yaml"), "db_path": str(self.catalog_db),
                     "candidate_facts_path": str(d / "candidate.yaml")})
        data["llm"] = {**(data.get("llm") or {}), "provider": "none"}
        data["application"] = {**(data.get("application") or {}), "dry_run": True}
        cfg.write_text(yaml.safe_dump(data, sort_keys=False))
        cfg.chmod(0o600)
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
        logf = d / "catalog.log"
        if logf.exists() and logf.stat().st_size > 5_000_000:
            logf.replace(d / "catalog.log.1")
        out = open(logf, "ab")  # noqa: SIM115 - handed to the child process
        self.catalog_proc = subprocess.Popen([sys.executable, "-P", "-m", "internpilot", "catalog"], cwd=str(d), env=env,
                                             stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                             start_new_session=True, umask=0o077)
        out.close()
        self.catalog_started = time.time()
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
                with self.lock:
                    self.cells.pop(c.user_id, None)
                continue
            busy = self.pending_work(c.user_id) > 0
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
            last = self.last_run.get(u["id"], 0)
            if self.pending_work(u["id"]) or now - last > 6 * 3600:
                due.append((last, u))
        if due:
            due.sort(key=lambda t: t[0])
            u = due[0][1]
            threading.Thread(target=self.get, args=(u, "scheduled"), daemon=True).start()


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _rss_mb(pid: int) -> float:
    """Resident memory of a cell and its children (Chromium), Linux only."""
    total = 0
    try:
        pids = [pid] + [int(p) for p in Path(f"/proc/{pid}/task/{pid}/children").read_text().split()]
        for p in pids:
            for line in Path(f"/proc/{p}/status").read_text().splitlines():
                if line.startswith("VmRSS:"):
                    total += int(line.split()[1])
    except (OSError, ValueError):
        return 0.0
    return round(total / 1024, 1)
