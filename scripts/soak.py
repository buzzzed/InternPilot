"""Soak test: the whole system (`python -m internpilot start`: agent + dashboard) for an extended run.

A simulated portal feed produces fresh postings every cycle, so the agent keeps discovering, scoring and applying.
Meanwhile this script behaves like open dashboard tabs: three live event streams that reconnect every few
minutes, and the pages' polling. Every 10 s it samples the agent's process tree (RSS, CPU, open files, threads,
browser processes). At the end it stops the agent with SIGTERM and reports growth, errors and latencies.

    python scripts/soak.py --minutes 30 [--workers 3] [--db URL]

Nothing personal is used: a synthetic profile, a throwaway data directory, local simulated portals only.
Writes docs/benchmarks/<label>.json.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import signal
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import httpx
import psutil
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from internpilot.db import Database  # noqa: E402
from internpilot.pdfutil import write_minimal_pdf  # noqa: E402

BROWSERS = ("chrome", "chromium", "headless_shell")


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return int(p)


def wait_http(url: str, timeout: float = 60) -> None:
    end = time.time() + timeout
    while time.time() < end:
        try:
            if httpx.get(url, timeout=2).status_code < 500:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.3)
    raise RuntimeError(f"{url} did not come up")


def tree(pid: int) -> dict:
    try:
        me = psutil.Process(pid)
        procs = [me, *me.children(recursive=True)]
    except psutil.Error:
        return {}
    out = {"rss_mb": 0.0, "agent_rss_mb": 0.0, "browser_rss_mb": 0.0, "browsers": 0, "fds": 0, "threads": 0}
    for p in procs:
        try:
            with p.oneshot():
                rss = p.memory_info().rss / 2**20
                out["rss_mb"] += rss
                name = (p.name() or "").lower()
                if p.pid == pid:
                    out["agent_rss_mb"] = rss
                    out["fds"] = p.num_fds()
                    out["threads"] = p.num_threads()
                    t = p.cpu_times()
                    out["agent_cpu_s"] = t.user + t.system
                elif any(b in name for b in BROWSERS):
                    out["browsers"] += 1
                    out["browser_rss_mb"] += rss
        except psutil.Error:
            pass
    return {k: round(v, 1) if isinstance(v, float) else v for k, v in out.items()}


class Tabs(threading.Thread):
    """What open dashboard tabs do: SSE streams (reconnecting with Last-Event-ID) plus polling."""

    def __init__(self, base: str, stop: threading.Event, streams: int = 3):
        super().__init__(daemon=True)
        self.base, self.stop_ev, self.streams = base, stop, streams
        self.events = 0
        self.reconnects = 0
        self.gaps = 0
        self.lat: list[float] = []
        self.errors: list[str] = []
        self.lock = threading.Lock()

    def stream(self, i: int) -> None:
        last = None
        while not self.stop_ev.is_set():
            try:
                with httpx.Client(base_url=self.base, headers={"X-InternPilot": "1"},
                                  timeout=httpx.Timeout(10, read=15)) as c:
                    c.get("/")
                    h = {"Last-Event-ID": last} if last else {}
                    with c.stream("GET", "/api/stream", headers=h) as r:
                        r.raise_for_status()
                        until = time.time() + 120 + 30 * i  # tabs refresh at different times
                        for line in r.iter_lines():
                            if line.startswith("id:"):
                                last = line[3:].strip()
                                with self.lock:
                                    self.events += 1
                            elif line.startswith("data:") and '"gap": true' in line:
                                self.gaps += 1
                            if self.stop_ev.is_set() or time.time() > until:
                                break
                with self.lock:
                    self.reconnects += 1
            except Exception as e:  # noqa: BLE001
                if not self.stop_ev.is_set():
                    self.errors.append(f"stream: {type(e).__name__}: {e}"[:200])
                    time.sleep(2)

    def poll(self) -> None:
        with httpx.Client(base_url=self.base, headers={"X-InternPilot": "1"}, timeout=10) as c:
            c.get("/")
            paths = ["/api/overview", "/api/monitor", "/api/jobs?limit=50", "/api/attention", "/api/pipeline",
                     "/api/analytics"]
            i = 0
            while not self.stop_ev.is_set():
                p = paths[i % len(paths)]
                i += 1
                t = time.perf_counter()
                try:
                    r = c.get(p)
                    if r.status_code >= 400:
                        self.errors.append(f"{p}: HTTP {r.status_code}")
                    self.lat.append((time.perf_counter() - t) * 1000)
                except Exception as e:  # noqa: BLE001
                    self.errors.append(f"{p}: {type(e).__name__}: {e}"[:200])
                self.stop_ev.wait(1.0)

    def run(self) -> None:
        ts = [threading.Thread(target=self.stream, args=(i,), daemon=True) for i in range(self.streams)]
        ts.append(threading.Thread(target=self.poll, daemon=True))
        for t in ts:
            t.start()
        for t in ts:
            t.join()


def slope_mb_per_hour(xs: list[float], ys: list[float]) -> float:
    if len(xs) < 3:
        return 0.0
    mx, my = statistics.mean(xs), statistics.mean(ys)
    den = sum((x - mx) ** 2 for x in xs)
    return round(sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True)) / den * 3600, 1) if den else 0.0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=float, default=30)
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--per-cycle", type=int, default=12, help="fresh postings per discovery cycle")
    ap.add_argument("--latency-ms", type=int, default=300)
    ap.add_argument("--db", default=None, help="SQLAlchemy URL (default: SQLite in the temp dir)")
    ap.add_argument("--label", default="phase6-soak")
    a = ap.parse_args()

    tmp = Path(tempfile.mkdtemp(prefix="ip-soak-"))
    portal_port, dash_port = free_port(), free_port()
    portal = subprocess.Popen([sys.executable, "-c", "import uvicorn; from sim_portal.app import app; "
                               f"uvicorn.run(app, host='127.0.0.1', port={portal_port}, log_level='warning')"],
                              cwd=ROOT)
    base = f"http://127.0.0.1:{portal_port}"
    wait_http(f"{base}/api/submissions")
    httpx.post(f"{base}/api/latency", params={"ms": a.latency_ms})

    shutil.copy(ROOT / "profiles" / "example_profile.yaml", tmp / "profile.yaml")
    write_minimal_pdf(tmp / "resume.pdf", "Synthetic resume")
    db_url = a.db or str(tmp / "soak.db")
    cfg = {"data_dir": str(tmp), "profile_path": str(tmp / "profile.yaml"), "db_path": db_url,
           "dashboard_port": dash_port, "llm": {"provider": "none"},
           "matching": {"embedder": "hashing", "auto_apply_threshold": 60},
           "discovery": {"fixture_url": f"{base}/api/jobs?bench={a.per_cycle}&fresh=1", "interval_minutes": 1,
                         "directory": False, "community": False},
           "application": {"resume_path": str(tmp / "resume.pdf"), "dry_run": False, "auto_submit": True,
                           "min_seconds_between": 0, "per_host_start_seconds": 0, "workers": a.workers, "per_domain_concurrency": a.workers,
                           "max_per_day": 100_000}}
    (tmp / "config.yaml").write_text(yaml.safe_dump(cfg))
    log = open(tmp / "agent.out", "wb")  # noqa: SIM115
    agent = subprocess.Popen([sys.executable, "-m", "internpilot", "start", "--skip-build", "--config",
                              str(tmp / "config.yaml")], cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
                             env={**os.environ, "INTERNPILOT_LLM": "none"})
    dash = f"http://127.0.0.1:{dash_port}"
    stop = threading.Event()
    samples: list[dict] = []
    try:
        wait_http(f"{dash}/api/health", 120)
        tabs = Tabs(dash, stop)
        tabs.start()
        t0 = time.time()
        end = t0 + a.minutes * 60
        while time.time() < end:
            if agent.poll() is not None:
                raise RuntimeError(f"agent exited early with {agent.returncode}")
            s = tree(agent.pid)
            s["t"] = round(time.time() - t0, 1)
            samples.append(s)
            print(json.dumps(s), flush=True)
            time.sleep(10)
        stop.set()
        tabs.join(30)
        t_stop = time.time()
        agent.send_signal(signal.SIGTERM)
        rc = agent.wait(120)
        stop_s = round(time.time() - t_stop, 1)
    finally:
        stop.set()
        if agent.poll() is None:
            agent.kill()
        portal.kill()
        log.close()

    db = Database(db_url)
    counts = db.job_counts()
    evs = db.events(limit=100_000)
    errors = [e["message"] for e in evs if e["level"] == "error"]
    warm = [s for s in samples if s["t"] >= 120] or samples  # ignore start-up (imports, first browser launch)
    xs = [s["t"] for s in warm]
    first, last = warm[: max(1, len(warm) // 4)], warm[-max(1, len(warm) // 4):]
    res = {
        "label": a.label, "minutes": a.minutes, "workers": a.workers, "latency_ms": a.latency_ms,
        "db": "postgresql" if "://" in db_url else "sqlite", "machine": f"{platform.system()} {platform.machine()}",
        "exit_code_after_sigterm": rc, "sigterm_to_exit_s": stop_s,
        "jobs": counts, "applications_finished": sum(v for k, v in counts.items()
                                                     if k in {"submitted", "needs_input", "needs_human", "failed"}),
        "agent_error_events": len(errors), "agent_error_samples": errors[:5],
        "rss_mb": {"agent_first_quarter": round(statistics.mean(s["agent_rss_mb"] for s in first), 1),
                   "agent_last_quarter": round(statistics.mean(s["agent_rss_mb"] for s in last), 1),
                   "agent_slope_mb_per_h": slope_mb_per_hour(xs, [s["agent_rss_mb"] for s in warm]),
                   "tree_peak": max(s["rss_mb"] for s in samples),
                   "tree_mean": round(statistics.mean(s["rss_mb"] for s in warm), 1)},
        "fds": {"first": warm[0]["fds"], "last": warm[-1]["fds"], "max": max(s["fds"] for s in warm)},
        "threads": {"first": warm[0]["threads"], "last": warm[-1]["threads"], "max": max(s["threads"] for s in warm)},
        "browsers_max": max(s["browsers"] for s in samples),
        "agent_cpu_util_pct_of_one_core": round(100 * (samples[-1]["agent_cpu_s"] - samples[0]["agent_cpu_s"])
                                                / max(1, samples[-1]["t"] - samples[0]["t"]), 1),
        "dashboard": {"sse_events": tabs.events, "stream_reconnects": tabs.reconnects, "gaps": tabs.gaps,
                      "api_requests": len(tabs.lat),
                      "api_p50_ms": round(statistics.median(tabs.lat), 1) if tabs.lat else None,
                      "api_p95_ms": round(statistics.quantiles(tabs.lat, n=20)[18], 1) if len(tabs.lat) > 20 else None,
                      "client_errors": len(tabs.errors), "client_error_samples": tabs.errors[:5]},
        "samples": samples,
    }
    out = ROOT / "docs" / "benchmarks" / f"{a.label}.json"
    out.write_text(json.dumps(res, indent=1) + "\n")
    print(json.dumps({k: v for k, v in res.items() if k != "samples"}, indent=2))
    shutil.rmtree(tmp, ignore_errors=True)
    return 0 if rc == 0 and not tabs.errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
