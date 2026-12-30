"""Async producer/consumer pool of browser workers.

* One Chromium process for the whole batch; each application gets an isolated context.
* A bounded queue gives backpressure: the producer never materializes more than `2 x workers` jobs.
* Each job is claimed atomically in the database (`queued_auto -> applying`), so concurrent workers, or a
  restarted process, can never pick the same job twice.
* Per-domain semaphores bound how many tabs hit one portal host at once.
* Live submissions reserve a daily-cap slot before they start, and pass through one global gate that
  spaces Submit clicks by `min_seconds_between`.
* A failure in one application never affects the others; the pool reports per-worker health.
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from urllib.parse import urlparse

from ..agents.application import ApplicationAgent, application_url
from ..browser import AsyncBrowserManager
from ..config import Settings
from ..core.lifecycle import PROTECTED
from ..db import Database
from ..models import Job, JobStatus

# Measured on an M4 MacBook Air (Phase 6): each worker adds ~120 MB (one renderer per context); the shared
# Chromium plus the agent start at ~600 MB. The cap leaves the rest of the machine room to breathe.
WORKER_MB = 150
BASE_MB = 600
RESERVE_MB = 1536


def effective_workers(requested: int, available_mb: float | None = None) -> int:
    """Requested workers, capped so the browsers fit in memory that is actually free right now."""
    requested = max(1, requested)
    if available_mb is None:
        try:
            import psutil

            available_mb = psutil.virtual_memory().available / 2**20
        except Exception:  # noqa: BLE001
            return requested
    fit = int((available_mb - RESERVE_MB - BASE_MB) // WORKER_MB)
    return max(1, min(requested, fit))

_DONE = object()


@dataclass
class PoolStats:
    workers: int = 0
    busy: int = 0
    completed: int = 0
    crashed: int = 0
    started_at: float = field(default_factory=time.time)
    busy_seconds: float = 0.0
    outcomes: dict[str, int] = field(default_factory=dict)

    def utilization(self) -> float:
        span = max(1e-6, (time.time() - self.started_at) * max(1, self.workers))
        return round(self.busy_seconds / span, 3)


class WorkerPool:
    def __init__(self, settings: Settings, db: Database, application: ApplicationAgent,
                 halted: Callable[[], bool] = lambda: False,
                 on_result: Callable[[Job, object], None] | None = None,
                 pacing: dict[str, dict[str, float]] | None = None):
        self.s = settings
        self.db = db
        self.app = application
        self.halted = halted
        self.on_result = on_result
        self.pacing = {} if pacing is None else pacing  # shared by consecutive pools, so spacing never restarts
        self.stats = PoolStats()
        self.slots: dict[int, dict] = {}
        self.domains_in_use: dict[str, int] = defaultdict(int)
        self.queue_depth = 0
        self.running = False

    def snapshot(self) -> dict:
        busy = sum(1 for v in self.slots.values() if v.get("job_id"))
        return {"pid": os.getpid(), "workers": self.stats.workers, "busy": busy, "queue_depth": self.queue_depth,
                "completed": self.stats.completed, "crashed": self.stats.crashed,
                "utilization": self.stats.utilization(), "running": self.running, "updated_at": time.time(),
                "domains": {k: v for k, v in self.domains_in_use.items() if v},
                "slots": [{"worker": i, **v} for i, v in sorted(self.slots.items())]}

    def _publish(self) -> None:
        """Persist the live picture so a dashboard in any process can show it (a few writes per minute)."""
        try:
            self.db.set_state("workers_live", json.dumps(self.snapshot()))
        except Exception:  # noqa: BLE001 - monitoring must never break the pool
            pass

    def run(self, jobs: list[Job]) -> dict[str, int]:
        return asyncio.run(self.run_async(jobs))

    async def run_async(self, jobs: list[Job]) -> dict[str, int]:
        cfg = self.s.application
        live = cfg.auto_submit and not cfg.dry_run
        n = effective_workers(cfg.workers)
        if n < cfg.workers:
            self.db.log(f"Running {n} of {cfg.workers} browser workers: not enough free memory for more",
                        "workers", "warn")
        self.stats = PoolStats(workers=n)
        browser = AsyncBrowserManager(self.s.storage_state_path, headless=cfg.headless, timeout_ms=cfg.page_timeout_ms)
        queue: asyncio.Queue = asyncio.Queue(maxsize=2 * n)
        domains: dict[str, asyncio.Semaphore] = defaultdict(lambda: asyncio.Semaphore(max(1, cfg.per_domain_concurrency)))
        reserved = {"live": 0, "month": 0}
        released = asyncio.Event()  # a worker gave back a reserved credit
        live_ids: set[str] = set()  # jobs holding a daily-cap slot: authorized for a live submit
        submit_lock = asyncio.Lock()
        host_locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        host_started = self.pacing.setdefault("host_started", {})
        last_submit = self.pacing.setdefault("last_submit", {"t": 0.0})

        async def gate() -> None:
            async with submit_lock:
                wait = last_submit["t"] + cfg.min_seconds_between - time.monotonic()
                if wait > 0 and last_submit["t"]:
                    await asyncio.sleep(wait)
                last_submit["t"] = time.monotonic()

        async def producer() -> None:
            try:
                for job in jobs:
                    if self.halted():
                        break
                    live_job = live and self.db.authorization(job.id) is not None  # only authorized jobs submit
                    # In-flight jobs hold a credit until they finish; a finished one is in the count instead, and a
                    # failed one gives its credit back (released in the worker's finally). At the limit with jobs
                    # still in flight, wait for them: a failure may free a credit.
                    while reserved["month"] > 0 and not self.halted() and (
                            self.db.completed_this_month() + reserved["month"] >= cfg.max_per_month
                            or self.db.completed_total() + reserved["month"] >= cfg.max_total):
                        released.clear()
                        await released.wait()
                    if self.db.completed_this_month() + reserved["month"] >= cfg.max_per_month:
                        self.db.log(f"This month's allowance of {cfg.max_per_month} applications is used up; the "
                                    "rest stay queued for next month", "supervisor", "warn")
                        break
                    if self.db.completed_total() + reserved["month"] >= cfg.max_total:
                        self.db.log(f"The free trial's {cfg.max_total} applications are used up; choose a plan to "
                                    "keep applying", "supervisor", "warn")
                        break
                    if live_job and self.db.submitted_today() + reserved["live"] >= cfg.max_per_day:
                        self.db.log(f"Daily cap of {cfg.max_per_day} applications reached", "supervisor", "warn")
                        break
                    if self.db.already_submitted(job):
                        cur = self.db.get_job(job.id)
                        if cur is not None and cur.status not in PROTECTED:  # never relabel a submitted job
                            self.db.set_job_status(job.id, JobStatus.DUPLICATE, reason="role already submitted")
                        continue
                    if not self.db.claim_job(job.id):
                        continue  # someone else took it, or its status changed since the queue was read
                    reserved["month"] += 1
                    if live_job:
                        reserved["live"] += 1
                        live_ids.add(job.id)
                    await queue.put(job)  # blocks when workers are saturated (backpressure)
                    self.queue_depth = queue.qsize()
            finally:
                for _ in range(n):
                    await queue.put(_DONE)

        async def worker(idx: int) -> None:
            self.slots[idx] = {}
            while True:
                job = await queue.get()
                self.queue_depth = queue.qsize()
                if job is _DONE:
                    self.slots[idx] = {}
                    return
                cancelled = self.db.settle_cancelled(job.id)  # the person changed their mind while it waited here
                if cancelled or self.halted():
                    # Paused / stopped while this job waited in the queue: hand it back untouched.
                    if not cancelled:
                        self.db.set_job_status(job.id, JobStatus.QUEUED_AUTO, reason="agent halted before start")
                    reserved["month"] -= 1
                    released.set()
                    if job.id in live_ids:
                        live_ids.discard(job.id)
                        reserved["live"] -= 1
                    continue
                host = urlparse(application_url(job)).hostname or "?"
                t0 = time.monotonic()
                self.stats.busy += 1
                self.slots[idx] = {"job_id": job.id, "company": job.company, "title": job.title, "host": host,
                                   "started_at": time.time(), "state": "waiting for domain slot"}
                self._publish()
                try:
                    async with domains[host]:
                        async with host_locks[host]:  # a burst of starts on one portal gets rate-limited
                            wait = host_started.get(host, -1e9) + cfg.per_host_start_seconds - time.monotonic()
                            if wait > 0:
                                self.slots[idx]["state"] = f"spacing out starts on {host}"
                                self._publish()
                                await asyncio.sleep(wait)
                            host_started[host] = time.monotonic()
                        self.domains_in_use[host] += 1
                        self.slots[idx]["state"] = "applying"
                        self._publish()
                        try:
                            res = await self.app.apply_async(job, browser, gate=gate)
                        finally:
                            self.domains_in_use[host] -= 1
                    key = res.status.value
                    self.stats.outcomes[key] = self.stats.outcomes.get(key, 0) + 1
                    self.stats.completed += 1
                    if self.on_result:
                        self.on_result(job, res)
                except Exception as e:  # noqa: BLE001 - a worker must survive any single job
                    self.stats.crashed += 1
                    self.db.log(f"worker {idx} crashed on {job.company}: {type(e).__name__}: {e}", "workers", "error",
                                job.id)
                    if not self.db.settle_cancelled(job.id) and (cur := self.db.get_job(job.id)) \
                            and cur.status == JobStatus.APPLYING:
                        self.db.set_job_status(job.id, JobStatus.FAILED)
                finally:
                    self.stats.busy -= 1
                    self.stats.busy_seconds += time.monotonic() - t0
                    self.slots[idx] = {}
                    self._publish()
                    reserved["month"] -= 1   # its outcome is in the database now (counted, or not if it failed)
                    released.set()
                    if job.id in live_ids:
                        live_ids.discard(job.id)
                        reserved["live"] -= 1

        self.running = True
        self._publish()
        try:
            async with asyncio.TaskGroup() as tg:
                tg.create_task(producer())
                for i in range(n):
                    tg.create_task(worker(i))
        finally:
            self.running = False
            self.slots = {}
            self.queue_depth = 0
            self._publish()
            await browser.stop()
            self.db.set_state("workers", f'{{"workers": {n}, "utilization": {self.stats.utilization()}, '
                                         f'"completed": {self.stats.completed}, "crashed": {self.stats.crashed}, '
                                         f'"contexts": {browser.contexts_opened}}}')
        return dict(self.stats.outcomes)
