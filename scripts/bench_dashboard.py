"""Measure what the dashboard costs: CPU, memory, database queries and network, idle and under event load,
plus API latency on a seeded database. Synthetic data only.

    python scripts/bench_dashboard.py                       # SQLite
    python scripts/bench_dashboard.py --db postgresql+psycopg://user@host:port/dbname --label phase4-dashboard-pg

The dashboard runs in its own process (as `main.py --dashboard` would), so its CPU and memory are measured
without the load generator. Its database statements are counted with a SQLAlchemy event hook in that process.
Results go to docs/benchmarks/<label>.json. Every number in the docs comes from a run of this script.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import random
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from datetime import timedelta
from pathlib import Path

import httpx
import psutil

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def settings_for(data_dir: Path, db: str | None):
    import shutil

    from internpilot.config import Settings
    from internpilot.pdfutil import write_minimal_pdf

    data_dir.mkdir(parents=True, exist_ok=True)
    if not (data_dir / "profile.yaml").exists():
        shutil.copy(ROOT / "profiles" / "example_profile.yaml", data_dir / "profile.yaml")
        write_minimal_pdf(data_dir / "resume.pdf", "Synthetic resume")
    s = Settings(data_dir=str(data_dir), profile_path=str(data_dir / "profile.yaml"),
                 db_path=db or str(data_dir / "bench.db"))
    s.application.resume_path = str(data_dir / "resume.pdf")
    s.llm.provider = "none"
    s.matching.embedder = "hashing"
    s.discovery.directory = s.discovery.community = False  # synthetic data only, no real employers
    return s


# ------------------------------------------------------------------ the dashboard process

def serve(data_dir: str, db: str, port: int, counter: str) -> None:
    import uvicorn
    from sqlalchemy import event

    from internpilot.container import build
    from internpilot.dashboard.app import create_app
    from internpilot.llm import FakeLLM

    c = build(settings_for(Path(data_dir), db if db != "-" else None), llm=FakeLLM())
    n = {"q": 0}

    @event.listens_for(c.db.engine, "before_cursor_execute")
    def _count(*_a, **_k):  # noqa: ANN002, ANN003
        n["q"] += 1

    def dump() -> None:
        while True:
            Path(counter).write_text(str(n["q"]))
            time.sleep(0.25)

    threading.Thread(target=dump, daemon=True).start()
    uvicorn.run(create_app(c), host="127.0.0.1", port=port, log_level="warning")


# ------------------------------------------------------------------ load generation and measurement

def seed(s, n_jobs: int) -> dict:
    from internpilot.db import Database
    from internpilot.models import Application, AppStatus, Job, JobStatus, utcnow

    db = Database(s.db_path)
    rnd = random.Random(7)
    statuses = [JobStatus.QUEUED_REVIEW, JobStatus.REJECTED, JobStatus.SKIPPED, JobStatus.QUEUED_AUTO,
                JobStatus.DRY_RUN_OK, JobStatus.FAILED, JobStatus.NEEDS_INPUT]
    roles = ["Software Engineering Intern", "Firmware Intern", "ML Engineering Intern", "Data Intern", "SRE Intern"]
    t0 = time.perf_counter()
    for i in range(n_jobs):
        j = Job(source="bench", external_id=f"b{i}", company=f"Company {i % 700}", title=f"{rnd.choice(roles)} {i}",
                location=rnd.choice(["Atlanta, GA", "Remote", "New York, NY", "Seattle, WA"]),
                apply_url=f"https://example.invalid/{i}", ats=rnd.choice(["greenhouse", "lever", "ashby"]),
                posted_at=utcnow() - timedelta(days=rnd.randint(0, 40)), score=round(rnd.uniform(20, 98), 1),
                explanation="skills match: python, c++; not on resume: rust | closest experience: robotics")
        db.save_job(j)
        st = rnd.choice(statuses)
        db.set_job_status(j.id, st, actor="user", reason="seed")
        if st in (JobStatus.DRY_RUN_OK, JobStatus.FAILED, JobStatus.NEEDS_INPUT) and i % 2 == 0:
            app = Application(job_id=j.id, ats=j.ats, status={JobStatus.DRY_RUN_OK: AppStatus.DRY_RUN_OK,
                                                             JobStatus.FAILED: AppStatus.FAILED}.get(st, AppStatus.NEEDS_INPUT),
                              finished_at=utcnow(), answers={"First name": "Alex", "Why us": "..."})
            db.save_application(app)
    for i in range(2000):
        db.log(f"seed event {i}", "bench")
    return {"jobs": n_jobs, "seed_s": round(time.perf_counter() - t0, 1), "ids": [r.id for r in db.list_jobs(limit=400)]}


class Client(threading.Thread):
    """One browser tab's event stream: counts bytes and event latency (writer embeds its wall-clock time)."""

    def __init__(self, base: str, cookies):
        super().__init__(daemon=True)
        self.base, self.cookies = base, cookies
        self.bytes = 0
        self.events = 0
        self.latencies: list[float] = []
        self.seen: set[str] = set()
        self._stop = threading.Event()

    def run(self) -> None:
        with httpx.Client(base_url=self.base, cookies=self.cookies, timeout=httpx.Timeout(10, read=None)) as c:
            with c.stream("GET", "/api/stream") as r:
                for line in r.iter_lines():
                    self.bytes += len(line) + 1
                    if line.startswith("data:") and "bench-at:t" in line:
                        mark = line.split("bench-at:t", 1)[1].split('"', 1)[0].split()[0]
                        if mark not in self.seen:  # one status change may record several lifecycle edges
                            self.seen.add(mark)
                            self.latencies.append(time.time() - float(mark))
                    if line.startswith("event:"):
                        self.events += 1
                    if self._stop.is_set():
                        return

    def stop(self) -> None:
        self._stop.set()


def measure(proc: psutil.Process, counter: Path, seconds: float) -> dict:
    proc.cpu_percent(None)
    q0 = int(counter.read_text() or 0)
    rss = []
    end = time.time() + seconds
    while time.time() < end:
        rss.append(proc.memory_info().rss / 2**20)
        time.sleep(0.5)
    cpu = proc.cpu_percent(None)
    q1 = int(counter.read_text() or 0)
    return {"cpu_percent": round(cpu, 2), "rss_mb": round(statistics.mean(rss), 1),
            "db_queries_per_s": round((q1 - q0) / seconds, 2)}


def phase(name, proc, counter, base, cookies, clients: int, seconds: float, writer=None) -> dict:
    cs = [Client(base, cookies) for _ in range(clients)]
    for c in cs:
        c.start()
    time.sleep(2.5)  # connect, hello, first metrics frame
    b0 = [c.bytes for c in cs]
    if writer:
        writer.start()
    m = measure(proc, counter, seconds)
    b1 = [c.bytes for c in cs]
    if writer:
        writer.stop()
        time.sleep(2.5)  # let the last poll deliver what was written just before the writer stopped
    out = {"phase": name, "clients": clients, "seconds": seconds, **m}
    if cs:
        out["stream_bytes_per_s_per_client"] = round(statistics.mean(b - a for a, b in zip(b0, b1, strict=False)) / seconds, 1)
        if writer:
            out["delivered_min_per_client"] = min(len(c.latencies) for c in cs)
        lat = sorted(x for c in cs for x in c.latencies)
        if lat:
            out["event_latency_ms_p50"] = round(1000 * lat[len(lat) // 2], 1)
            out["event_latency_ms_p95"] = round(1000 * lat[int(len(lat) * 0.95)], 1)
            out["events_delivered"] = len(lat)
    if writer:
        out["events_written"] = writer.written
    for c in cs:
        c.stop()
    print(json.dumps(out))
    return out


class Writer(threading.Thread):
    """An agent's worth of activity: log events and job state transitions at a fixed rate."""

    def __init__(self, s, ids: list[str], per_s: int):
        super().__init__(daemon=True)
        from internpilot.db import Database

        self.db = Database(s.db_path)
        self.ids, self.per_s = ids, per_s
        self.written = 0
        self._stop = threading.Event()

    def run(self) -> None:
        from internpilot.models import JobStatus

        i = 0
        while not self._stop.is_set():
            t = time.time()
            if i % 5 == 4:
                jid = self.ids[i % len(self.ids)]
                cur = self.db.get_job(jid).status  # always a real change, so every write records a transition
                self.db.set_job_status(jid, JobStatus.QUEUED_REVIEW if cur == JobStatus.SKIPPED else JobStatus.SKIPPED,
                                       actor="user", reason=f"bench-at:t{t:.6f}")
            else:
                self.db.log(f"bench-at:t{t:.6f} event {i}", "bench")
            self.written += 1
            i += 1
            time.sleep(max(0.0, 1 / self.per_s - (time.time() - t)))

    def stop(self) -> None:
        self._stop.set()
        self.join(5)


def api_latency(base: str, cookies, reps: int) -> dict:
    paths = {
        "overview": "/api/overview",
        "explorer_first_page_100": "/api/explorer?limit=100",
        "explorer_search": "/api/explorer?q=firmware&limit=100",
        "explorer_sort_company_deep_page": "/api/explorer?sort=company&desc=false&offset=4000&limit=100",
        "explorer_filter_status_score": "/api/explorer?status=queued_review&min_score=60&limit=100",
        "pipeline": "/api/pipeline",
        "attention": "/api/attention",
        "applications_page": "/api/applications/page?limit=100",
        "monitor": "/api/monitor",
        "analytics_warm": "/api/analytics",
    }
    out = {}
    with httpx.Client(base_url=base, cookies=cookies, timeout=30) as c:
        t = time.perf_counter()
        c.get("/api/analytics").raise_for_status()
        out["analytics_cold_ms"] = round(1000 * (time.perf_counter() - t), 1)
        for name, p in paths.items():
            ts = []
            size = 0
            for _ in range(reps):
                t = time.perf_counter()
                r = c.get(p)
                r.raise_for_status()
                ts.append(1000 * (time.perf_counter() - t))
                size = len(r.content)
            ts.sort()
            out[name] = {"p50_ms": round(ts[len(ts) // 2], 1), "p95_ms": round(ts[int(len(ts) * 0.95)], 1),
                         "bytes": size}
    print(json.dumps(out))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", help="SQLAlchemy URL (default: a fresh SQLite file)")
    ap.add_argument("--label", default="phase4-dashboard-sqlite")
    ap.add_argument("--jobs", type=int, default=5000)
    ap.add_argument("--seconds", type=float, default=20)
    ap.add_argument("--rate", type=int, default=25, help="events per second in the load phase")
    ap.add_argument("--serve", nargs=4, help=argparse.SUPPRESS)
    a = ap.parse_args()
    if a.serve:
        serve(*a.serve)
        return 0

    tmp = Path(tempfile.mkdtemp(prefix="ip-bench-dash-"))
    s = settings_for(tmp, a.db)
    print(f"seeding {a.jobs} jobs into {'PostgreSQL' if a.db else 'SQLite'}…")
    seeded = seed(s, a.jobs)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    counter = tmp / "queries"
    counter.write_text("0")
    p = subprocess.Popen([sys.executable, __file__, "--serve", str(tmp), a.db or "-", str(port), str(counter)],
                         env={**os.environ, "PYTHONUNBUFFERED": "1"})
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(200):
            try:
                if httpx.get(base + "/api/health").status_code == 200:
                    break
            except httpx.TransportError:
                time.sleep(0.1)
        page = httpx.get(base + "/")
        cookies = page.cookies
        proc = psutil.Process(p.pid)
        time.sleep(2)
        results = [
            phase("idle, no dashboard tab open", proc, counter, base, cookies, 0, a.seconds),
            phase("idle, 1 tab", proc, counter, base, cookies, 1, a.seconds),
            phase("idle, 5 tabs", proc, counter, base, cookies, 5, a.seconds),
            phase(f"agent activity {a.rate} events/s, 1 tab", proc, counter, base, cookies, 1, a.seconds,
                  Writer(s, seeded["ids"], a.rate)),
            phase(f"agent activity {a.rate} events/s, 5 tabs", proc, counter, base, cookies, 5, a.seconds,
                  Writer(s, seeded["ids"], a.rate)),
        ]
        api = api_latency(base, cookies, reps=30)
    finally:
        p.terminate()
        p.wait(10)
    out = {
        "label": a.label, "database": "postgresql" if a.db else "sqlite", "jobs": a.jobs, "seed": seeded["seed_s"],
        "phases": results, "api": api,
        "machine": {"platform": platform.platform(), "python": platform.python_version(), "cpus": os.cpu_count()},
        "notes": "Dashboard in its own process; load generator and SSE clients in this process. CPU% is of one core.",
    }
    dst = ROOT / "docs" / "benchmarks" / f"{a.label}.json"
    dst.write_text(json.dumps(out, indent=2) + "\n")
    print(f"wrote {dst.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
