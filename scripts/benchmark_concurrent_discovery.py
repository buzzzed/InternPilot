"""One supervisor cycle with a slow discovery read and jobs already queued (decision 089). Synthetic: the real
supervisor, discovery ingest, worker pool and SQLite, with a stub source, scorer and application (no browser, no
network, no model, nothing submitted). Compare two versions by pointing PYTHONPATH at each checkout:

    PYTHONPATH=<checkout> .venv/bin/python scripts/benchmark_concurrent_discovery.py
"""
from __future__ import annotations

import asyncio
import json
import statistics
import tempfile
import time
from collections import Counter
from pathlib import Path

from internpilot.agents.matching import MATCH_VERSION
from internpilot.config import Settings
from internpilot.container import build
from internpilot.core import worker_pool
from internpilot.models import Application, AppStatus, Job, JobStatus

ROOT = Path(__file__).resolve().parents[1]
QUEUED, NEW, WORKERS, DISCOVERY_S, APPLY_S, RUNS = 6, 4, 2, 3.0, 0.5, 5


def job(i: int, status: JobStatus) -> Job:
    return Job(source="bench", external_id=str(i), company=f"Company {i}", title=f"Role {i} Intern", description="x",
               url=f"https://h{i}.test/1", apply_url=f"https://h{i}.test/1", status=status)


class SlowSource:
    def scope(self) -> str:
        return "bench"

    def fetch(self) -> list[Job]:
        time.sleep(DISCOVERY_S)
        return [job(i, JobStatus.NEW) for i in range(QUEUED + NEW)]  # the queued ones are listed again


def cycle() -> dict[str, float]:
    with tempfile.TemporaryDirectory() as tmp:
        s = Settings(data_dir=tmp, profile_path=str(ROOT / "profiles/example_profile.yaml"), db_path=f"{tmp}/b.db")
        s.llm.provider, s.matching.embedder = "none", "hashing"
        s.discovery.directory = s.discovery.community = False
        s.application.workers, s.application.per_host_start_seconds = WORKERS, 0
        c = build(s, sources=[SlowSource()])
        c.db.set_state("match_version", MATCH_VERSION)
        for i in range(QUEUED):
            c.db.save_job(job(i, JobStatus.QUEUED_AUTO))
        old = {f"Company {i}" for i in range(QUEUED)}
        starts: list[str] = []
        ends: dict[str, float] = {}
        first: list[float] = []

        async def apply_async(j, browser, gate=None, **kw):
            first.append(time.monotonic())
            starts.append(j.company)
            await asyncio.sleep(APPLY_S)
            c.db.set_job_status(j.id, JobStatus.DRY_RUN_OK)
            ends[j.company] = time.monotonic()
            return Application(job_id=j.id, status=AppStatus.DRY_RUN_OK)

        def score_pending(**kw):
            for j in c.db.list_jobs(status=JobStatus.NEW.value):
                c.db.set_job_status(j.id, JobStatus.QUEUED_AUTO)
            return {}

        c.application.apply_async = apply_async
        c.matching.score_pending = score_pending
        t0 = time.monotonic()
        c.supervisor.run_cycle()
        total = time.monotonic() - t0
        c.db.close()
        assert len(starts) == QUEUED + NEW and max(Counter(starts).values()) == 1, starts  # all, each exactly once
        return {"first_application_s": first[0] - t0, "queued_done_s": max(ends[k] for k in old) - t0, "cycle_s": total}


if __name__ == "__main__":
    worker_pool.effective_workers = lambda n, *a: n  # the same worker count whatever memory is free
    rows = [cycle() for _ in range(RUNS)]
    print(json.dumps({"runs": RUNS, "queued": QUEUED, "new": NEW, "workers": WORKERS, "discovery_s": DISCOVERY_S,
                      "apply_s": APPLY_S,
                      "median": {k: round(statistics.median(r[k] for r in rows), 2) for k in rows[0]}}))
