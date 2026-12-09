"""Phase 6: failure and recovery against real processes and real sockets.

Covers: graceful shutdown on SIGTERM mid-run, SIGKILL mid-run and restart (no duplicate submissions, no stuck
jobs, no orphaned browsers), a second agent on the same data, a portal that goes down or stops answering while
applications are in flight, discovery during an outage, an expired portal session, and PostgreSQL connections
being dropped under a running agent.

Submissions here only ever reach the local simulated portal."""
import asyncio
import contextlib
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from collections import Counter
from pathlib import Path

import httpx
import psutil
import pytest
import yaml
from conftest import authorize_queue, live_apply

from internpilot import cli
from internpilot.agents.discovery import build_sources
from internpilot.db import Database
from internpilot.models import AppStatus, Job, JobStatus

ROOT = Path(__file__).resolve().parent.parent
pytestmark = pytest.mark.timeout(420)
BROWSERS = ("chrome", "chromium", "headless_shell")


# ------------------------------------------------------------------ helpers
def wait_until(pred, timeout: float, what: str, every: float = 0.25):
    end = time.time() + timeout
    while time.time() < end:
        with contextlib.suppress(Exception):
            if pred():
                return
        time.sleep(every)
    raise AssertionError(f"timed out after {timeout:.0f}s waiting for {what}")


def browser_pids(pid: int) -> list[int]:
    try:
        return [c.pid for c in psutil.Process(pid).children(recursive=True)
                if any(b in (c.name() or "").lower() for b in BROWSERS)]
    except psutil.Error:
        return []


def alive(pids: list[int]) -> list[int]:
    out = []
    for p in pids:
        with contextlib.suppress(psutil.Error):
            if psutil.Process(p).status() != psutil.STATUS_ZOMBIE:
                out.append(p)
    return out


def counts(db: Database) -> Counter:
    return Counter(db.job_counts())


def write_cfg(settings, tmp_path, base: str, n: int, **app) -> str:
    application = {"resume_path": settings.application.resume_path, "dry_run": False, "auto_submit": True,
                   "min_seconds_between": 0, "per_host_start_seconds": 0, "workers": 2, "per_domain_concurrency": 2, "page_timeout_ms": 15000,
                   "max_per_day": 500}
    application.update(app)
    data = {"data_dir": settings.data_dir, "profile_path": settings.profile_path, "db_path": settings.db_path,
            "llm": {"provider": "none"}, "matching": {"embedder": "hashing", "auto_apply_threshold": 60, "auto_queue": True},
            "discovery": {"fixture_url": f"{base}/api/jobs?bench={n}", "interval_minutes": 60, "directory": False,
                          "community": False},
            "application": application}
    p = tmp_path / "agent.yaml"
    p.write_text(yaml.safe_dump(data))
    prequeue(str(p))
    return str(p)


def prequeue(cfg: str) -> None:
    """Discover and score in this process, then Apply all with Auto Submit on, before the agent process starts:
    only an Apply click authorizes submissions, and the agent picks the authorized queue up when it starts."""
    from internpilot.config import load_settings
    from internpilot.container import build

    s = load_settings(cfg)
    s.llm.provider = "none"
    c = build(s)
    try:
        c.discovery.run()
        c.matching.score_pending()
        authorize_queue(c)
    finally:
        c.browser.stop()
        c.db.close()


class Agent:
    """`python -m internpilot start` in its own process, as a person would run it."""

    def __init__(self, cfg: str, log: Path):
        self.log = log
        self.f = open(log, "ab")  # noqa: SIM115
        env = {**os.environ, "INTERNPILOT_LLM": "none", "PYTHONUNBUFFERED": "1"}
        self.p = subprocess.Popen([sys.executable, "-m", "internpilot", "start", "--no-dashboard", "--skip-build",
                                   "--config", cfg], cwd=ROOT, stdout=self.f, stderr=subprocess.STDOUT, env=env)

    @property
    def pid(self) -> int:
        return self.p.pid

    def text(self) -> str:
        return self.log.read_text(errors="replace")

    def close(self) -> None:
        if self.p.poll() is None:
            self.p.kill()
            self.p.wait(10)
        self.f.close()


@pytest.fixture
def agents():
    started: list[Agent] = []
    yield started
    for a in started:
        a.close()


@pytest.fixture
def latency(reset_portal):
    def set_ms(ms: int) -> None:
        httpx.post(f"{reset_portal}/api/latency", params={"ms": ms})
    yield set_ms
    set_ms(0)


def assert_no_duplicates(subs) -> None:
    per_job = Counter(s["job"] for s in subs)
    assert not per_job or max(per_job.values()) == 1, per_job


# ------------------------------------------------------------------ process-level failures
def test_sigterm_winds_down_gracefully(settings, tmp_path, reset_portal, latency, submissions, agents):
    n = 10
    cfg = write_cfg(settings, tmp_path, reset_portal, n)
    latency(500)
    a = Agent(cfg, tmp_path / "agent.log")
    agents.append(a)
    db = Database(settings.db_path)
    wait_until(lambda: counts(db)["submitted"] >= 1 and counts(db)["applying"] >= 1, 180, "a run in progress")
    chromes = browser_pids(a.pid)
    assert chromes, "the agent drives a real browser"

    # A second agent on the same data refuses to start instead of racing the first one.
    second = Agent(cfg, tmp_path / "second.log")
    agents.append(second)
    assert second.p.wait(60) != 0 and "already running" in second.text()

    t0 = time.time()
    a.p.send_signal(signal.SIGTERM)
    assert a.p.wait(90) == 0, a.text()[-3000:]
    took = time.time() - t0
    out = a.text()
    assert "Shutting down: signal SIGTERM" in out or "Shutting down after" in out
    assert "InternPilot stopped" in out

    c = counts(db)
    subs = submissions()
    assert c["applying"] == 0, c                 # nothing left half-done
    assert c["submit_uncertain"] == 0, c         # nothing was cut off after Submit
    assert c["submitted"] == len(subs) and c["submitted"] < n, (c, len(subs))
    assert c["queued_auto"] >= 1                 # the rest waits for the next start
    assert_no_duplicates(subs)
    wait_until(lambda: not alive(chromes), 20, "browser processes to exit")
    with cli.agent_lock(Path(settings.data_dir)):  # the lock went with the process
        pass
    print(f"graceful shutdown took {took:.1f}s")


def test_sigkill_mid_run_then_restart_recovers(settings, tmp_path, reset_portal, latency, submissions, agents):
    n = 12
    cfg = write_cfg(settings, tmp_path, reset_portal, n)
    latency(600)
    a = Agent(cfg, tmp_path / "agent.log")
    agents.append(a)
    db = Database(settings.db_path)
    wait_until(lambda: counts(db)["submitted"] >= 2 and counts(db)["applying"] >= 1, 180, "a run in progress")
    chromes = browser_pids(a.pid)
    a.p.kill()                                  # SIGKILL: no cleanup code runs at all
    a.p.wait(10)
    at_kill = counts(db)
    assert at_kill["applying"] >= 1, at_kill
    # Orphaned browsers exit on their own: the Playwright driver sees its pipe close.
    wait_until(lambda: not alive(chromes), 30, "orphaned browser processes to exit")

    latency(0)
    b = Agent(cfg, tmp_path / "agent2.log")
    agents.append(b)
    wait_until(lambda: "Recovered interrupted work" in " ".join(e["message"] for e in db.events(limit=500)), 120,
               "restart recovery")
    wait_until(lambda: counts(db)["queued_auto"] == 0 and counts(db)["applying"] == 0
               and db.get_state("activity") == "idle", 240, "the restarted agent to finish the queue")
    b.p.send_signal(signal.SIGTERM)
    assert b.p.wait(90) == 0

    c = counts(db)
    subs = submissions()
    assert_no_duplicates(subs)                  # nothing was submitted twice
    assert c["applying"] == 0
    # Every portal submission is either verified in the database, or flagged for the user to confirm:
    # a job killed after Submit is never retried automatically.
    assert c["submitted"] <= len(subs) <= c["submitted"] + c["submit_uncertain"], (c, len(subs))
    # Every job reached an outcome (some bench forms ask questions the example profile can't answer).
    assert c["submitted"] + c["submit_uncertain"] + c["needs_input"] == n, c
    for j in db.list_jobs(status=JobStatus.SUBMIT_UNCERTAIN.value, limit=50):
        assert sum(1 for s in subs if s["job"] in j.apply_url) <= 1


# ------------------------------------------------------------------ network failures
class FlakyProxy:
    """A TCP proxy in front of the simulated portal that can refuse connections (reset) or swallow them
    (accept and never answer), and cuts open connections when it goes down."""

    def __init__(self, target_port: int):
        self.target = target_port
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        self.port = s.getsockname()[1]
        s.close()
        self.mode = "up"
        self.conns: set[asyncio.StreamWriter] = set()
        self.loop = asyncio.new_event_loop()
        started = threading.Event()
        threading.Thread(target=self._run, args=(started,), daemon=True).start()
        started.wait(5)

    def _run(self, started: threading.Event) -> None:
        asyncio.set_event_loop(self.loop)
        self.server = self.loop.run_until_complete(asyncio.start_server(self._handle, "127.0.0.1", self.port))
        started.set()
        self.loop.run_forever()

    async def _pipe(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        with contextlib.suppress(Exception):
            while data := await r.read(65536):
                w.write(data)
                await w.drain()
        with contextlib.suppress(Exception):
            w.close()

    async def _handle(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        if self.mode == "refuse":
            w.transport.abort()
            return
        if self.mode == "blackhole":
            self.conns.add(w)
            await asyncio.sleep(3600)
            return
        try:
            ur, uw = await asyncio.open_connection("127.0.0.1", self.target)
        except OSError:
            w.transport.abort()
            return
        self.conns.update((w, uw))
        await asyncio.gather(self._pipe(r, uw), self._pipe(ur, w))
        self.conns.difference_update((w, uw))

    def set(self, mode: str) -> None:
        def apply() -> None:
            self.mode = mode
            if mode != "up":
                for w in list(self.conns):
                    w.transport.abort()
                self.conns.clear()
        self.loop.call_soon_threadsafe(apply)
        time.sleep(0.1)

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def close(self) -> None:
        self.set("refuse")
        self.loop.call_soon_threadsafe(self.server.close)


@pytest.fixture
def proxy(reset_portal):
    p = FlakyProxy(int(reset_portal.rsplit(":", 1)[1]))
    yield p
    p.close()


def _queue(c, base: str, n: int, workers: int = 2) -> list[Job]:
    c.settings.discovery.fixture_url = f"{base}/api/jobs?bench={n}"
    c.settings.application.auto_submit = True
    c.settings.application.dry_run = False  # the simulated portal only
    c.settings.application.workers = workers
    c.settings.application.per_domain_concurrency = workers
    c.settings.application.retry_base_minutes = 0  # retries are due at once, so the test can run them
    c.settings.matching.auto_apply_threshold = 60
    c.discovery.sources = build_sources(c.settings)
    c.discovery.run()
    c.matching.score_pending()
    authorize_queue(c)  # Apply all with Auto Submit on
    jobs = c.db.list_jobs(status="queued_auto", limit=100)
    assert len(jobs) == n
    return jobs


@pytest.mark.parametrize("mode", ["refuse", "blackhole"])
def test_portal_outage_during_applications(container, proxy, latency, submissions, mode):
    c = container
    c.settings.application.page_timeout_ms = 6000
    n = 8
    jobs = _queue(c, proxy.base, n)
    latency(400)
    result: dict = {}
    t = threading.Thread(target=lambda: result.update(out=c.supervisor.apply_queue()))
    t.start()
    wait_until(lambda: len(submissions()) >= 1, 120, "the first submission")
    proxy.set(mode)
    t.join(300)
    assert not t.is_alive(), "the run finished despite the outage"
    statuses = Counter(c.db.get_job(j.id).status for j in jobs)
    assert statuses[JobStatus.APPLYING] == 0, statuses
    hit = statuses[JobStatus.RETRY_SCHEDULED] + statuses[JobStatus.FAILED] + statuses[JobStatus.SUBMIT_UNCERTAIN]
    assert hit >= 1, statuses                    # the outage was noticed and recorded, not ignored
    assert_no_duplicates(submissions())

    # The portal comes back: scheduled retries finish the work; nothing is submitted twice.
    proxy.set("up")
    latency(0)
    for _ in range(4):
        c.supervisor.promote_due_retries()
        c.supervisor.apply_queue()
    final = Counter(c.db.get_job(j.id).status for j in jobs)
    subs = submissions()
    assert_no_duplicates(subs)
    assert final[JobStatus.APPLYING] == 0 and final[JobStatus.QUEUED_AUTO] == 0, final
    assert final[JobStatus.SUBMITTED] + final[JobStatus.SUBMIT_UNCERTAIN] + final[JobStatus.NEEDS_INPUT] == n, final
    assert final[JobStatus.SUBMITTED] <= len(subs) <= n


def test_discovery_survives_an_outage(container, proxy):
    c = container
    c.settings.discovery.fixture_url = f"{proxy.base}/api/jobs?bench=5"
    c.discovery.sources = build_sources(c.settings)
    proxy.set("refuse")
    out = c.discovery.run()
    assert out["errors"] >= 1 and out["new"] == 0
    assert any("retry" in e["message"] for e in c.db.events(limit=50))
    proxy.set("up")
    out = c.discovery.run()
    assert out["new"] == 5, out


# ------------------------------------------------------------------ sessions
def _state(path: Path, value: str) -> None:
    import json

    path.write_text(json.dumps({"cookies": [{"name": "sim_session", "value": value, "domain": "127.0.0.1",
                                            "path": "/", "expires": -1, "httpOnly": True, "secure": False,
                                            "sameSite": "Lax"}], "origins": []}))


def test_expired_portal_session_pauses_then_resumes(container, submissions):
    c = container
    base = c.settings.discovery.fixture_url.rsplit("/api", 1)[0]
    job = Job(source="test", external_id="/session/7", company="Session Co", title="Software Engineering Intern",
              location="Atlanta, GA", description="Python, C++, Linux", apply_url=f"{base}/session/7", ats="sim")
    c.db.save_job(job)
    _state(c.settings.storage_state_path, "expired")
    app = live_apply(c, job)
    assert app.status == AppStatus.NEEDS_LOGIN, app.error
    assert c.db.get_job(job.id).status == JobStatus.NEEDS_LOGIN
    assert submissions() == []

    _state(c.settings.storage_state_path, "valid")  # what `internpilot login URL` saves after you sign in
    c.db.set_job_status(job.id, JobStatus.QUEUED_AUTO, actor="user", reason="signed in again")
    app = live_apply(c, c.db.get_job(job.id))
    assert app.status == AppStatus.SUBMITTED, app.error
    assert len(submissions()) == 1


# ------------------------------------------------------------------ database
@pytest.mark.skipif(not os.environ.get("INTERNPILOT_TEST_PG"), reason="PostgreSQL only")
def test_postgres_connections_dropped_during_a_run(container, latency, submissions):
    from sqlalchemy import create_engine, text

    c = container
    jobs = _queue(c, c.settings.discovery.fixture_url.rsplit("/api", 1)[0], 8)
    dbname = c.db.engine.url.database
    admin = create_engine(os.environ["INTERNPILOT_TEST_PG"], isolation_level="AUTOCOMMIT")
    latency(300)
    result: dict = {}
    t = threading.Thread(target=lambda: result.update(out=c.supervisor.apply_queue()))
    t.start()
    killed = 0
    try:
        while t.is_alive() and killed < 6:
            time.sleep(1.5)
            with admin.connect() as conn:
                killed += conn.execute(text(
                    "SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity "
                    "WHERE datname = :d AND pid <> pg_backend_pid()"), {"d": dbname}).scalar() or 0
        t.join(300)
    finally:
        admin.dispose()
    assert killed >= 1 and not t.is_alive()
    # Whatever a dropped connection interrupted is recovered like a crash; then the queue finishes.
    latency(0)
    for _ in range(3):
        c.supervisor.promote_due_retries()
        c.supervisor.apply_queue()
    final = Counter(c.db.get_job(j.id).status for j in jobs)
    subs = submissions()
    assert_no_duplicates(subs)
    assert final[JobStatus.APPLYING] == 0, final
    assert final[JobStatus.SUBMITTED] <= len(subs) <= final[JobStatus.SUBMITTED] + final[JobStatus.SUBMIT_UNCERTAIN]
