"""Application credits (decision 076): what uses one, the one-time trial, and reservations under concurrency."""
import asyncio
import json
import os

import pytest

from internpilot import tenant
from internpilot.core.worker_pool import WorkerPool
from internpilot.gateway import plans
from internpilot.models import Application, AppStatus, Job, JobStatus

pytestmark = pytest.mark.timeout(120)


class Stub:
    """Completes jobs whose id ends in 'ok', fails the rest; records how many ran at once."""

    def __init__(self, db, delay=0.05):
        self.db, self.delay, self.now, self.peak, self.ran = db, delay, 0, 0, []

    async def apply_async(self, job, browser, gate=None):
        self.now += 1
        self.peak = max(self.peak, self.now)
        await asyncio.sleep(self.delay)
        self.now -= 1
        self.ran.append(job.id)
        status = AppStatus.DRY_RUN_OK if job.id.endswith("ok") else AppStatus.FAILED
        app = Application(job_id=job.id, status=status)
        app.finished_at = app.started_at
        self.db.save_application(app)
        return app


def _jobs(c, ids):
    out = []
    for i, jid in enumerate(ids):
        j = Job(id=jid, source="greenhouse", company=f"C{i}", title="Intern", url=f"https://h{i}.test/{jid}",
                apply_url=f"https://h{i}.test/{jid}", status=JobStatus.QUEUED_AUTO)
        c.db.save_job(j)
        out.append(j)
    return out


def _pool(c, stub, workers=4):
    c.settings.application.workers = workers
    c.settings.application.per_domain_concurrency = 4
    c.settings.application.per_host_start_seconds = 0
    return WorkerPool(c.settings, c.db, stub)  # type: ignore[arg-type]


def test_failed_attempts_give_their_credit_back(container):
    c = container
    c.settings.application.max_per_month = 3
    stub = Stub(c.db)
    jobs = _jobs(c, ["a-fail", "b-fail", "c-ok", "d-ok", "e-ok", "f-ok"])
    _pool(c, stub, workers=1).run(jobs)
    # Two failures didn't use the allowance: three completed, and the run stopped at the cap.
    assert c.db.completed_this_month() == 3
    assert {"c-ok", "d-ok", "e-ok"} <= set(stub.ran) and "f-ok" not in stub.ran


def test_concurrent_workers_never_cross_the_allowance(container):
    c = container
    c.settings.application.max_per_month = 5
    stub = Stub(c.db, delay=0.1)
    jobs = _jobs(c, [f"j{i}-ok" for i in range(12)])
    _pool(c, stub, workers=4).run(jobs)
    assert stub.peak > 1                      # really ran in parallel
    assert c.db.completed_this_month() == 5 and len(stub.ran) == 5


def test_trial_is_counted_over_the_accounts_life(container):
    c = container
    c.settings.application.max_total = 5
    stub = Stub(c.db)
    first = _jobs(c, [f"t{i}-ok" for i in range(3)])
    _pool(c, stub).run(first)
    # A new month would reset a monthly allowance, but not the trial: move the first three into last year.
    c.db._exec("UPDATE applications SET finished_at = '2025-01-15T00:00:00'")
    assert c.db.completed_this_month() == 0 and c.db.completed_total() == 3
    more = _jobs(c, [f"u{i}-ok" for i in range(5)])
    _pool(c, stub).run(more)
    assert c.db.completed_total() == 5


def test_economy_policy_carries_the_trial_and_admin_allowance_replaces_it():
    ent = plans.entitlement(_FakeStore("economy"), {"id": "u", "limits": "{}"})
    assert ent["trial_total"] == 5
    ent = plans.entitlement(_FakeStore("economy"), {"id": "u", "limits": json.dumps({"applications_month": 40})})
    assert ent["trial_total"] is None and ent["applications_month"] == 40
    assert plans.entitlement(_FakeStore("business"), {"id": "u", "limits": "{}"})["trial_total"] is None
    pol = {"role": "user", "hold": False, "locked": tenant.LOCKED,
           "caps": {"application.max_per_day": 5, "application.workers": 1, "llm.daily_budget_usd": 1.0,
                    "outreach.daily_cap": 0, "outreach.research_budget": 1, "application.max_total": 5}}
    assert tenant._load(json.dumps(pol))["caps"]["application.max_total"] == 5


@pytest.mark.skipif(bool(os.environ.get("INTERNPILOT_TEST_PG")),
                    reason="reads the agent database as the SQLite file the gateway reads in production")
def test_usage_reads_the_same_rule_from_a_tenant_database(container):
    import sqlite3

    c = container
    stub = Stub(c.db)
    _pool(c, stub).run(_jobs(c, ["x-ok", "y-fail"]))
    con = sqlite3.connect(f"file:{c.settings.db_path}?mode=ro", uri=True)
    try:
        assert plans.usage(con) == {"month": 1, "total": 1}
    finally:
        con.close()


class _FakeStore:
    def __init__(self, plan):
        self.plan = plan

    def one(self, q):
        return {"plan": self.plan}

    def setting(self, k):
        return "beta"
