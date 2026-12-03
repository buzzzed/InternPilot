"""Supervisor Agent: orchestrates discover -> score -> apply, enforces policy.

Policy enforced here (not by any LLM):
  * daily application cap and minimum spacing between submissions
  * auto-submit / dry-run switches
  * pause / resume / stop from the dashboard, plus an emergency-stop file
  * jobs blocked on a question resume automatically once you answer it
"""
from __future__ import annotations

import threading
import time
from collections.abc import Callable

from ..config import Settings
from ..db import Database
from ..models import JobStatus
from ..notify import notify
from .application import ApplicationAgent
from .discovery import DiscoveryAgent
from .matching import MatchingAgent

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
        self.sleep = sleep
        self._wake = threading.Event()
        if self.db.get_state("mode") is None:
            self.db.set_state("mode", "running")

    # ------------------------------------------------------------ controls
    @property
    def mode(self) -> str:
        if self.s.stop_file.exists():
            return "stopped"
        return self.db.get_state("mode", "running") or "running"

    def set_mode(self, mode: str) -> None:
        assert mode in {"running", "paused", "stopped"}
        if mode == "running" and self.s.stop_file.exists():
            self.s.stop_file.unlink()
        self.db.set_state("mode", mode)
        self.db.log(f"Agent {mode}", "supervisor")
        self._wake.set()

    def _halted(self) -> bool:
        return self.mode in {"paused", "stopped"}

    # ------------------------------------------------------------ cycle
    def run_cycle(self, discover: bool = True, apply: bool = True) -> dict:
        out: dict = {}
        if self._halted():
            return {"mode": self.mode}
        self.db.set_state("activity", "discovering")
        if discover:
            out["discovery"] = self.discovery.run()
        if self._halted():
            return out
        self.db.set_state("activity", "scoring")
        out["scoring"] = self.matching.score_pending()
        self._requeue_answered()
        if apply:
            self.db.set_state("activity", "applying")
            out["applied"] = self.apply_queue()
        self.db.set_state("activity", "idle")
        self.db.set_state("last_cycle", str(time.time()))
        return out

    def apply_queue(self) -> dict:
        cfg = self.s.application
        live = cfg.auto_submit and not cfg.dry_run
        counts: dict[str, int] = {}
        queue = self.db.list_jobs(status=APPLY_READY, order="score DESC", limit=500)
        for job in queue:
            if self._halted():
                break
            if live and self.db.submitted_today() >= cfg.max_per_day:
                self.db.log(f"Daily cap of {cfg.max_per_day} applications reached", "supervisor", "warn")
                break
            if self.db.already_submitted(job):
                self.db.set_job_status(job.id, JobStatus.DUPLICATE)
                continue
            app = self.application.apply(job)
            counts[app.status.value] = counts.get(app.status.value, 0) + 1
            if app.status.value in {"needs_human", "needs_login", "needs_input"}:
                notify("InternPilot needs you", f"{job.company}: {app.error or app.status.value}"[:180])
            if app.status.value == "submitted":
                self._interruptible_sleep(cfg.min_seconds_between)
        return counts

    def _requeue_answered(self) -> None:
        """Jobs paused on questions go back in the queue once every question is answered."""
        for job in self.db.list_jobs(status=JobStatus.NEEDS_INPUT.value, limit=500):
            if self.db.open_question_count(job.id) == 0:
                self.application.pa.invalidate_kb()
                self.db.set_job_status(job.id, JobStatus.QUEUED_AUTO)
                self.db.log(f"Answers received; re-queued {job.company}", "supervisor", job_id=job.id)

    def run_forever(self) -> None:
        self.db.log("Autonomous mode started", "supervisor")
        while True:
            if self.mode == "stopped":
                self.db.log("Emergency stop: exiting", "supervisor", "warn")
                return
            if self.mode == "running":
                try:
                    self.run_cycle()
                except Exception as e:  # noqa: BLE001 - supervisor must survive anything
                    self.db.log(f"Cycle error: {type(e).__name__}: {e}", "supervisor", "error")
            self._handle_human_requests()
            self._interruptible_sleep(self.s.discovery.interval_minutes * 60)

    def _handle_human_requests(self) -> None:
        jid = self.db.get_state("human_request")
        if jid and self.human_runner:
            self.db.set_state("human_request", "")
            threading.Thread(target=self.human_runner, args=(jid,), daemon=True).start()

    def _interruptible_sleep(self, seconds: float) -> None:
        end = time.time() + seconds
        while time.time() < end:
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
