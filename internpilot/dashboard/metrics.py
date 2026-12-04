"""Live metrics for the monitoring page: agent liveness, worker slots, queue depth, CPU and memory.

Sampled only while a dashboard client is connected (the event dispatcher calls `snapshot` every 2 s).
"""
from __future__ import annotations

import json
import os
import time
from typing import Any

import psutil
from sqlalchemy import func, select

from ..events import MetricsEvent, Resources, WorkersSnapshot
from ..models import JobStatus
from ..schema import jobs

BROWSER_NAMES = ("chrome", "chromium", "headless_shell")


class MetricsSampler:
    def __init__(self, container: Any) -> None:
        self.c = container
        self._procs: dict[int, psutil.Process] = {}
        self._self = psutil.Process(os.getpid())
        self._self.cpu_percent(None)

    def _proc(self, pid: int) -> psutil.Process | None:
        p = self._procs.get(pid)
        if p is None:
            try:
                p = psutil.Process(pid)
                p.cpu_percent(None)  # first call primes the counter
            except psutil.Error:
                return None
            self._procs[pid] = p
        return p

    def agent_pid(self, workers: WorkersSnapshot | None) -> int | None:
        if workers and workers.running and workers.pid:
            return workers.pid
        pid = self.c.db.get_state("agent_pid")
        return int(pid) if pid and pid.isdigit() else (workers.pid if workers else None)

    def resources(self, pid: int | None) -> Resources:
        r = Resources(pid=pid, same_process=pid == os.getpid())
        me = self._self
        try:
            r.dashboard_rss_mb = round(me.memory_info().rss / 2**20, 1)
            r.dashboard_cpu_percent = round(me.cpu_percent(None), 1)
        except psutil.Error:
            pass
        p = self._proc(pid) if pid else None
        if p is None:
            return r
        try:
            r.cpu_percent = round(p.cpu_percent(None), 1)
            r.rss_mb = round(p.memory_info().rss / 2**20, 1)
            seen = set()
            for ch in p.children(recursive=True):
                seen.add(ch.pid)
                cp = self._proc(ch.pid)
                if cp is None:
                    continue
                name = (cp.name() or "").lower()
                if any(b in name for b in BROWSER_NAMES):
                    r.browser_processes += 1
                    r.browser_rss_mb += cp.memory_info().rss / 2**20
                    r.browser_cpu_percent += cp.cpu_percent(None)
            for gone in [k for k in self._procs if k not in seen and k != pid]:
                self._procs.pop(gone, None)
            r.browser_rss_mb = round(r.browser_rss_mb, 1)
            r.browser_cpu_percent = round(r.browser_cpu_percent, 1)
        except psutil.Error:
            if pid is not None:
                self._procs.pop(pid, None)
        return r

    def workers(self) -> WorkersSnapshot | None:
        raw = self.c.db.get_state("workers_live")
        if not raw:
            return None
        try:
            return WorkersSnapshot.model_validate(json.loads(raw))
        except ValueError:
            return None

    def snapshot(self, subscribers: int = 0) -> MetricsEvent:
        db = self.c.db
        w = self.workers()
        hb = db.get_state("agent_heartbeat")
        age = time.time() - float(hb) if hb else None
        depth = db._one(select(func.count().label("n")).select_from(jobs)
                        .where(jobs.c.status == JobStatus.QUEUED_AUTO.value))["n"]
        return MetricsEvent(ts=time.time(), mode=self.c.supervisor.mode, activity=db.get_state("activity", "idle") or "idle",
                            agent_alive=age is not None and age < 45, heartbeat_age_s=round(age, 1) if age else None,
                            queue_depth=depth, workers=w, resources=self.resources(self.agent_pid(w)),
                            subscribers=subscribers)
