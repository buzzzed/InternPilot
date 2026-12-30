"""Applying to already-queued jobs while discovery runs (decision 089). No browser, no network, no real application."""
import asyncio
import threading
import time

import pytest

from internpilot.agents.matching import MATCH_VERSION
from internpilot.models import Application, AppStatus, Job, JobStatus

pytestmark = pytest.mark.timeout(60)


def _job(name, status=JobStatus.NEW):
    return Job(source="slow", external_id=name, company=f"Co {name}", title=f"{name} Intern", description="Firmware",
               url=f"https://{name}.test/1", apply_url=f"https://{name}.test/1", status=status)


class Source:
    """A job source whose read lasts until `wait` returns."""

    def __init__(self, jobs, wait=lambda: None):
        self.jobs, self.wait = jobs, wait

    def scope(self):
        return "slow"

    def fetch(self):
        self.wait()
        return self.jobs


@pytest.fixture
def agent(container, monkeypatch):
    c = container
    c.settings.application.workers = 1
    c.db.set_state("match_version", MATCH_VERSION)
    c.ran = []            # (company, when) of every application started
    c.during = lambda job: None

    async def apply_async(job, browser, gate=None, **kw):
        c.ran.append((job.company, time.monotonic()))
        await asyncio.to_thread(c.during, job)
        app = c.db.save_application(Application(job_id=job.id, status=AppStatus.DRY_RUN_OK))
        app.finished_at = app.started_at
        c.db.save_application(app)
        c.db.set_job_status(job.id, JobStatus.DRY_RUN_OK)
        return app

    def score_pending(**kw):
        for j in c.db.list_jobs(status=JobStatus.NEW.value):
            c.db.set_job_status(j.id, JobStatus.QUEUED_AUTO)
        return {}

    monkeypatch.setattr(c.application, "apply_async", apply_async)
    monkeypatch.setattr(c.matching, "score_pending", score_pending)
    return c


def _companies(c):
    return [name for name, _ in c.ran]


def test_queued_job_is_applied_to_while_discovery_reads_and_new_jobs_follow(agent):
    c = agent
    c.db.save_job(_job("queued", JobStatus.QUEUED_AUTO))
    applied = threading.Event()
    c.during = lambda job: applied.set()
    seen = []
    c.discovery.sources = [Source([_job("found")], lambda: seen.append(applied.wait(5)))]
    out = c.supervisor.run_cycle()
    assert seen == [True]                                    # it started before discovery finished
    assert _companies(c) == ["Co queued", "Co found"]        # and the new posting was applied to in the same cycle
    assert out["applied"] == {"dry_run_ok": 2}


def test_discovery_cannot_put_a_claimed_job_back_in_the_queue(agent, monkeypatch):
    """Discovery saves whole rows. If a worker claims a job between discovery's read and its save, the save must not
    undo the claim: the job would be applied to twice."""
    c = agent
    queued = _job("queued", JobStatus.QUEUED_AUTO)
    c.db.save_job(queued)
    c.discovery.sources = [Source([_job("queued")])]
    main = threading.current_thread()
    read, claimed = threading.Event(), threading.Event()
    get_job, claim_job = c.db.get_job, c.db.claim_job

    def slow_get(job_id):
        row = get_job(job_id)
        if threading.current_thread() is main and not read.is_set():
            read.set()
            claimed.wait(1)      # give the worker every chance to claim it now
        return row

    def late_claim(job_id, *a):
        read.wait(5)
        ok = claim_job(job_id, *a)
        claimed.set()
        return ok

    monkeypatch.setattr(c.db, "get_job", slow_get)
    monkeypatch.setattr(c.db, "claim_job", late_claim)
    c.supervisor.run_cycle()
    moves = [(t["from_status"], t["to_status"]) for t in c.db.transitions(queued.id)]
    assert ("applying", "queued_auto") not in moves
    assert _companies(c) == ["Co queued"]
    assert c.db.get_job(queued.id).status == JobStatus.DRY_RUN_OK


def test_only_one_pool_runs_at_a_time(agent):
    c = agent
    c.db.save_job(_job("a", JobStatus.QUEUED_AUTO))
    started, finish = threading.Event(), threading.Event()
    c.during = lambda job: (started.set(), finish.wait(10))
    t = threading.Thread(target=c.supervisor.apply_queue)
    t.start()
    assert started.wait(5)
    c.db.save_job(_job("b", JobStatus.QUEUED_AUTO))
    assert c.supervisor.apply_queue() == {}                  # refused: the first pool is still active
    assert _companies(c) == ["Co a"]
    finish.set()
    t.join(10)
    assert c.supervisor.apply_queue() == {"dry_run_ok": 1}   # the lock is given back


def test_pause_during_discovery_stops_both(agent):
    c = agent
    for n in ("a", "b", "c"):
        c.db.save_job(_job(n, JobStatus.QUEUED_AUTO))
    paused = threading.Event()

    def pause(job):
        c.supervisor.set_mode("paused")
        paused.set()

    c.during = pause
    c.discovery.sources = [Source([_job("found")], lambda: paused.wait(5))]
    c.supervisor.run_cycle()
    assert len(c.ran) == 1
    counts = c.db.job_counts()
    assert counts.get("queued_auto") == 2 and "applying" not in counts and counts.get("new") == 1


def test_monthly_allowance_covers_both_passes(agent):
    c = agent
    c.settings.application.max_per_month = 1
    c.db.save_job(_job("queued", JobStatus.QUEUED_AUTO))
    c.discovery.sources = [Source([_job("found")])]
    c.supervisor.run_cycle()
    assert _companies(c) == ["Co queued"]


def test_host_and_submit_spacing_carry_over_to_the_next_pool(agent, monkeypatch):
    c = agent
    c.settings.application.min_seconds_between = 1
    c.settings.application.per_host_start_seconds = 1
    submits = []

    async def apply_async(job, browser, gate=None, **kw):
        c.ran.append((job.company, time.monotonic()))
        await gate()
        submits.append(time.monotonic())
        c.db.set_job_status(job.id, JobStatus.DRY_RUN_OK)
        return Application(job_id=job.id, status=AppStatus.DRY_RUN_OK)

    monkeypatch.setattr(c.application, "apply_async", apply_async)
    for n in ("a", "b"):
        j = _job(n, JobStatus.QUEUED_AUTO)
        j.apply_url = f"https://same.test/{n}"
        c.db.save_job(j)
        c.supervisor.apply_queue()
    assert c.ran[1][1] - c.ran[0][1] >= 0.95
    assert submits[1] - submits[0] >= 0.95


@pytest.mark.parametrize("why", ["older scoring rules", "shared catalog"])
def test_discovery_goes_first_when_overlap_is_not_safe(agent, why):
    c = agent
    if why == "shared catalog":
        c.settings.discovery.catalog_db = "unused.db"
    else:
        c.db.set_state("match_version", "older")
    c.db.save_job(_job("queued", JobStatus.QUEUED_AUTO))
    before = []
    c.discovery.run = lambda: before.append(_companies(c)) or {}
    c.supervisor.run_cycle()
    assert before == [[]] and _companies(c) == ["Co queued"]
