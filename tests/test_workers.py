"""Phase 1 guarantees: concurrent workers, atomic claims, daily cap, idempotent submits, restart recovery."""
from collections import Counter

import pytest
from conftest import authorize_queue, dashboard_client

from internpilot.agents.verification import Verdict, VerificationAgent
from internpilot.core.lifecycle import InvalidTransition
from internpilot.core.worker_pool import WorkerPool
from internpilot.models import Application, AppStatus, Job, JobStatus

pytestmark = pytest.mark.timeout(300)


def _bench(c, base, n):
    c.settings.discovery.fixture_url = f"{base}/api/jobs?bench={n}"
    c.settings.application.auto_submit = True
    c.settings.application.dry_run = False
    c.settings.application.workers = 4
    c.settings.application.per_domain_concurrency = 4
    c.settings.matching.auto_apply_threshold = 60
    c.discovery.run()
    c.matching.score_pending()
    authorize_queue(c)  # Apply all with Auto Submit on
    return c.db.list_jobs(status="queued_auto", limit=100)


def _gh_only(jobs):
    return [j for j in jobs if "/gh/" in j.apply_url or "/lever/" in j.apply_url or "/modern/" in j.apply_url]


def test_concurrent_pool_submits_each_job_once(container, submissions, reset_portal):
    c = container
    jobs = _gh_only(_bench(c, reset_portal, 12))
    # The same jobs listed twice (e.g. two producers racing): the atomic claim must stop double work.
    out = WorkerPool(c.settings, c.db, c.application).run(jobs + jobs)
    subs = submissions()
    assert out.get("submitted") == len(jobs), out
    paths = Counter(s.get("path") or s.get("job") or str(s) for s in subs)
    assert len(subs) == len(jobs) and max(paths.values()) == 1
    assert all(c.db.get_job(j.id).status == JobStatus.SUBMITTED for j in jobs)
    # A second run over the same jobs submits nothing new.
    assert WorkerPool(c.settings, c.db, c.application).run(jobs) == {}
    assert len(submissions()) == len(jobs)
    assert all(c.db.get_job(j.id).status == JobStatus.SUBMITTED for j in jobs)  # not relabelled DUPLICATE


def test_daily_cap_holds_under_concurrency(container, submissions, reset_portal):
    c = container
    jobs = _gh_only(_bench(c, reset_portal, 12))
    c.settings.application.max_per_day = 2
    WorkerPool(c.settings, c.db, c.application).run(jobs)
    assert len(submissions()) == 2


def _force_status(c, job, status: JobStatus) -> None:
    """Write a status directly, bypassing the state machine (simulates a bug or a manual DB edit)."""
    c.db._exec("UPDATE jobs SET status=:s WHERE id=:i", {"s": status.value, "i": job.id})


def test_error_after_submit_click_is_uncertain_and_never_retried(container, submissions, reset_portal, monkeypatch):
    c = container
    job = _gh_only(_bench(c, reset_portal, 4))[0]

    async def boom(self, page, form_still_present):
        raise RuntimeError("browser crashed while waiting for confirmation")

    monkeypatch.setattr(VerificationAgent, "check", boom)
    out = WorkerPool(c.settings, c.db, c.application).run([job])
    assert out == {"uncertain": 1}
    assert c.db.get_job(job.id).status == JobStatus.SUBMIT_UNCERTAIN
    assert c.db.already_submitted(job)
    monkeypatch.undo()
    # The state machine refuses to requeue it automatically ...
    with pytest.raises(InvalidTransition):
        c.db.set_job_status(job.id, JobStatus.QUEUED_AUTO)
    # ... and even if the status were forced past it (a bug, a hand edit), the uncertain intent blocks the role.
    _force_status(c, job, JobStatus.QUEUED_AUTO)
    WorkerPool(c.settings, c.db, c.application).run([c.db.get_job(job.id)])
    assert len(submissions()) == 1  # only the original click reached the portal
    # The user says it did NOT go through: now it may be retried once.
    api = dashboard_client(c)
    _force_status(c, job, JobStatus.SUBMIT_UNCERTAIN)
    assert api.post(f"/api/jobs/{job.id}/action", json={"action": "retry"}).status_code == 409
    assert api.post(f"/api/jobs/{job.id}/action", json={"action": "not_submitted"}).json()["ok"]
    WorkerPool(c.settings, c.db, c.application).run([c.db.get_job(job.id)])
    assert c.db.get_job(job.id).status == JobStatus.SUBMITTED


def test_unverifiable_confirmation_is_uncertain(container, reset_portal, monkeypatch):
    c = container
    job = _gh_only(_bench(c, reset_portal, 4))[0]

    async def unknown(self, page, form_still_present):
        return Verdict("unknown", detail="blank page")

    monkeypatch.setattr(VerificationAgent, "check", unknown)
    app = c.application.apply(job, submit=True)
    assert app.status == AppStatus.UNCERTAIN and c.db.intent_state(app.id) == "uncertain"


def test_restart_recovery(db):
    a = Job(source="t", company="A", title="Intern", apply_url="https://a/1")
    b = Job(source="t", company="B", title="Intern", apply_url="https://b/1")
    for j in (a, b):
        j.status = JobStatus.APPLYING
        db.save_job(j)
    app_a = db.save_application(Application(job_id=a.id))
    db.save_application(Application(job_id=b.id))
    assert db.begin_submit(app_a, a)          # A died after the Submit click
    assert not db.begin_submit(app_a, a)      # a second intent for the same role is refused
    out = db.recover_interrupted()
    assert out == {"uncertain": 1, "requeued": 1, "apps_closed": 1}
    assert db.get_job(a.id).status == JobStatus.SUBMIT_UNCERTAIN
    assert db.get_job(b.id).status == JobStatus.QUEUED_AUTO   # never clicked: safe to retry
    assert db.already_submitted(a) and not db.already_submitted(b)
    assert db.claim_job(b.id) and not db.claim_job(b.id)       # atomic claim


def test_recovery_skips_inflight_jobs(db):
    j = Job(source="t", company="C", title="Intern", apply_url="https://c/1")
    j.status = JobStatus.APPLYING
    db.save_job(j)
    assert db.recover_interrupted(inflight={j.id})["requeued"] == 0
    assert db.get_job(j.id).status == JobStatus.APPLYING


@pytest.mark.parametrize("text,url,form,captcha,outcome", [
    ("Thank you for applying! Confirmation number: AB-1234", "https://x/apply", False, False, "success"),
    ("", "https://x/thank-you", False, False, "success"),
    ("Please enter the verification code", "https://x/apply", True, True, "captcha"),
    ("This field is required", "https://x/apply", True, False, "validation_error"),
    ("This position has been filled", "https://x/apply", False, False, "expired"),
    ("Loading…", "https://x/apply", False, False, "unknown"),
])
def test_verification_judge(text, url, form, captcha, outcome):
    assert VerificationAgent.judge(text, url, form, captcha).outcome == outcome


def test_worker_count_is_capped_by_free_memory():
    from internpilot.core.worker_pool import effective_workers

    assert effective_workers(8, available_mb=16_000) == 8      # plenty free: as requested
    assert effective_workers(8, available_mb=3_000) == 5       # (3000 - 1536 - 600) // 150
    assert effective_workers(4, available_mb=1_000) == 1       # never below one
    assert effective_workers(0, available_mb=16_000) == 1


def test_starts_on_one_host_are_spaced_out_but_other_hosts_are_not_held_up(container):
    """Ashby refused a burst of 16 starts in 3 minutes, so starts on one host are spaced; other hosts run freely."""
    import asyncio
    import time

    c = container
    c.settings.application.workers = 3
    c.settings.application.per_domain_concurrency = 3
    c.settings.application.per_host_start_seconds = 1.5
    starts: list[tuple[str, float]] = []

    class Stub:
        async def apply_async(self, job, browser, gate=None):
            starts.append((job.apply_url.split("/")[2], time.monotonic()))
            await asyncio.sleep(0.05)
            return Application(job_id=job.id, status=AppStatus.DRY_RUN_OK)

    jobs = [Job(id=f"sp{i}", source="greenhouse", company=f"C{i}", title="Firmware Intern",
                url=f"https://{host}/x/{i}", apply_url=f"https://{host}/x/{i}", status=JobStatus.QUEUED_AUTO)
            for i, host in enumerate(["jobs.ashbyhq.com", "jobs.ashbyhq.com", "boards.greenhouse.io"])]
    for j in jobs:
        c.db.save_job(j)
    WorkerPool(c.settings, c.db, Stub()).run(jobs)  # type: ignore[arg-type]
    t0 = min(t for _, t in starts)
    ashby = sorted(t - t0 for h, t in starts if h == "jobs.ashbyhq.com")
    other = [t - t0 for h, t in starts if h != "jobs.ashbyhq.com"]
    assert len(ashby) == 2 and ashby[1] - ashby[0] >= 1.4
    assert other and other[0] < 1.0  # the Greenhouse posting did not wait for Ashby's spacing
