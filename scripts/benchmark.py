"""Repeatable performance benchmark against the simulated portals (synthetic data only).

    python scripts/benchmark.py --label baseline --jobs 24 --latency-ms 300

Measures discovery, matching and application throughput, per-application latency, peak memory of the
whole process tree (Python + Chromium) and CPU time. Results go to docs/benchmarks/<label>.json.
Every number in the docs comes from a run of this script; none are estimated.
"""
from __future__ import annotations

import argparse
import json
import platform
import statistics
import sys
import tempfile
import threading
import time
from pathlib import Path

import httpx
import psutil

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from internpilot.container import build  # noqa: E402
from internpilot.llm import FakeLLM  # noqa: E402
from main import demo_settings, start_sim_portal  # noqa: E402


class TreeSampler(threading.Thread):
    """Samples RSS and CPU time of this process and all children (Chromium) every 500 ms (psutil walks the whole process table, so faster sampling costs the agent CPU).

    CPU: the last cumulative CPU time seen for every process, including ones that have since exited
    (renderers come and go per application). Summing live processes only, as Phase 0-1 did, undercounts."""

    def __init__(self, interval: float = 0.5):
        super().__init__(daemon=True)
        self.interval = interval
        self.peak = 0
        self.samples: list[int] = []
        self.cpu: dict[tuple[int, float], float] = {}  # (pid, create_time) -> last cumulative CPU seconds
        self.procs_peak = 0
        self._stop = threading.Event()
        self._lock = threading.Lock()

    def sample(self) -> None:
        me = psutil.Process()
        rss, n = 0, 0
        for p in [me, *me.children(recursive=True)]:
            try:
                with p.oneshot():
                    rss += p.memory_info().rss
                    t = p.cpu_times()
                    key = (p.pid, p.create_time())
                n += 1
                with self._lock:
                    self.cpu[key] = t.user + t.system
            except psutil.Error:
                pass
        self.samples.append(rss)
        self.peak = max(self.peak, rss)
        self.procs_peak = max(self.procs_peak, n)

    def cpu_total(self) -> float:
        self.sample()
        with self._lock:
            return sum(self.cpu.values())

    def run(self):
        while not self._stop.is_set():
            self.sample()
            self._stop.wait(self.interval)

    def stop(self):
        self._stop.set()
        self.join()


def cpu_seconds() -> float:
    me = psutil.Process()
    total = 0.0
    for p in [me, *me.children(recursive=True)]:
        try:
            t = p.cpu_times()
            total += t.user + t.system
        except psutil.Error:
            pass
    return total


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", default="run")
    ap.add_argument("--jobs", type=int, default=24)
    ap.add_argument("--latency-ms", type=int, default=300, help="artificial portal latency per request")
    ap.add_argument("--workers", type=int, default=None, help="browser workers (if supported)")
    ap.add_argument("--score-n", type=int, default=2000, help="postings to score for matching throughput")
    ap.add_argument("--embedder", default="hashing", choices=["hashing", "semantic"])
    ap.add_argument("--skip-apply", action="store_true")
    ap.add_argument("--profile", action="store_true", help="cProfile the apply stage (top functions to stdout)")
    a = ap.parse_args()

    base = start_sim_portal()
    httpx.post(f"{base}/api/reset")
    httpx.post(f"{base}/api/latency", params={"ms": a.latency_ms})
    tmp = Path(tempfile.mkdtemp(prefix="ip-bench-"))
    s = demo_settings(base, tmp)
    s.discovery.fixture_url = f"{base}/api/jobs?bench={a.jobs}"
    s.application.max_per_day = 10_000
    s.matching.auto_apply_threshold = 60
    # Guards below let this harness measure older tags too (e.g. phase0) with identical instrumentation.
    if hasattr(s.matching, "embedder"):
        s.matching.embedder = a.embedder
    if a.workers is not None and hasattr(s.application, "workers"):
        s.application.workers = a.workers
        s.application.per_domain_concurrency = a.workers  # simulated portals share one host
    c = build(s, llm=FakeLLM())

    res: dict = {"label": a.label, "jobs": a.jobs, "latency_ms": a.latency_ms, "python": platform.python_version(),
                 "machine": f"{platform.system()} {platform.machine()}", "cpus": psutil.cpu_count()}
    sampler = TreeSampler()
    sampler.start()

    t0 = time.perf_counter()
    d = c.discovery.run()
    res["discovery_s"] = round(time.perf_counter() - t0, 3)
    res["discovered"] = d["new"]

    t0 = time.perf_counter()
    scored = c.matching.score_pending()
    res["score_pending_s"] = round(time.perf_counter() - t0, 3)
    res["scored"] = scored

    # Matching throughput on a larger synthetic batch (no DB writes, no LLM).
    jobs = c.db.list_jobs(limit=a.jobs)
    batch = [jobs[i % len(jobs)].model_copy(update={"title": f"{jobs[i % len(jobs)].title} {i}"}) for i in range(a.score_n)]
    # Distinct descriptions so the semantic cache cannot short-circuit the cold pass.
    batch = [j.model_copy(update={"description": f"{j.description} Team {i}."}) for i, j in enumerate(batch)]
    res["embedder"] = a.embedder
    for label in ("cold", "warm"):
        if hasattr(c.matching, "_job_vecs"):
            c.matching._job_vecs.clear()
        t0 = time.perf_counter()
        if hasattr(c.matching, "prepare"):
            c.matching.prepare(batch)
        for j in batch:
            c.matching.score(j, use_llm=False)
        dt = time.perf_counter() - t0
        res[f"matching_jobs_per_s_{label}"] = round(a.score_n / dt, 1)
    res["matching_jobs_per_s"] = res["matching_jobs_per_s_warm"]
    if hasattr(c.matching, "release"):
        c.matching.release()
    if a.skip_apply:
        sampler.stop()
        res["peak_rss_mb"] = round(sampler.peak / 2**20, 1)
        out = ROOT / "docs" / "benchmarks" / f"{a.label}.json"
        out.write_text(json.dumps(res, indent=2) + "\n")
        print(json.dumps(res, indent=2))
        return 0

    cpu0 = sampler.cpu_total()
    py0 = time.process_time()
    prof = None
    if a.profile:
        import cProfile

        prof = cProfile.Profile()
        prof.enable()
    t0 = time.perf_counter()
    started_epoch = time.time()
    applied = c.supervisor.apply_queue()
    wall = time.perf_counter() - t0
    if prof is not None:
        import pstats

        prof.disable()
        pstats.Stats(prof).sort_stats("cumulative").print_stats(25)
    res["apply_wall_s"] = round(wall, 2)
    res["apply_cpu_s"] = round(sampler.cpu_total() - cpu0, 2)  # Python + driver + every Chromium process
    res["apply_cpu_python_s"] = round(time.process_time() - py0, 2)
    res["apply_cpu_util_pct_of_one_core"] = round(100 * res["apply_cpu_s"] / wall, 1) if wall else None
    res["peak_processes"] = sampler.procs_peak
    res["applied"] = applied
    apps = [x for x in c.db.list_applications() if x.finished_at and x.started_at]
    lat = [(x.finished_at - x.started_at).total_seconds() for x in apps]
    done = sum(applied.values())
    res["apps_per_hour"] = round(done / wall * 3600, 1) if wall else None
    if apps:
        last = max(x.finished_at.timestamp() for x in apps)
        res["apply_tail_s"] = round(started_epoch + wall - last, 2)  # after the last application: browser teardown
    res["app_latency_s"] = {"mean": round(statistics.mean(lat), 2), "p50": round(statistics.median(lat), 2),
                            "max": round(max(lat), 2)} if lat else {}
    res["portal_submissions"] = len(httpx.get(f"{base}/api/submissions").json())
    sampler.stop()
    res["peak_rss_mb"] = round(sampler.peak / 2**20, 1)
    res["mean_rss_mb"] = round(statistics.mean(sampler.samples) / 2**20, 1)
    c.browser.stop()

    out = ROOT / "docs" / "benchmarks" / f"{a.label}.json"
    out.write_text(json.dumps(res, indent=2) + "\n")
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
