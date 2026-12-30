"""Supervisor Agent: orchestrates discover -> score -> apply, enforces policy.

Policy enforced here (not by any LLM):
  * daily application cap and minimum spacing between submissions
  * auto-submit / dry-run switches
  * pause / resume / stop from the dashboard, plus an emergency-stop file
  * jobs blocked on a question resume automatically once you answer it
  * one application pool at a time; it may work on already-queued jobs while discovery and scoring run (089)
"""
from __future__ import annotations

import functools
import json
import os
import threading
import time
from collections.abc import Callable

from ..config import Settings
from ..core.worker_pool import WorkerPool
from ..db import Database
from ..models import JobStatus
from ..notify import notify
from .application import ApplicationAgent
from .discovery import DiscoveryAgent
from .matching import MATCH_VERSION, MatchingAgent

APPLY_READY = [JobStatus.QUEUED_AUTO.value]


class Supervisor:
    def __init__(self, settings: Settings, db: Database, discovery: DiscoveryAgent, matching: MatchingAgent,
                 application: ApplicationAgent, human_runner: Callable[[str], None] | None = None,
                 sleep: Callable[[float], None] = time.sleep):
        self.s = settings
        self.db = db
        self.discovery = discovery
        self.matching = matching
        self.application = application
        self.human_runner = human_runner
        self._human_lock = threading.Lock()
        self._human_active: set[str] = set()
        self._pool_lock = threading.Lock()  # one application pool at a time (one agent process per tenant: agent_lock)
        self._pacing: dict[str, dict[str, float]] = {}  # submit and host spacing, kept from one pool to the next
        self.sleep = sleep
        self._wake = threading.Event()
        # Process shutdown (SIGTERM, Ctrl+C): like an emergency stop for this process only. Nothing is persisted,
        # so the next start runs normally; in-flight applications go back to the queue.
        self.shutdown = threading.Event()
        self.reloader: Callable[[], object] | None = None  # re-reads config/profile edited from the dashboard
        self.mail = None  # read-only Outlook; polled on its own thread while connected
        self._last_beat = 0.0
        if self.db.get_state("mode") is None:
            self.db.set_state("mode", "running")
        # Emergency stop reaches applications already in flight (checked before each form step and Submit).
        application.halted = lambda: self.shutdown.is_set() or self.db.get_state("halt_inflight") == "1"
        matching.stopping = self.shutdown.is_set  # scoring stops between batches on shutdown
        # Discovery reads a posting, then saves the whole row. Holding the database lock across each such step keeps a
        # worker's claim or outcome from landing in between and being overwritten (the job would be applied to twice).
        for step in ("ingest", "_confirm_open", "_close_missing"):
            setattr(discovery, step, self._atomic(getattr(discovery, step)))

    def _atomic(self, step: Callable) -> Callable:
        @functools.wraps(step)
        def locked(*args, **kw):
            with self.db._lock:
                return step(*args, **kw)
        return locked

    # ------------------------------------------------------------ controls
    @property
    def mode(self) -> str:
        if self.s.stop_file.exists():
            return "stopped"
        from .. import tenant

        if tenant.policy().get("hold"):  # the beta administrator paused every beta user's agent
            return "paused"
        return self.db.get_state("mode", "running") or "running"

    def set_mode(self, mode: str) -> None:
        assert mode in {"running", "paused", "stopped"}
        if mode == "running" and self.s.stop_file.exists():
            self.s.stop_file.unlink()
        if mode == "running":
            self.db.set_state("halt_inflight", "0")
        self.db.set_state("mode", mode)
        self.db.log(f"Agent {mode}", "supervisor")
        self._wake.set()

    def _halted(self) -> bool:
        return self.shutdown.is_set() or self.mode in {"paused", "stopped"}

    def request_shutdown(self, reason: str = "shutdown requested") -> None:
        """Wind down: start nothing new; in-flight applications stop before their next step or Submit click."""
        if not self.shutdown.is_set():
            self.shutdown.set()
            self.db.log(f"Shutting down: {reason}", "supervisor", "warn")
        self._wake.set()

    def emergency_stop(self, reason: str = "emergency stop") -> None:
        """Stop now: no new applications; in-flight ones abort before their next form step or Submit click
        and go back to the queue. The process (and the dashboard) stays up until someone presses Resume."""
        self.db.set_state("halt_inflight", "1")
        self.db.set_state("mode", "stopped")
        self.db.log(f"EMERGENCY STOP: {reason}", "supervisor", "warn")
        self._wake.set()

    def heartbeat(self, force: bool = False) -> None:
        now = time.time()
        if force or now - self._last_beat >= 10:
            self._last_beat = now
            self.db.set_state("agent_heartbeat", f"{now:.0f}")
            self.snapshot_report(now)

    def snapshot_report(self, now: float | None = None) -> None:
        """Every 6 hours, the last 24 hours' Flight Report as plain numbers in `state.flight_report_daily`: the
        gateway emails it to people who asked for it (it reads only this row; agents have no mail credentials)."""
        import json

        now = now or time.time()
        try:
            last = float(self.db.get_state("flight_report_daily_at") or 0)
        except ValueError:
            last = 0.0
        if now - last < 6 * 3600:
            return
        try:
            from ..dashboard.flight_report import flight_report

            r = flight_report(self.db, 24)
            keep = {k: r[k] for k in ("discovered", "qualified", "submitted", "prepared", "failed", "uncertain",
                                      "needs_review", "recruiters_found", "time_saved_minutes")}
            keep["responses"] = {k: int(v) for k, v in (r.get("responses") or {}).items()}
            keep["top"] = [{"company": t.get("company", ""), "title": t.get("title", ""), "score": t.get("score")}
                           for t in (r.get("top_matches") or [])[:3]]
            keep["at"] = int(now)
            self.db.set_state("flight_report_daily", json.dumps(keep))
            self.db.set_state("flight_report_daily_at", f"{now:.0f}")
        except Exception as e:  # noqa: BLE001 - a report must never stop the agent
            self.db.log(f"Flight report snapshot failed: {type(e).__name__}", "supervisor", "warn")

    # ------------------------------------------------------------ cycle
    def run_cycle(self, discover: bool = True, apply: bool = True) -> dict:
        out: dict = {}
        if self._halted():
            return {"mode": self.mode}
        if self.reloader is not None:
            self.reloader()
        self.heartbeat()
        self.db.set_state("activity", "discovering")
        early: dict[str, int] = {}
        applying = self._apply_in_background(early) if discover and apply and self._can_overlap() else None
        try:
            if discover:
                out["discovery"] = self.discovery.run()
            if self._halted():
                return out
            self.db.set_state("activity", "scoring")
            out["scoring"] = self.matching.score_pending()
            if discover:
                self.db.set_state("last_discovery", str(time.time()))
        finally:
            if applying is not None:
                self.db.set_state("activity", "applying")
                applying.join()
                out["applied"] = early
        self._write_waiting_answers()
        self._recheck_paused()
        self._requeue_answered()
        if apply:
            self.db.set_state("activity", "applying")
            late = self.apply_queue()  # what this pass discovered, and answered questions
            out["applied"] = {k: early.get(k, 0) + late.get(k, 0) for k in {**early, **late}}
        self.db.set_state("activity", "idle")
        self.db.set_state("last_cycle", str(time.time()))
        return out

    def _can_overlap(self) -> bool:
        """Queued jobs may be applied to during discovery, except when their scores predate the current rules (they are
        re-scored first), or when discovery is a quick local copy of the shared catalog (nothing to wait for)."""
        return not self.s.discovery.catalog_db and self.db.get_state("match_version") == MATCH_VERSION

    def _apply_in_background(self, outcomes: dict[str, int]) -> threading.Thread:
        def run() -> None:
            try:
                outcomes.update(self.apply_queue())
            except Exception as e:  # noqa: BLE001 - discovery carries on; the jobs stay queued for the next pass
                self.db.log(f"Applying error: {type(e).__name__}: {e}", "supervisor", "error")

        t = threading.Thread(target=run, name="applying", daemon=True)
        t.start()
        return t

    def discover_and_score(self, full: bool = False) -> dict:
        """Find and score new postings without applying to anything (the Discover button). Runs even while
        applying is paused; an emergency stop or shutdown still prevents it."""
        if self.shutdown.is_set() or self.mode == "stopped":
            return {}
        out: dict = {}
        self.db.set_state("last_discovery_attempt", str(time.time()))  # a failing pass waits for the next interval
        try:
            if self.reloader is not None:
                self.reloader()
            self.db.set_state("activity", "discovering")
            out["discovery"] = self.discovery.run(full=full)
            self.db.set_state("activity", "scoring")
            out["scoring"] = self.matching.score_pending()
            self.db.set_state("last_discovery", str(time.time()))
        finally:
            self.db.set_state("activity", "idle")
        return out

    def _discovery_due(self) -> bool:
        if not self.s.discovery.discover_while_paused:
            return False
        try:
            last = max(float(self.db.get_state("last_discovery") or 0),
                       float(self.db.get_state("last_discovery_attempt") or 0))
        except ValueError:
            last = 0.0
        return time.time() - last >= self._cycle_seconds()

    def _cycle_seconds(self) -> float:
        """Seconds between discovery passes. With the employer directory each board keeps its own schedule, so the
        agent wakes every tick to read whichever boards are due; an account on the shared catalog copies it every
        catalog_copy_minutes; plain sources only every interval_minutes."""
        d = self.s.discovery
        if d.catalog_db:
            return d.catalog_copy_minutes * 60
        if d.directory and getattr(self.discovery, "use_directory", False):
            return d.tick_minutes * 60
        return d.interval_minutes * 60

    def _discover_requested(self) -> bool:
        if self.db.get_state("discover_now") == "1":
            self.db.set_state("discover_now", "0")
            return True
        return False

    def apply_queue(self) -> dict:
        """Apply to every queued job through the async worker pool (one shared Chromium). One pool at a time: while
        another is active this does nothing, and the jobs stay queued."""
        if not self._pool_lock.acquire(blocking=False):
            return {}
        try:
            return self._run_pool()
        finally:
            self._pool_lock.release()

    def _run_pool(self) -> dict:
        self.recover()
        self.promote_due_retries()
        queue = self.db.list_jobs(status=APPLY_READY, order="score DESC", limit=500)
        if not queue:
            return {}

        def on_result(job, app) -> None:
            waits = {"needs_human", "needs_login", "uncertain"}
            if self.s.application.autonomy != "full":
                waits.add("needs_input")   # otherwise a rare question waits quietly in Profile
            if app.status.value in waits:
                notify("InternPilot needs you", f"{job.company}: {app.error or app.status.value}"[:180])

        pool = WorkerPool(self.s, self.db, self.application, halted=self._halted, on_result=on_result,
                          pacing=self._pacing)
        return pool.run(queue)

    def recover(self) -> dict:
        """Restart recovery: requeue jobs a dead process left mid-flight; flag interrupted submits."""
        out = self.db.recover_interrupted(inflight=self.application.inflight)
        if any(out.values()):
            self.db.log(f"Recovered interrupted work: {out}", "supervisor", "warn", data=out)
            if out["uncertain"]:
                notify("InternPilot needs you", f"{out['uncertain']} submission(s) were interrupted after Submit; "
                                                "confirm whether they went through")
        return out

    def promote_due_retries(self) -> int:
        """RETRY_SCHEDULED jobs whose backoff has elapsed go back in the queue."""
        due = self.db.due_retries()
        for job in due:
            self.db.set_job_status(job.id, JobStatus.QUEUED_AUTO, reason=f"retry {job.retry_count} due")
            self.db.log(f"Retrying {job.company} (attempt {job.retry_count + 1})", "supervisor", job_id=job.id)
        return len(due)

    def _write_waiting_answers(self) -> None:
        """Paragraph questions already in Needs Attention that verified facts can answer (agents/writing/backlog)."""
        from .writing.backlog import sweep

        ra = getattr(self.application, "ra", None)
        if ra is None or not hasattr(ra, "write"):
            return
        try:
            sweep(self.db, ra)
        except Exception as e:  # noqa: BLE001 - writing must never stop the cycle
            self.db.log(f"Written-answer sweep error: {type(e).__name__}: {e}", "writing", "error")

    def _recheck_paused(self) -> None:
        """Applications paused on questions InternPilot now answers itself: filled again, never submitted."""
        from .recovery_review import recheck_paused

        try:
            recheck_paused(self.db, self.application)
        except Exception as e:  # noqa: BLE001 - tidying old pauses must never stop the cycle
            self.db.log(f"Re-check of paused applications failed: {type(e).__name__}: {e}", "recovery", "error")

    def _requeue_answered(self) -> None:
        """Jobs paused on questions go back in the queue once every question is answered."""
        for job in self.db.list_jobs(status=JobStatus.NEEDS_INPUT.value, limit=500):
            if self.db.open_question_count(job.id) == 0:
                self.application.pa.invalidate_kb()
                self.db.set_job_status(job.id, JobStatus.QUEUED_AUTO)
                self.db.log(f"Answers received; re-queued {job.company}", "supervisor", job_id=job.id)

    def run_forever(self) -> None:
        self.db.log("Autonomous mode started", "supervisor")
        self.db.set_state("agent_started_at", f"{time.time():.0f}")
        self.db.set_state("agent_pid", str(os.getpid()))
        self.db.set_state("human_session", "")  # no window survives a restart
        if stale := self.db.get_state("human_request"):
            # "Open browser" pressed while no agent was running: acting on it hours later would open a window
            # nobody is waiting at. The item stays in Needs Attention; press Open browser again.
            self.db.set_state("human_request", "")
            self.db.log("Dropped an Open browser request made while the agent was not running", "supervisor", "warn",
                        job_id=stale)
        self.heartbeat(force=True)
        beating = threading.Event()

        def beat() -> None:  # liveness for the dashboard, even during a long application pass
            while not beating.wait(10):
                try:
                    self.heartbeat(force=True)
                except Exception:  # noqa: BLE001
                    pass

        def watch_human() -> None:  # "Open browser" must not wait for a running batch to finish
            while not beating.wait(2):
                try:
                    self._handle_human_requests()
                except Exception:  # noqa: BLE001
                    pass

        threading.Thread(target=beat, name="heartbeat", daemon=True).start()
        threading.Thread(target=watch_human, name="human-requests", daemon=True).start()
        if self.mail is not None:
            threading.Thread(target=self.mail.run, args=(beating,), name="outlook", daemon=True).start()
        try:
            self._loop()
        finally:
            beating.set()

    def _loop(self) -> None:
        while True:
            if self.shutdown.is_set():
                return
            if self.s.stop_file.exists():  # `main.py --stop`: the process exits
                self.db.log("Emergency stop: exiting", "supervisor", "warn")
                return
            if self.mode == "running":
                try:
                    self.run_cycle()
                except Exception as e:  # noqa: BLE001 - supervisor must survive anything
                    self.db.log(f"Cycle error: {type(e).__name__}: {e}", "supervisor", "error")
                self._handle_human_requests()
                self._interruptible_sleep(self._cycle_seconds())
            else:
                # Paused or stopped from the dashboard: stay alive (the dashboard keeps working) and idle
                # until resumed. Checked every 2 s, so a dashboard in another process can resume it too.
                # Discover when asked, and on schedule while paused: pausing stops applying, not finding internships.
                asked = self._discover_requested()
                if asked or (self.mode == "paused" and self._discovery_due()):
                    try:
                        self.discover_and_score(full=asked)
                    except Exception as e:  # noqa: BLE001
                        self.db.log(f"Discovery error: {type(e).__name__}: {e}", "supervisor", "error")
                self._rescore_if_due()
                if self.db.get_state("score_now") == "1":  # a company you just added: score its postings now
                    self.db.set_state("score_now", "0")
                    try:
                        self.matching.score_pending()
                    except Exception as e:  # noqa: BLE001
                        self.db.log(f"Scoring error: {type(e).__name__}: {e}", "supervisor", "error")
                # A profile, resume facts or config edited while paused must reach Open browser, the extension
                # and Outreach now, not at the next cycle after Resume (a stat per file; reloads only on change).
                if self.reloader is not None:
                    try:
                        self.reloader()
                    except Exception as e:  # noqa: BLE001 - a bad edit is reported, and the agent stays up
                        self.db.log(f"Reload error: {type(e).__name__}: {e}", "supervisor", "error")
                self.heartbeat()
                self._wake.wait(timeout=2.0)
                self._wake.clear()

    def _rescore_if_due(self) -> None:
        """The profile changed and edits have gone quiet: re-score affected postings against the new profile."""
        from ..profile_changes import rescore, rescore_due

        if not rescore_due(self.db):
            return
        if self.reloader is not None:
            self.reloader()
        prev = self.db.get_state("activity")
        self.db.set_state("activity", "scoring")
        try:
            rescore(self.db, self.matching)
        except Exception as e:  # noqa: BLE001
            self.db.log(f"Re-scoring error: {type(e).__name__}: {e}", "supervisor", "error")
        finally:
            self.db.set_state("activity", prev or "idle")

    def _handle_human_requests(self) -> None:
        with self._human_lock:
            jid = self.db.get_state("human_request")
            if not jid or not self.human_runner:
                return
            # Publish the session before consuming the request so viewers never see a gap.
            self.db.set_state("human_session", jid)
            self.db.set_state("human_request", "")
            if jid in self._human_active:
                return  # that window is already open
            self._human_active.add(jid)

        def run() -> None:
            try:
                self.human_runner(jid)  # type: ignore[misc]
            finally:
                self._human_active.discard(jid)
                if self.db.get_state("human_session") == jid:
                    self.db.set_state("human_session", "")
                j = self.db.get_job(jid)
                if j is not None:  # the side panel says how it ended ("Submitted", "still needs you")
                    self.db.set_state("human_session_last", json.dumps(
                        {"job_id": jid, "company": j.company, "title": j.title, "status": j.status.value,
                         "at": time.time()}))

        threading.Thread(target=run, name=f"human-{jid[:8]}", daemon=True).start()

    def _interruptible_sleep(self, seconds: float) -> None:
        end = time.time() + seconds
        while time.time() < end and not self.shutdown.is_set():
            self.heartbeat()
            if self.mode != "running":
                return  # paused or stopped: the loop's idle branch handles Discover and Resume at once
            self._rescore_if_due()
            if self.mode == "running" and self.db.get_state("apply_now") == "1":
                # A person just unblocked a job (answered its questions, signed in, chose retry): resume that
                # work now instead of waiting for the next discovery cycle.
                self.db.set_state("apply_now", "0")
                try:
                    if self.reloader is not None:
                        self.reloader()
                    self.db.set_state("activity", "applying")
                    self.apply_queue()
                finally:
                    self.db.set_state("activity", "idle")
                continue
            if self.mode == "running" and self.db.get_state("run_now") == "1":
                self.db.set_state("run_now", "0")
                return
            if self.mode == "running" and self._discover_requested():
                return  # the loop's next cycle discovers, scores, and applies only to what you queued
            if self.mode == "stopped" or self.db.get_state("human_request"):
                if self.db.get_state("human_request"):
                    self._handle_human_requests()
                if self.mode == "stopped":
                    return
            self._wake.wait(timeout=min(2.0, max(0.0, end - time.time())))
            if self._wake.is_set():
                self._wake.clear()
                if self.mode == "running" and self.db.get_state("run_now") == "1":
                    self.db.set_state("run_now", "0")
                    return
