"""Cancelling an application before it is submitted (decision 084).

A cancel and a Submit click are decided under one database lock: whichever commits first wins and the other is
refused. A cancelled job goes back to where it was before Apply, and nothing but the person starts it again."""
from __future__ import annotations

import threading

import pytest
from conftest import dashboard_client, live_apply
from test_auto_submit import _extra_job, _force
from test_extension import ext_client
from test_portals import _dashboard_open, mkjob

from internpilot.ats.forms import FormFiller
from internpilot.db import Database
from internpilot.models import Application, AppStatus, Job, JobStatus, PendingQuestion

pytestmark = pytest.mark.timeout(240)
S = JobStatus


def _live(c) -> None:
    c.settings.application.auto_submit, c.settings.application.dry_run = True, False


def _job(db, n: int = 1, status: JobStatus = S.QUEUED_REVIEW) -> Job:
    j = Job(source="test", external_id=str(n), company=f"Acme {n}", title="Engineering Intern", location="Denver, CO",
            apply_url=f"https://example.test/jobs/{n}0001", status=status)
    db.save_job(j)
    return db.get_job(j.id)


def _queue(db, j: Job) -> None:
    db.set_job_status(j.id, S.QUEUED_AUTO, actor="user", reason="apply")


def _running(db, n: int = 1) -> tuple[Job, Application]:
    """A job a worker is filling, authorized to submit."""
    j = _job(db, n)
    _queue(db, j)
    db.authorize([j.id], "b", "test")
    assert db.claim_job(j.id)
    return db.get_job(j.id), db.save_application(Application(job_id=j.id))


# ------------------------------------------------------------------ the decision itself

@pytest.mark.parametrize("before,after", [(S.QUEUED_REVIEW, S.QUEUED_REVIEW), (S.SKIPPED, S.SKIPPED),
                                          (S.REJECTED, S.REJECTED), (S.DRY_RUN_OK, S.DRY_RUN_OK),
                                          (S.NEW, S.QUEUED_REVIEW), (S.FAILED, S.QUEUED_REVIEW)])
def test_a_queued_job_goes_back_to_where_it_was(db, before, after):
    j = _job(db, status=before)
    _queue(db, j)
    db.authorize([j.id], "b", "test")
    assert db.cancel_application(j.id) == "cancelled"
    assert db.get_job(j.id).status == after
    assert db.authorization(j.id) is None and not db.claim_job(j.id)
    assert db.cancel_application(j.id) == "not_active"  # pressing it twice is harmless


def test_a_scheduled_retry_is_cancelled_for_good(db):
    j, _ = _running(db)
    j.retry_count, j.status = 1, S.RETRY_SCHEDULED
    db.save_job(j)
    assert db.cancel_application(j.id) == "cancelled"
    got = db.get_job(j.id)
    assert (got.status, got.retry_count, got.next_attempt_at) == (S.QUEUED_REVIEW, 0, None)
    assert db.due_retries() == []


def test_whichever_comes_first_wins(db):
    j, app = _running(db, 1)
    assert db.cancel_application(j.id) == "stopping"
    assert not db.begin_submit(app, j) and db.intent_state(app.id) is None

    j, app = _running(db, 2)
    assert db.begin_submit(app, j)
    assert db.cancel_application(j.id) == "too_late"
    assert db.authorization(j.id) and not db.cancel_requested(j.id)  # nothing was changed
    db.resolve_submit(app.id, "not_submitted")  # refused by the portal, but this attempt did click Submit
    assert db.cancel_application(j.id) == "too_late"


def test_cancel_and_submit_racing_from_two_processes_never_both_win(db, db_url):
    other = Database(db_url)  # its own connection, as another process has
    wins = {"cancel": 0, "submit": 0}
    for n in range(40):
        j, app = _running(db, n)
        start, got = threading.Barrier(2), {}

        def submit(j=j, app=app, start=start, got=got):
            start.wait()
            got["submit"] = db.begin_submit(app, j)

        def cancel(j=j, start=start, got=got):
            start.wait()
            got["cancel"] = other.cancel_application(j.id)

        ts = [threading.Thread(target=f) for f in (submit, cancel)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        assert (got["submit"], got["cancel"]) in {(True, "too_late"), (False, "stopping")}, got
        wins["submit" if got["submit"] else "cancel"] += 1
    assert sum(wins.values()) == 40


def test_a_form_the_person_may_have_sent_stays_uncertain(db):
    """The person can press the portal's own Submit in the shared browser: a cancel must not hide that."""
    j, app = _running(db)
    assert db.cancel_application(j.id) == "stopping"
    assert db.begin_submit(app, j, may_be_sent=True)
    db.resolve_submit(app.id, "uncertain")
    assert db.already_submitted(j)


def test_a_restart_does_not_bring_a_cancelled_application_back(db):
    j, _ = _running(db, 1)
    other, _ = _running(db, 2)
    db.cancel_application(j.id)
    db.recover_interrupted()
    assert db.get_job(j.id).status == S.QUEUED_REVIEW and db.get_job(other.id).status == S.QUEUED_AUTO
    db.set_job_status(j.id, S.QUEUED_AUTO, reason="requeued by the system")
    assert not db.claim_job(j.id) and db.get_job(j.id).status == S.QUEUED_REVIEW


# ------------------------------------------------------------------ in a real browser on the simulated portals

def _cancel_after(monkeypatch, c, job_id: str, fields: int) -> dict:
    seen = {"n": 0, "cancel": None}
    real = FormFiller._enter

    async def enter(self, page, f, ans):
        out = await real(self, page, f, ans)
        seen["n"] += 1
        if seen["n"] == fields:
            seen["cancel"] = c.db.cancel_application(job_id)
        return out

    monkeypatch.setattr(FormFiller, "_enter", enter)
    return seen


@pytest.mark.parametrize("live", [True, False])
def test_cancel_while_the_form_is_being_filled(container, submissions, monkeypatch, live):
    c = container
    _live(c)
    j, before = _extra_job(c, "/gh/31"), len(submissions())
    seen = _cancel_after(monkeypatch, c, j.id, 2)
    app = live_apply(c, j) if live else c.application.apply(j, submit=False)
    assert seen == {"n": 2, "cancel": "stopping"}  # no further field was typed
    assert app.status == AppStatus.CANCELLED and "nothing was sent" in app.error
    assert c.db.get_job(j.id).status == S.QUEUED_REVIEW and c.db.authorization(j.id) is None
    assert len(submissions()) == before and c.db.intent_state(app.id) is None


def test_cancel_while_waiting_for_its_turn_to_submit(container, submissions):
    c = container
    _live(c)
    j, before = _extra_job(c, "/gh/32"), len(submissions())
    c.db.authorize([j.id], "b", "test")

    async def run():
        from internpilot.browser import AsyncBrowserManager

        async def gate():
            assert c.db.cancel_application(j.id) == "stopping"  # everything is filled; only the click is left

        bm = AsyncBrowserManager(c.settings.storage_state_path, headless=True, timeout_ms=15_000)
        try:
            return await c.application.apply_async(j, bm, submit=True, gate=gate)
        finally:
            await bm.stop()

    import asyncio
    app = asyncio.run(run())
    assert app.status == AppStatus.CANCELLED and len(submissions()) == before


def test_cancel_after_the_click_changes_nothing(container, submissions):
    c = container
    _live(c)
    j, before, got = _extra_job(c, "/gh/33"), len(submissions()), []
    real = c.db.begin_submit

    def begin(*a, **k):
        ok = real(*a, **k)
        got.append(c.db.cancel_application(j.id))
        return ok

    c.db.begin_submit = begin
    app = live_apply(c, j)
    assert got == ["too_late"] and app.status == AppStatus.SUBMITTED and len(submissions()) == before + 1


@pytest.mark.parametrize("sent", [False, True])
def test_cancel_while_the_person_has_the_form_open(container, submissions, monkeypatch, sent):
    """Nothing pressed on the shared form: cancelled. The portal's own Submit pressed first: it may have gone out."""
    c = container
    base = c.settings.discovery.fixture_url.rsplit("/api", 1)[0]
    j = mkjob(c, base, f"/fixtures/checkbox/{98 + sent}", company=f"Shared {sent}")
    before, real, got = len(submissions()), c.application._wait_on_form, []

    async def wait(page, job, app):
        if sent:
            await page.evaluate("document.querySelector('form').requestSubmit()")
        got.append(c.db.cancel_application(job.id))
        return await real(page, job, app)

    monkeypatch.setattr(c.application, "_wait_on_form", wait)
    close = _dashboard_open(c, touch=True)
    try:
        app = live_apply(c, j)
    finally:
        close()
    assert got == ["stopping"]
    if sent:
        assert app.status == AppStatus.UNCERTAIN and "nothing was sent" not in app.error, app.error
        assert c.db.get_job(j.id).status == S.SUBMIT_UNCERTAIN and c.db.already_submitted(j)
        assert c.db.cancel_application(j.id) == "not_active" and len(submissions()) == before + 1
    else:
        assert app.status == AppStatus.CANCELLED and len(submissions()) == before
        assert c.db.intent_state(app.id) is None and c.db.get_job(j.id).status == S.QUEUED_REVIEW


def test_cancel_wins_over_a_question_and_closes_it(container, monkeypatch):
    """The form ends in open questions just as the person cancels: nothing of it lands in Needs Attention."""
    c = container
    c.settings.application.autonomy = "ask"    # by default nothing on this form would be asked (083)
    j = _extra_job(c, "/multi/34")
    real = c.application._record_pending

    def record(job, app, rep):
        real(job, app, rep)
        c.db.cancel_application(job.id)

    monkeypatch.setattr(c.application, "_record_pending", record)
    app = c.application.apply(j, submit=False)
    assert app.status == AppStatus.CANCELLED and c.db.open_question_count(j.id) == 0
    assert c.db.get_job(j.id).status == S.QUEUED_REVIEW


def test_the_guided_window_starts_a_cancelled_job_again(container):
    c = container
    j = _extra_job(c, "/gh/35")
    c.db.set_state("cancel:" + j.id, "one")
    c.settings.application.assist_headless = True
    app = c.application.apply(j, submit=False, human=True)
    assert app.status == AppStatus.DRY_RUN_OK, app.error


def test_the_pool_drops_a_cancelled_job_and_carries_on(container, submissions):
    from internpilot.core.worker_pool import WorkerPool

    c = container
    _live(c)
    c.settings.application.workers, c.settings.application.max_per_day = 1, 1  # its slot must go to the next job
    a, b = _extra_job(c, "/gh/36", city="Austin, TX"), _extra_job(c, "/gh/37", city="Boston, MA")
    before = len(submissions())
    for j in (a, b):
        _queue(c.db, j)
    c.db.authorize([a.id, b.id], "b", "test")
    real = c.db.claim_job

    def claim(jid):
        ok = real(jid)
        if jid == a.id:
            assert c.db.cancel_application(a.id) == "stopping"  # claimed, waiting for a worker
        return ok

    c.db.claim_job = claim
    pool = WorkerPool(c.settings, c.db, c.application)
    assert pool.run([c.db.get_job(a.id)]) == {}
    assert pool.run([c.db.get_job(b.id)]) == {"submitted": 1}
    assert c.db.get_job(a.id).status == S.QUEUED_REVIEW and c.db.list_applications(a.id) == []
    assert len(submissions()) == before + 1


# ------------------------------------------------------------------ the dashboard and side panel

def test_cancel_and_apply_again_from_the_dashboard(container, submissions):
    c, api = container, dashboard_client(container)
    a, b = _extra_job(c, "/gh/38", city="Austin, TX"), _extra_job(c, "/gh/39", city="Boston, MA")
    assert api.post("/api/apply", json={"ids": [a.id, b.id]}).json()["count"] == 2
    r = api.post("/api/apply/cancel", json={"ids": [a.id]}).json()
    assert r == {"cancelled": [a.id], "stopping": [], "too_late": [], "not_active": []}
    p = api.get("/api/batch").json()
    assert (p["total"], p["active"], p["cancelled"], p["other"]) == (2, 1, 1, 0)

    # Apply all leaves out the one that was cancelled by itself; its own Apply brings it back.
    every = api.post("/api/apply", json={"preview": True}).json()
    assert every["count"] == 1 and every["excluded"]["cancelled"] == 1
    assert api.post("/api/apply", json={"ids": [a.id]}).json()["count"] == 1
    assert not c.db.cancel_requested(a.id)

    # Cancel remaining: Apply all includes these again.
    r = api.post("/api/apply/cancel", json={"batch": True}).json()
    assert set(r["cancelled"]) == {a.id, b.id}
    assert api.post("/api/apply", json={"preview": True}).json()["count"] == 2
    assert api.get("/api/batch").json()["cancelled"] == 2

    api.post("/api/apply", json={"ids": [a.id]})
    c.supervisor.apply_queue()
    assert c.db.get_job(a.id).status == S.DRY_RUN_OK and c.db.get_job(b.id).status == S.QUEUED_REVIEW


def test_bad_cancel_requests_are_refused(container):
    api = dashboard_client(container)
    for body in ({}, {"ids": ["x"], "batch": True}):
        assert api.post("/api/apply/cancel", json=body).status_code == 400
    assert api.post("/api/apply/cancel", json={"ids": ["nope"]}).json()["not_active"] == ["nope"]


def test_a_form_being_filled_shows_that_it_is_stopping(container):
    c, api = container, dashboard_client(container)
    j, app = _running(c.db)
    assert api.post("/api/apply/cancel", json={"ids": [j.id]}).json()["stopping"] == [j.id]
    row = next(r for r in api.get("/api/explorer", params={"status": "applying"}).json()["items"] if r["id"] == j.id)
    line = api.get("/api/applications/page").json()["items"][0]
    assert row["cancelling"] and line["cancelling"] and api.get(f"/api/jobs/{j.id}").json()["job"]["cancelling"]
    c.db.add_question(PendingQuestion(job_id=j.id, application_id=app.id, question="Why?"))
    c.application._finish(j, app, AppStatus.DRY_RUN_OK, "filled")
    d = api.get(f"/api/applications/{app.id}").json()
    assert d["application"]["status"] == "cancelled" and d["stop"]["title"] == "Cancelled"
    assert not d["job"]["cancelling"] and api.get("/api/attention").json()["counts"]["items"] == 0


def test_skip_on_a_form_being_filled_stops_it(container):
    c, api = container, dashboard_client(container)
    j, app = _running(c.db)
    assert api.post(f"/api/jobs/{j.id}/action", json={"action": "skip"}).status_code == 200
    assert not c.db.begin_submit(app, j)
    j, app = _running(c.db, 2)
    assert c.db.begin_submit(app, j)
    r = api.post(f"/api/jobs/{j.id}/action", json={"action": "skip"})
    assert r.status_code == 409 and "already clicked" in r.json()["detail"]
    assert c.db.get_job(j.id).status == S.APPLYING


def test_the_side_panel_cancels_too(container):
    c = container
    j = _extra_job(c, "/gh/40")
    _queue(c.db, j)
    assert ext_client(c).post("/api/ext/apply/cancel", json={"ids": [j.id]}).json()["cancelled"] == [j.id]


def test_an_uncertain_submission_cannot_be_cancelled(container):
    c, api = container, dashboard_client(container)
    j = _extra_job(c, "/gh/41")
    _force(c, j.id, S.SUBMIT_UNCERTAIN)
    assert api.post("/api/apply/cancel", json={"ids": [j.id]}).json()["not_active"] == [j.id]


def test_cancel_wins_over_a_form_that_kept_clearing(container, monkeypatch):
    """Cancelled while lost answers were being entered again: it ends as cancelled, never as a failure to retry."""
    c = container
    j = _extra_job(c, "/gh/35")

    async def refill(self, page, job, rep, rounds=2):
        c.db.cancel_application(job.id)
        return ["First Name *"]

    monkeypatch.setattr(FormFiller, "refill", refill)
    app = c.application.apply(j, submit=False)
    assert app.status == AppStatus.CANCELLED and c.db.get_job(j.id).status == S.QUEUED_REVIEW
