"""Phase 3: lifecycle state machine, persisted transitions, bounded retries, schema migrations."""
from __future__ import annotations

import sqlite3
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from internpilot.agents.application import ApplicationAgent
from internpilot.core import lifecycle as lc
from internpilot.core.lifecycle import InvalidTransition, Lifecycle
from internpilot.dashboard.app import create_app
from internpilot.db import Database, _alembic_head
from internpilot.models import AppStatus, Job, JobStatus as S, utcnow


def mkjob(c, base, path):
    j = Job(source="test", external_id=path, company="Acme Robotics", title="Software Engineering Intern (Summer 2027)",
            location="Austin, TX", description="Python, C++, Linux.", apply_url=f"{base}{path}", ats="sim")
    c.db.save_job(j)
    return j


def _job(**kw) -> Job:
    base = dict(source="t", company="Acme", title="SWE Intern", location="Austin, TX", apply_url="https://x/1")
    return Job(**{**base, **kw})


# ------------------------------------------------------------------ transition rules
@pytest.mark.parametrize("old,new,actor,ok", [
    (S.APPLYING, S.SUBMITTED, "system", True),
    (S.QUEUED_AUTO, S.SUBMITTED, "system", False),       # only the application flow, from APPLYING
    (S.NEW, S.DRY_RUN_OK, "system", False),
    (S.SUBMITTED, S.QUEUED_AUTO, "system", False),       # the system never leaves SUBMITTED
    (S.SUBMITTED, S.DUPLICATE, "system", False),
    (S.SUBMITTED, S.QUEUED_AUTO, "user", False),         # nor can the user requeue a submitted job
    (S.SUBMIT_UNCERTAIN, S.QUEUED_AUTO, "system", False),
    (S.SUBMIT_UNCERTAIN, S.APPLYING, "system", False),
    (S.SUBMIT_UNCERTAIN, S.QUEUED_AUTO, "user", True),   # "not submitted, retry"
    (S.SUBMIT_UNCERTAIN, S.SUBMITTED, "user", True),     # "it was submitted"
    (S.APPLYING, S.QUEUED_AUTO, "recovery", True),       # interrupted before Submit
    (S.APPLYING, S.REJECTED, "system", False),
    (S.RETRY_SCHEDULED, S.QUEUED_AUTO, "system", True),
    (S.RETRY_SCHEDULED, S.FAILED, "system", True),
    (S.QUEUED_REVIEW, S.QUEUED_AUTO, "user", True),
    (S.NEW, S.QUEUED_AUTO, "system", True),
])
def test_transition_rules(old, new, actor, ok):
    assert lc.allowed(old, new, actor) is ok


def test_every_status_has_a_lifecycle_state():
    assert set(lc.STATUS_LIFECYCLE) == set(S)
    used = set(lc.STATUS_LIFECYCLE.values()) | set(lc.CHECKPOINTS) | {Lifecycle.DISCOVERED, Lifecycle.SCORED}
    assert used == set(Lifecycle)  # all 17 spec states are reachable


def test_retry_backoff_is_exponential_and_capped():
    d = [lc.retry_delay(n, 15, 360) for n in range(1, 7)]
    assert d[:4] == [timedelta(minutes=m) for m in (15, 30, 60, 120)]
    assert d[-1] == timedelta(minutes=360)


# ------------------------------------------------------------------ persistence
def test_status_changes_are_persisted_with_lifecycle_path(db):
    j = _job()
    db.save_job(j)
    j.status = S.QUEUED_AUTO
    db.save_job(j, reason="score 88")
    assert db.claim_job(j.id)
    rows = db.transitions(j.id)
    assert [(r["from_state"], r["to_state"]) for r in rows] == [
        ("DISCOVERED", "NORMALIZED"), ("NORMALIZED", "SCORED"), ("SCORED", "QUEUED"), ("QUEUED", "IN_PROGRESS")]
    assert rows[1]["reason"] == "score 88" and rows[-1]["actor"] == "system"
    assert db.get_job(j.id).lifecycle == "IN_PROGRESS"


def test_illegal_change_is_refused_and_nothing_is_written(db):
    j = _job(status=S.SUBMITTED)
    db.save_job(j)
    n = len(db.transitions(j.id))
    with pytest.raises(InvalidTransition):
        db.set_job_status(j.id, S.QUEUED_AUTO)
    j.status = S.DUPLICATE
    with pytest.raises(InvalidTransition):
        db.save_job(j)
    assert db.get_job(j.id).status == S.SUBMITTED and len(db.transitions(j.id)) == n


def test_checkpoints_only_while_applying(db):
    j = _job(status=S.QUEUED_AUTO)
    db.save_job(j)
    db.checkpoint(j.id, None, Lifecycle.FORM_ANALYSIS)  # ignored: not applying
    assert db.get_job(j.id).lifecycle == "QUEUED"
    db.claim_job(j.id)
    db.checkpoint(j.id, None, Lifecycle.FORM_ANALYSIS, "step 1")
    db.checkpoint(j.id, None, Lifecycle.FORM_ANALYSIS)  # repeated checkpoint: recorded once
    db.checkpoint(j.id, None, Lifecycle.FORM_COMPLETION)
    kinds = [(r["kind"], r["to_state"]) for r in db.transitions(j.id)][-3:]
    assert kinds == [("status", "IN_PROGRESS"), ("checkpoint", "FORM_ANALYSIS"), ("checkpoint", "FORM_COMPLETION")]


def test_dry_run_records_form_checkpoints(container):
    c = container
    j = mkjob(c, c.settings.discovery.fixture_url.rsplit("/api", 1)[0], "/gh/1")
    app = c.application.apply(j, submit=False)
    assert app.status == AppStatus.DRY_RUN_OK
    states = [r["to_state"] for r in c.db.transitions(j.id)]
    assert states[-4:] == ["FORM_ANALYSIS", "FORM_COMPLETION", "READY_TO_SUBMIT", "READY_TO_SUBMIT"]
    assert c.db.list_applications(j.id)[0].checkpoint == "READY_TO_SUBMIT"


# ------------------------------------------------------------------ retries and dead letter
def test_transient_failures_retry_with_backoff_then_dead_letter(container, monkeypatch):
    c = container
    c.settings.application.max_retries = 2
    j = mkjob(c, c.settings.discovery.fixture_url.rsplit("/api", 1)[0], "/gh/1")

    async def flaky(self, page, *a, **kw):
        raise TimeoutError("portal timed out")

    monkeypatch.setattr(ApplicationAgent, "_run", flaky)
    for attempt in (1, 2):
        app = c.application.apply(j, submit=False)
        got = c.db.get_job(j.id)
        assert app.status == AppStatus.FAILED and got.status == S.RETRY_SCHEDULED
        assert got.retry_count == attempt and got.next_attempt_at > utcnow()
        assert c.supervisor.promote_due_retries() == 0  # backoff not elapsed
        c.db._exec("UPDATE jobs SET next_attempt_at=:t WHERE id=:i",
                   {"t": (utcnow() - timedelta(seconds=1)).isoformat(), "i": j.id})
        assert c.supervisor.promote_due_retries() == 1
        assert c.db.get_job(j.id).status == S.QUEUED_AUTO
        j = c.db.get_job(j.id)
    app = c.application.apply(j, submit=False)
    assert c.db.get_job(j.id).status == S.FAILED and "dead letter" in app.error
    assert c.db.get_job(j.id).lifecycle == "FAILED"


def test_permanent_failure_is_not_retried(container, monkeypatch):
    c = container
    j = mkjob(c, c.settings.discovery.fixture_url.rsplit("/api", 1)[0], "/gh/1")

    async def broken(self, page, *a, **kw):
        raise ValueError("selector logic bug")

    monkeypatch.setattr(ApplicationAgent, "_run", broken)
    c.application.apply(j, submit=False)
    assert c.db.get_job(j.id).status == S.FAILED and c.db.get_job(j.id).retry_count == 0


def test_dashboard_refuses_illegal_user_actions(container):
    c = container
    j = _job(status=S.SUBMITTED)
    c.db.save_job(j)
    api = TestClient(create_app(c))
    assert api.post(f"/api/jobs/{j.id}/action", json={"action": "approve"}).status_code == 409
    assert c.db.get_job(j.id).status == S.SUBMITTED
    detail = api.get(f"/api/jobs/{j.id}").json()
    assert detail["transitions"][0]["to_state"] == "VERIFIED"
    assert api.get("/api/stats").json()["lifecycle"]["VERIFIED"] == 1


# ------------------------------------------------------------------ migrations
LEGACY_SCHEMA = """
CREATE TABLE jobs (id TEXT PRIMARY KEY, source TEXT, external_id TEXT, company TEXT, title TEXT, location TEXT,
  remote INTEGER, description TEXT, url TEXT, apply_url TEXT, posted_at TEXT, deadline TEXT, discovered_at TEXT,
  last_seen_at TEXT, ats TEXT, status TEXT, score REAL, score_breakdown TEXT, explanation TEXT, flags TEXT,
  dedupe_key TEXT, duplicate_of TEXT);
CREATE INDEX ix_jobs_status ON jobs(status);
CREATE TABLE applications (id INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT, status TEXT, started_at TEXT,
  finished_at TEXT, attempt INTEGER, ats TEXT, confirmation TEXT, receipt_path TEXT, screenshots TEXT,
  answers TEXT, error TEXT, dry_run INTEGER);
CREATE TABLE llm_usage (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, purpose TEXT, model TEXT,
  input_tokens INTEGER, output_tokens INTEGER, cost_usd REAL);
CREATE TABLE state (key TEXT PRIMARY KEY, value TEXT);
INSERT INTO jobs (id, source, company, title, status, score, score_breakdown, flags, dedupe_key, discovered_at,
  last_seen_at)
  VALUES ('j1','gh','Acme','SWE Intern','submitted',91,'{}','[]','acme|swe intern|','2026-11-01T00:00:00+00:00',
          '2026-11-01T00:00:00+00:00'),
         ('j2','gh','Beta','HW Intern','queued_review',70,'{}','[]','beta|hw intern|','2026-11-02T00:00:00+00:00',
          '2026-11-02T00:00:00+00:00');
INSERT INTO applications (job_id, status, attempt, ats, screenshots, answers, dry_run, started_at)
  VALUES ('j1','submitted',1,'greenhouse','[]','{}',0,'2026-11-03T00:00:00+00:00');
INSERT INTO llm_usage (ts, purpose, model, input_tokens, output_tokens, cost_usd)
  VALUES ('2026-11-30T00:00:00+00:00','matching','claude-opus-5-5',100,10,0.0006);
INSERT INTO state VALUES ('mode','paused');
"""


def test_pre_alembic_database_is_adopted_in_place(tmp_path):
    """A database from before Phase 2 (no cost-attribution columns, several tables missing) keeps every row."""
    path = tmp_path / "legacy.db"
    con = sqlite3.connect(path)
    con.executescript(LEGACY_SCHEMA)
    con.close()
    db = Database(path)
    assert db.migrated_from is None
    assert db.get_state("mode") == "paused"
    assert {j.id: (j.status, j.lifecycle) for j in db.list_jobs()} == {
        "j1": (S.SUBMITTED, "VERIFIED"), "j2": (S.QUEUED_REVIEW, "REVIEW_REQUIRED")}
    assert db.list_applications()[0].ats == "greenhouse"
    assert db.usage_summary()["total_calls"] == 1
    db.record_usage("matching", "claude-haiku-5-5", 1, 1, 0.0, job_id="j2", session_id="s", cached=True)
    assert db.usage_by_session("s")["calls"] == 1
    # The new tables work, ids keep counting from the old sequence, and reopening is a no-op.
    from internpilot.models import Application
    assert db.save_application(Application(job_id="j2")).id == 2
    db.close()
    again = Database(path)
    assert again.migrated_from == _alembic_head() and again.job_count() == 2


def test_alembic_head_matches_schema_module(tmp_path):
    """The migrations produce exactly the tables and columns internpilot/schema.py declares."""
    from sqlalchemy import inspect

    from internpilot.schema import metadata

    db = Database(tmp_path / "fresh.db")
    insp = inspect(db.engine)
    for t in metadata.sorted_tables:
        assert {c["name"] for c in insp.get_columns(t.name)} == set(t.c.keys()), t.name
        declared = {i.name for i in t.indexes}
        assert declared <= {i["name"] for i in insp.get_indexes(t.name)}, t.name


def test_copy_database_preserves_rows_and_sequences(tmp_path, db_url):
    """SQLite -> the test backend (another SQLite file, or PostgreSQL when INTERNPILOT_TEST_PG is set)."""
    from internpilot.models import Application
    from scripts.copy_database import copy_database

    src = Database(tmp_path / "src.db")
    for i in range(3):
        j = _job(apply_url=f"https://x/{i}", title=f"SWE Intern {i}")
        src.save_job(j)
        src.save_application(Application(job_id=j.id))
    src.log("hello", data={"k": 1})
    src.emb_put_many("m", {"k1": __import__("numpy").ones(4, dtype="float32")})
    src.close()
    counts = copy_database(str(tmp_path / "src.db"), db_url)
    assert all(a == b for a, b in counts.values()) and counts["jobs"] == (3, 3)
    dst = Database(db_url)
    assert dst.save_application(Application(job_id="x")).id == 4  # sequence continues after copied ids
    assert list(dst.emb_get_many(["k1"])["k1"]) == [1.0] * 4
    assert len(dst.transitions(dst.list_jobs()[0].id)) == 1
    with pytest.raises(SystemExit):
        copy_database(str(tmp_path / "src.db"), db_url)  # target not empty: refuses
    dst.close()
