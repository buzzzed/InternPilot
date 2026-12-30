"""Persistence on SQLAlchemy Core: SQLite (WAL) by default, PostgreSQL by URL.

`Database(path_or_url)` opens the database and brings its schema to the latest Alembic revision; an existing
pre-Alembic SQLite file is adopted in place (see migrations/versions/0001_baseline.py). Method signatures are
unchanged from the sqlite3 version, so callers above this layer did not change.

Every job status change goes through the lifecycle state machine (core/lifecycle.py) and is persisted to
`state_transitions` in the same transaction as the change itself.
"""
from __future__ import annotations

import json
import logging
import re
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any

from sqlalchemy import (
    Connection,
    Engine,
    and_,
    bindparam,
    case,
    create_engine,
    delete,
    event,
    func,
    or_,
    select,
    text,
    update,
)
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.pool import StaticPool

from .core import lifecycle as lc
from .models import (
    Application,
    AppStatus,
    Job,
    JobStatus,
    PendingQuestion,
    make_dedupe_key,
    utcnow,
)
from .schema import (
    answer_cache,
    applications,
    embeddings,
    events,
    form_plans,
    jobs,
    kb_answers,
    llm_cache,
    llm_usage,
    op_counts,
    pending_questions,
    question_log,
    research_cache,
    state,
    state_transitions,
    submit_authorizations,
    submit_intents,
)

BLOCKING_INTENT = ("pending", "uncertain", "confirmed")
CANCEL = "cancel:"  # state key prefix: the person cancelled this job's application (decision 084)
# Where a cancelled job goes back to: what it was before the person pressed Apply (a new one counts as not applied).
BEFORE_APPLY = {JobStatus.QUEUED_REVIEW, JobStatus.SKIPPED, JobStatus.REJECTED, JobStatus.DRY_RUN_OK, JobStatus.NEW}
# Columns save_job overwrites on conflict; id, source, external_id and discovered_at are set once, on insert.
JOB_UPDATE_COLS = tuple(c.name for c in jobs.c if c.name not in {"id", "source", "external_id", "discovered_at"})
MIGRATIONS = Path(__file__).parent / "migrations"


def _iso(d: datetime | None) -> str | None:
    return d.isoformat() if d else None


_audit = logging.getLogger("internpilot.audit")
_LEVELS = {"debug": logging.DEBUG, "info": logging.INFO, "warn": logging.WARNING, "warning": logging.WARNING,
           "error": logging.ERROR}


def _dt(s: str | None) -> datetime | None:
    return datetime.fromisoformat(s) if s else None


def qkey(question: str) -> str:
    q = re.sub(r"[^a-z0-9 ]", " ", question.lower())
    q = re.sub(r"\b(please|your|you|the|a|an|do|are|is|of|for|in|to)\b", " ", q)
    return " ".join(q.split())[:200]


_POSTING_ID = re.compile(r"\d{4,}|[0-9a-f]{8}-[0-9a-f]{4}-|[A-Z]{1,4}[-_]?\d{3,}", re.I)


def specific_url(url: str | None) -> bool:
    """True when a link names one posting (an id in its path), not a careers landing or search page."""
    if not url:
        return False
    from urllib.parse import urlparse

    p = urlparse(url)
    return bool(_POSTING_ID.search(p.path) or re.search(r"gh_jid=\d+", p.query))


def database_url(path_or_url: str | Path) -> str:
    """A filesystem path means SQLite; anything with a scheme is used as a SQLAlchemy URL
    (e.g. postgresql+psycopg://user@host/internpilot)."""
    s = str(path_or_url)
    if "://" in s:
        return s
    if s == ":memory:":
        return "sqlite://"
    return f"sqlite:///{s}"


@lru_cache(maxsize=1)
def _alembic_head() -> str:
    from alembic.script import ScriptDirectory

    return ScriptDirectory.from_config(_alembic_config()).get_current_head() or ""


def _alembic_config():
    from alembic.config import Config

    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS))
    return cfg


def migrate(engine: Engine) -> str | None:
    """Upgrade the schema to head. Returns the revision it started from (None for a new/pre-Alembic DB)."""
    from alembic import command
    from alembic.runtime.migration import MigrationContext

    with engine.connect() as conn:
        current = MigrationContext.configure(conn).get_current_revision()
    if current == _alembic_head():
        return current
    cfg = _alembic_config()
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "head")
    return current


class Database:
    def __init__(self, path: str | Path):
        self.path = str(path)
        self.url = database_url(path)
        self.dialect = self.url.split(":", 1)[0].split("+", 1)[0]
        if self.dialect == "sqlite":
            if self.url != "sqlite://":
                Path(self.url.removeprefix("sqlite:///")).parent.mkdir(parents=True, exist_ok=True)
            # One shared connection serialized by a lock: the same concurrency model as the sqlite3 version.
            self.engine = create_engine(self.url, poolclass=StaticPool,
                                        connect_args={"check_same_thread": False, "timeout": 30})

            @event.listens_for(self.engine, "connect")
            def _pragmas(dbapi_conn, _rec):  # noqa: ANN001
                cur = dbapi_conn.cursor()
                cur.execute("PRAGMA journal_mode=WAL")
                cur.execute("PRAGMA synchronous=NORMAL")
                cur.close()
        else:
            self.engine = create_engine(self.url, pool_pre_ping=True, pool_size=5, max_overflow=5)
        self._lock = threading.RLock()
        self._stmts: dict = {}
        self._listeners: list = []   # called after a commit that recorded an event or a state transition
        self._dirty = False
        self.migrated_from = migrate(self.engine)

    def close(self) -> None:
        self.engine.dispose()

    # ------------------------------------------------------------ helpers
    @contextmanager
    def _tx(self) -> Iterator[Connection]:
        with self._lock:
            self._dirty = False
            with self.engine.begin() as conn:
                yield conn
            if self._dirty:
                self._dirty = False
                self._notify()

    # ------------------------------------------------------------ change notification (live dashboard)
    def add_listener(self, fn) -> None:  # noqa: ANN001
        self._listeners.append(fn)

    def remove_listener(self, fn) -> None:  # noqa: ANN001
        if fn in self._listeners:
            self._listeners.remove(fn)

    def _notify(self) -> None:
        for fn in list(self._listeners):
            try:
                fn()
            except Exception:  # noqa: BLE001 - a listener must never break a write
                pass

    def event_cursor(self) -> tuple[int, int]:
        e = self._one(select(func.coalesce(func.max(events.c.id), 0).label("m")))["m"]
        t = self._one(select(func.coalesce(func.max(state_transitions.c.id), 0).label("m")))["m"]
        return int(e), int(t)

    def events_after(self, after_id: int, limit: int = 500) -> list[dict]:
        return self._all(select(events).where(events.c.id > after_id).order_by(events.c.id).limit(limit))

    def transitions_after(self, after_id: int, limit: int = 500) -> list[dict]:
        return self._all(select(state_transitions).where(state_transitions.c.id > after_id)
                         .order_by(state_transitions.c.id).limit(limit))

    def _exec(self, stmt: Any, params: dict | list | None = None):
        """Run one statement in its own transaction. `stmt` is a Core statement or a SQL string."""
        if isinstance(stmt, str):
            stmt = text(stmt)
        with self._tx() as conn:
            return conn.execute(stmt, params or {})

    def _all(self, stmt: Any, params: dict | None = None) -> list[dict]:
        if isinstance(stmt, str):
            stmt = text(stmt)
        with self._tx() as conn:
            return [dict(r._mapping) for r in conn.execute(stmt, params or {})]

    def _one(self, stmt: Any) -> dict:
        return self._all(stmt)[0]

    def _upsert(self, table, keys: tuple[str, ...], update_cols: tuple[str, ...]):
        """INSERT ... ON CONFLICT DO UPDATE, built once per shape and executed with bound parameters
        (building statements from literal values made SQLAlchemy re-hash every value on every call)."""
        k = (table.name, keys, update_cols)
        stmt = self._stmts.get(k)
        if stmt is None:
            ins = (pg_insert if self.dialect == "postgresql" else sqlite_insert)(table)
            stmt = (ins.on_conflict_do_update(index_elements=list(keys),
                                              set_={c: ins.excluded[c] for c in update_cols})
                    if update_cols else ins.on_conflict_do_nothing(index_elements=list(keys)))
            self._stmts[k] = stmt
        return stmt

    # ------------------------------------------------------------ lifecycle
    def _transition(self, conn: Connection, job_id: str, old: JobStatus | None, new: JobStatus, actor: str,
                    reason: str = "", app_id: int | None = None, from_state: str | None = None) -> str:
        """Validate a status change and persist its lifecycle edges. Returns the new lifecycle state."""
        lc.check(old, new, actor)
        self._dirty = True
        if actor == "user" and new == JobStatus.QUEUED_AUTO:  # they chose it again: an earlier cancel is over
            conn.execute(delete(state).where(state.c.key == CANCEL + job_id))
        edges = lc.path(old, new)
        now = _iso(utcnow())
        for i, (frm, to) in enumerate(edges):
            if i == 0 and from_state:
                frm = lc.Lifecycle(from_state) if from_state in lc.Lifecycle.__members__ else frm
            conn.execute(state_transitions.insert(), dict(
                ts=now, job_id=job_id, application_id=app_id, kind="status",
                from_status=old.value if old else None, to_status=new.value,
                from_state=frm.value if frm else None, to_state=to.value, actor=actor, reason=reason[:300]))
        return edges[-1][1].value

    def _status_of(self, conn: Connection, job_id: str) -> tuple[JobStatus | None, str | None]:
        r = conn.execute(select(jobs.c.status, jobs.c.lifecycle).where(jobs.c.id == job_id)).first()
        return (JobStatus(r.status), r.lifecycle) if r else (None, None)

    def _move(self, conn: Connection, job_id: str, new: JobStatus, actor: str, reason: str,
              where_status: tuple[str, ...] | None = None) -> bool:
        """Status-only change (no other columns), validated and recorded. False if the row did not match."""
        old, old_lc = self._status_of(conn, job_id)
        if old is None or (where_status is not None and old.value not in where_status):
            return False
        if old == new:
            return True
        new_lc = self._transition(conn, job_id, old, new, actor, reason, from_state=old_lc)
        q = update(jobs).where(jobs.c.id == job_id, jobs.c.status == old.value)
        return conn.execute(q.values(status=new.value, lifecycle=new_lc)).rowcount == 1

    def checkpoint(self, job_id: str, app_id: int | None, state_name: lc.Lifecycle | str, detail: str = "") -> None:
        """Record progress inside an application attempt (FORM_ANALYSIS, FORM_COMPLETION, READY_TO_SUBMIT)."""
        to = lc.Lifecycle(state_name)
        assert to in lc.CHECKPOINTS, to
        with self._tx() as conn:
            old, old_lc = self._status_of(conn, job_id)
            if old != JobStatus.APPLYING or old_lc == to.value:
                return
            self._dirty = True
            conn.execute(state_transitions.insert(), dict(
                ts=_iso(utcnow()), job_id=job_id, application_id=app_id, kind="checkpoint",
                from_status=old.value, to_status=old.value, from_state=old_lc, to_state=to.value, actor="system",
                reason=detail[:300]))
            conn.execute(update(jobs).where(jobs.c.id == job_id).values(lifecycle=to.value))
            if app_id is not None:
                conn.execute(update(applications).where(applications.c.id == app_id).values(checkpoint=to.value))

    def transitions(self, job_id: str) -> list[dict]:
        return self._all(select(state_transitions).where(state_transitions.c.job_id == job_id)
                         .order_by(state_transitions.c.id))

    def lifecycle_counts(self) -> dict[str, int]:
        rows = self._all(select(jobs.c.lifecycle, func.count().label("n")).group_by(jobs.c.lifecycle))
        return {r["lifecycle"] or "": r["n"] for r in rows}

    # ------------------------------------------------------------ jobs
    @staticmethod
    def _row_to_job(r: dict) -> Job:
        return Job(
            id=r["id"], source=r["source"], external_id=r["external_id"] or "",
            company=r["company"], title=r["title"], location=r["location"] or "",
            remote=bool(r["remote"]), description=r["description"] or "", url=r["url"] or "",
            apply_url=r["apply_url"] or "", posted_at=_dt(r["posted_at"]), deadline=_dt(r["deadline"]),
            discovered_at=_dt(r["discovered_at"]), last_seen_at=_dt(r["last_seen_at"]),
            ats=r["ats"] or "unknown", status=JobStatus(r["status"]), score=r["score"],
            score_breakdown=json.loads(r["score_breakdown"] or "{}"), explanation=r["explanation"] or "",
            flags=json.loads(r["flags"] or "[]"), dedupe_key=r["dedupe_key"], duplicate_of=r["duplicate_of"],
            lifecycle=r["lifecycle"] or "", retry_count=r["retry_count"] or 0,
            next_attempt_at=_dt(r["next_attempt_at"]),
            updated_at=_dt(r.get("updated_at")), content_hash=r.get("content_hash") or "",
            closed_at=_dt(r.get("closed_at")), missing_count=r.get("missing_count") or 0,
            season=r.get("season") or "", compensation=r.get("compensation") or "", workplace=r.get("workplace") or "",
            kind=r.get("kind") or "internship", kind_confidence=r.get("kind_confidence"),
            source_confidence=r.get("source_confidence") or "", match=json.loads(r.get("match") or "{}"),
        )

    def save_job(self, j: Job, actor: str = "system", reason: str = "") -> None:
        vals = dict(
            id=j.id, source=j.source, external_id=j.external_id, company=j.company, title=j.title,
            location=j.location, remote=int(j.remote), description=j.description, url=j.url, apply_url=j.apply_url,
            posted_at=_iso(j.posted_at), deadline=_iso(j.deadline), discovered_at=_iso(j.discovered_at),
            last_seen_at=_iso(j.last_seen_at), ats=j.ats, status=j.status.value, score=j.score,
            score_breakdown=json.dumps(j.score_breakdown), explanation=j.explanation, flags=json.dumps(j.flags),
            dedupe_key=j.dedupe_key, duplicate_of=j.duplicate_of, retry_count=j.retry_count,
            next_attempt_at=_iso(j.next_attempt_at),
            updated_at=_iso(j.updated_at or j.discovered_at), content_hash=j.content_hash or None,
            closed_at=_iso(j.closed_at), missing_count=j.missing_count, season=j.season or None,
            compensation=j.compensation or None, workplace=j.workplace or None,
            kind=j.kind or "internship", kind_confidence=j.kind_confidence, source_confidence=j.source_confidence or None,
            match=json.dumps(j.match) if j.match else None,
        )
        with self._tx() as conn:
            old, old_lc = self._status_of(conn, j.id)
            if old != j.status:
                vals["lifecycle"] = self._transition(conn, j.id, old, j.status, actor, reason, from_state=old_lc)
            else:
                vals["lifecycle"] = old_lc or lc.STATUS_LIFECYCLE[j.status].value
            # discovered_at and source are set once, on insert
            conn.execute(self._upsert(jobs, ("id",), JOB_UPDATE_COLS), vals)
        j.lifecycle = vals["lifecycle"]

    def save_rescore(self, j: Job, before: JobStatus) -> None:
        """Claim only the unchanged row and update matching fields, never overwrite newer user actions."""
        with self._tx() as conn:
            result = conn.execute(update(jobs).where(jobs.c.id == j.id, jobs.c.status == before.value).values(
                score=j.score, score_breakdown=json.dumps(j.score_breakdown), explanation=j.explanation,
                kind=j.kind or "internship", kind_confidence=j.kind_confidence,
                match=json.dumps(j.match) if j.match else None))
            if result.rowcount:
                self._move(conn, j.id, j.status, "system", "re-scored")
            else:
                current, _ = self._status_of(conn, j.id)
                j.status = current or before

    def mark_sibling(self, j: Job, keep: Job) -> bool:
        """Do not merge a role whose queue state changed since grouping."""
        with self._tx() as conn:
            result = conn.execute(update(jobs).where(jobs.c.id == j.id, jobs.c.status == j.status.value).values(
                duplicate_of=keep.id, explanation=f"Same role as {keep.location or 'another posting'} "
                f"(applying once). {j.explanation or ''}"))
            return bool(result.rowcount) and self._move(conn, j.id, JobStatus.DUPLICATE, "system", "same role")

    def get_job(self, job_id: str) -> Job | None:
        rows = self._all(select(jobs).where(jobs.c.id == job_id))
        return self._row_to_job(rows[0]) if rows else None

    def find_duplicate(self, job: Job) -> Job | None:
        """Same role from another source/URL: matching dedupe key, or the same apply URL when that URL names one
        posting. A generic careers page ("https://example.com/careers") is shared by many roles, so it never makes
        two postings duplicates on its own."""
        key = job.dedupe_key or make_dedupe_key(job.company, job.title, job.location)
        key_match: Any = jobs.c.dedupe_key == key
        if job.external_id and ":" in (job.source or ""):
            # Two requisitions on one employer board ("greenhouse:spacex") are two positions, even with the same
            # title and city (the same posting URL still makes them one, below). Feeds that mix many employers'
            # postings (no board in the source name) carry cross-posts, so the key alone decides there.
            key_match = and_(key_match, or_(jobs.c.source != job.source, jobs.c.source.is_(None),
                                            jobs.c.external_id.is_(None), jobs.c.external_id == job.external_id))
        same = [key_match]
        if specific_url(job.apply_url):
            same.append(jobs.c.apply_url == job.apply_url)
        cond = [jobs.c.id != job.id, jobs.c.duplicate_of.is_(None), or_(*same)]
        q = select(jobs).where(*cond).limit(1)
        rows = self._all(q)
        return self._row_to_job(rows[0]) if rows else None

    ORDERS = {
        # NULLs placed as SQLite always placed them, so ordering is identical on PostgreSQL.
        "score DESC": lambda: jobs.c.score.desc().nulls_last(),
        "discovered_at DESC": lambda: jobs.c.discovered_at.desc().nulls_last(),
        "posted_at DESC": lambda: jobs.c.posted_at.desc().nulls_last(),
        # Case-insensitive A-Z in byte order on both backends (PostgreSQL's locale collation would differ).
        "company ASC": lambda: func.lower(jobs.c.company).asc().nulls_first(),
    }

    def list_jobs(
        self,
        status: str | list[str] | None = None,
        company: str | None = None,
        q: str | None = None,
        min_score: float | None = None,
        since: datetime | None = None,
        order: str = "score DESC",
        limit: int = 500,
        source: str | None = None,
    ) -> list[Job]:
        stmt = select(jobs)
        if status:
            stmt = stmt.where(jobs.c.status.in_([status] if isinstance(status, str) else list(status)))
        if company:
            stmt = stmt.where(func.lower(jobs.c.company).like(f"%{company.lower()}%"))
        if q:
            pat = f"%{q.lower()}%"
            stmt = stmt.where(or_(func.lower(jobs.c.title).like(pat), func.lower(jobs.c.company).like(pat),
                                  func.lower(jobs.c.location).like(pat)))
        if min_score is not None:
            stmt = stmt.where(jobs.c.score >= min_score)
        if since:
            stmt = stmt.where(jobs.c.discovered_at >= since.isoformat())
        if source:
            stmt = stmt.where(jobs.c.source == source)
        key = self.ORDERS.get(order, self.ORDERS["score DESC"])()
        if order == "company ASC" and self.dialect == "postgresql":
            key = func.lower(jobs.c.company).collate("C").asc().nulls_first()
        stmt = stmt.order_by(key, jobs.c.id).limit(limit)
        return [self._row_to_job(r) for r in self._all(stmt)]

    def set_job_status(self, job_id: str, status: JobStatus, actor: str = "system", reason: str = "") -> None:
        with self._tx() as conn:
            self._move(conn, job_id, status, actor, reason)

    def job_count(self) -> int:
        return self._one(select(func.count().label("n")).select_from(jobs))["n"]

    def job_counts(self) -> dict[str, int]:
        rows = self._all(select(jobs.c.status, func.count().label("n")).group_by(jobs.c.status))
        return {r["status"]: r["n"] for r in rows}

    def seen_ids_for_source(self, source: str) -> set[str]:
        return {r["id"] for r in self._all(select(jobs.c.id).where(jobs.c.source == source))}

    def due_retries(self, now: datetime | None = None) -> list[Job]:
        now = now or utcnow()
        q = select(jobs).where(jobs.c.status == JobStatus.RETRY_SCHEDULED.value,
                               or_(jobs.c.next_attempt_at.is_(None), jobs.c.next_attempt_at <= now.isoformat()))
        return [self._row_to_job(r) for r in self._all(q)]

    # ------------------------------------------------------------ applications
    @staticmethod
    def _row_to_app(r: dict) -> Application:
        return Application(
            id=r["id"], job_id=r["job_id"], status=AppStatus(r["status"]), started_at=_dt(r["started_at"]),
            finished_at=_dt(r["finished_at"]), attempt=r["attempt"], ats=r["ats"], confirmation=r["confirmation"],
            receipt_path=r["receipt_path"], screenshots=json.loads(r["screenshots"] or "[]"),
            answers=json.loads(r["answers"] or "{}"), error=r["error"], dry_run=bool(r["dry_run"]),
            checkpoint=r["checkpoint"], answer_sources=json.loads(r.get("answer_sources") or "{}"),
            evidence=json.loads(r.get("evidence") or "{}"),
        )

    def save_application(self, a: Application) -> Application:
        vals = dict(
            job_id=a.job_id, status=a.status.value, started_at=_iso(a.started_at), finished_at=_iso(a.finished_at),
            attempt=a.attempt, ats=a.ats, confirmation=a.confirmation, receipt_path=a.receipt_path,
            screenshots=json.dumps(a.screenshots), answers=json.dumps(a.answers), error=a.error,
            dry_run=int(a.dry_run), answer_sources=json.dumps(a.answer_sources), evidence=json.dumps(a.evidence),
        )
        with self._tx() as conn:
            if a.id is None:
                a.id = conn.execute(applications.insert(), vals).inserted_primary_key[0]
            else:
                conn.execute(update(applications).where(applications.c.id == bindparam("_id")), {**vals, "_id": a.id})
        return a

    def list_applications(self, job_id: str | None = None, limit: int = 500) -> list[Application]:
        q = select(applications).order_by(applications.c.id.desc())
        q = q.where(applications.c.job_id == job_id) if job_id else q.limit(limit)
        return [self._row_to_app(r) for r in self._all(q)]

    def latest_applications(self, job_ids: list[str]) -> dict[str, Application]:
        """The most recent application of each job, in one query (the action center lists hundreds of jobs)."""
        out: dict[str, Application] = {}
        for i in range(0, len(job_ids), 500):
            part = job_ids[i:i + 500]
            newest = select(func.max(applications.c.id)).where(applications.c.job_id.in_(part)) \
                .group_by(applications.c.job_id)
            for r in self._all(select(applications).where(applications.c.id.in_(newest))):
                a = self._row_to_app(r)
                out[a.job_id] = a
        return out

    def completed_this_month(self) -> int:
        """Applications that count against a plan's allowance: completed (submitted, or filled in a dry run) this
        calendar month, once per job. Failed attempts and the agent's own retries never count."""
        start = utcnow().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        q = select(func.count(func.distinct(applications.c.job_id)).label("n")).where(
            applications.c.status.in_(("submitted", "dry_run_ok")), applications.c.finished_at >= start.isoformat())
        return int(self._one(q)["n"])

    def completed_total(self) -> int:
        """Completed applications over the account's life (the one-time trial), once per job."""
        q = select(func.count(func.distinct(applications.c.job_id)).label("n")).where(
            applications.c.status.in_(("submitted", "dry_run_ok")))
        return int(self._one(q)["n"])

    def submitted_today(self) -> int:
        start = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
        q = select(func.count().label("n")).select_from(applications).where(
            applications.c.status == "submitted", applications.c.finished_at >= start.isoformat())
        return self._one(q)["n"]

    @staticmethod
    def _same_role(t, job: Job):
        return or_(t.c.job_id == job.id if t is submit_intents else t.c.id == job.id,
                   t.c.dedupe_key == job.dedupe_key,
                   and_(t.c.apply_url != "", t.c.apply_url == job.apply_url))

    def already_submitted(self, job: Job, conn: Connection | None = None) -> bool:
        """True if this role (or a duplicate of it) has a submitted application or an open/uncertain submit."""
        q = (select(applications.c.id).join(jobs, applications.c.job_id == jobs.c.id)
             .where(applications.c.status == "submitted", self._same_role(jobs, job)).limit(1))
        if conn is not None:
            return conn.execute(q).first() is not None or self._intent_blocks(job, conn=conn)
        with self._tx() as c:
            return c.execute(q).first() is not None or self._intent_blocks(job, conn=c)

    def _intent_blocks(self, job: Job, exclude_app: int | None = None, conn: Connection | None = None) -> bool:
        q = select(submit_intents.c.application_id).where(
            submit_intents.c.state.in_(BLOCKING_INTENT), submit_intents.c.application_id != (exclude_app or -1),
            self._same_role(submit_intents, job)).limit(1)
        if conn is not None:
            return conn.execute(q).first() is not None
        return bool(self._all(q))

    # ------------------------------------------------------------ Auto Submit authorizations
    def authorize(self, job_ids: list[str], batch_id: str, source: str) -> int:
        """Record that an Apply click (made while Auto Submit was on) authorized these jobs to be submitted.
        A job authorized again joins the newer batch; a revoked authorization is replaced."""
        now = _iso(utcnow())
        rows = [dict(job_id=j, batch_id=batch_id, source=source, authorized_at=now, revoked_at=None,
                     revoked_reason=None) for j in dict.fromkeys(job_ids)]
        if rows:
            self._exec(self._upsert(submit_authorizations, ("job_id",),
                                    ("batch_id", "source", "authorized_at", "revoked_at", "revoked_reason")), rows)
        return len(rows)

    def authorization(self, job_id: str) -> dict | None:
        """The job's live-submit authorization, or None if it has none (or it was revoked)."""
        rows = self._all(select(submit_authorizations).where(submit_authorizations.c.job_id == job_id,
                                                             submit_authorizations.c.revoked_at.is_(None)))
        return rows[0] if rows else None

    def revoke_authorizations(self, reason: str, job_ids: list[str] | None = None) -> int:
        """Withdraw unused authorizations (Auto Submit turned off). Jobs already submitted keep their record."""
        q = update(submit_authorizations).where(submit_authorizations.c.revoked_at.is_(None))
        if job_ids is not None:
            q = q.where(submit_authorizations.c.job_id.in_(job_ids))
        done = select(jobs.c.id).where(jobs.c.status.in_((JobStatus.SUBMITTED.value,
                                                          JobStatus.SUBMIT_UNCERTAIN.value)))
        q = q.where(submit_authorizations.c.job_id.not_in(done))
        with self._tx() as conn:
            return conn.execute(q.values(revoked_at=_iso(utcnow()), revoked_reason=reason)).rowcount

    def authorized_ids(self, job_ids: list[str]) -> set[str]:
        out: set[str] = set()
        for i in range(0, len(job_ids), 500):
            part = job_ids[i:i + 500]
            out |= {r["job_id"] for r in self._all(select(submit_authorizations.c.job_id).where(
                submit_authorizations.c.job_id.in_(part), submit_authorizations.c.revoked_at.is_(None)))}
        return out

    # ------------------------------------------------------------ cancelling an application (decision 084)
    @staticmethod
    def _lock_job(conn: Connection, job_id: str) -> None:
        """Take the write lock before reading (SQLite: the database's, PostgreSQL: this row's), so a cancel and a
        Submit in different processes are decided one after the other."""
        conn.execute(update(jobs).where(jobs.c.id == job_id).values(status=jobs.c.status))

    @staticmethod
    def _cancelled(conn: Connection, job_id: str) -> bool:
        return conn.execute(select(state.c.key).where(state.c.key == CANCEL + job_id)).first() is not None

    def cancel_requested(self, job_id: str) -> bool:
        return self.get_state(CANCEL + job_id) is not None

    def clear_cancel(self, job_id: str) -> None:
        """The person started this application again themselves (guided session, CLI)."""
        self._exec(delete(state).where(state.c.key == CANCEL + job_id))

    def cancelled_ids(self, how: str | None = None) -> set[str]:
        """Jobs whose application the person cancelled and has not started again. `how`: "one" (that job's own
        Cancel) or "all" (Cancel remaining)."""
        q = select(state.c.key).where(state.c.key.startswith(CANCEL))
        if how is not None:
            q = q.where(state.c.value == how)
        return {r["key"][len(CANCEL):] for r in self._all(q)}

    def _back_from_queue(self, conn: Connection, job_id: str, reason: str) -> bool:
        ok = self._move(conn, job_id, self._status_before_apply(conn, job_id), "user", reason)
        conn.execute(update(jobs).where(jobs.c.id == job_id).values(retry_count=0, next_attempt_at=None))
        return ok

    @staticmethod
    def _status_before_apply(conn: Connection, job_id: str) -> JobStatus:
        T = state_transitions.c
        r = conn.execute(select(T.from_status).where(
            T.job_id == job_id, T.kind == "status", T.to_status == JobStatus.QUEUED_AUTO.value, T.actor == "user",
            T.from_status.in_([s.value for s in BEFORE_APPLY])).order_by(T.id.desc()).limit(1)).first()
        old = JobStatus(r.from_status) if r else JobStatus.QUEUED_REVIEW
        return JobStatus.QUEUED_REVIEW if old == JobStatus.NEW else old

    def status_before_apply(self, job_id: str) -> JobStatus:
        with self._tx() as conn:
            return self._status_before_apply(conn, job_id)

    def cancel_application(self, job_id: str, how: str = "one") -> str:
        """The person changed their mind. Decided in one transaction, against the same lock as `begin_submit`:

        * "cancelled": it was waiting in the queue; it is back where it was before Apply
        * "stopping": it is being filled; the worker stops at its next check and Submit can no longer be clicked
        * "too_late": this attempt already clicked Submit; nothing changes
        * "not_active": there is nothing to cancel
        """
        assert how in {"one", "all"}
        with self._tx() as conn:
            self._lock_job(conn, job_id)
            old, _ = self._status_of(conn, job_id)
            waiting = old in {JobStatus.QUEUED_AUTO, JobStatus.RETRY_SCHEDULED}
            if not waiting and old != JobStatus.APPLYING:
                return "not_active"
            if old == JobStatus.APPLYING and conn.execute(
                    select(submit_intents.c.application_id)
                    .join(applications, applications.c.id == submit_intents.c.application_id)
                    .where(submit_intents.c.job_id == job_id,
                           or_(submit_intents.c.state == "pending", applications.c.status == "running"))).first():
                return "too_late"
            conn.execute(self._upsert(state, ("key",), ("value",)), dict(key=CANCEL + job_id, value=how))
            conn.execute(update(submit_authorizations).where(
                submit_authorizations.c.job_id == job_id, submit_authorizations.c.revoked_at.is_(None))
                .values(revoked_at=_iso(utcnow()), revoked_reason="application cancelled"))
            if waiting:
                self._back_from_queue(conn, job_id, "cancelled by you before it started")
                return "cancelled"
            return "stopping"

    def settle_cancelled(self, job_id: str) -> bool:
        """Take a cancelled job nobody is working on out of the queue. False if it was not cancelled."""
        with self._tx() as conn:
            self._lock_job(conn, job_id)
            old, _ = self._status_of(conn, job_id)
            if old not in {JobStatus.APPLYING, JobStatus.QUEUED_AUTO} or not self._cancelled(conn, job_id):
                return False
            return self._back_from_queue(conn, job_id, "cancelled by you before Submit")

    # ------------------------------------------------------------ idempotent submission
    def begin_submit(self, app: Application, job: Job, may_be_sent: bool = False) -> bool:
        """Atomically record the intent to click Submit. False if this role is already submitted or in doubt, or the
        person cancelled it: once either this or `cancel_application` commits, the other one is refused.
        `may_be_sent`: the person may have pressed Submit themselves, so a cancel must not hide the record."""
        try:
            with self._tx() as conn:
                self._lock_job(conn, job.id)
                if not may_be_sent and self._cancelled(conn, job.id):
                    return False
                if self.already_submitted(job, conn=conn):
                    return False
                conn.execute(submit_intents.insert(), dict(
                    application_id=app.id, job_id=job.id, dedupe_key=job.dedupe_key, apply_url=job.apply_url,
                    state="pending", created_at=_iso(utcnow())))
        except IntegrityError:
            return False  # another process holds an open intent for this job (unique partial index)
        return True

    def resolve_submit(self, app_id: int, state_: str) -> None:
        assert state_ in {"confirmed", "not_submitted", "uncertain"}
        self._exec(update(submit_intents).where(submit_intents.c.application_id == app_id)
                   .values(state=state_, resolved_at=_iso(utcnow())))

    def intent_state(self, app_id: int) -> str | None:
        rows = self._all(select(submit_intents.c.state).where(submit_intents.c.application_id == app_id))
        return rows[0]["state"] if rows else None

    def clear_uncertain(self, job_id: str, submitted: bool) -> None:
        """The user resolved an uncertain submit: it went through, or it did not and may be retried."""
        self._exec(update(submit_intents)
                   .where(submit_intents.c.job_id == job_id, submit_intents.c.state.in_(("pending", "uncertain")))
                   .values(state="confirmed" if submitted else "not_submitted", resolved_at=_iso(utcnow())))

    def claim_job(self, job_id: str, from_statuses: tuple[str, ...] = ("queued_auto",)) -> bool:
        """Atomic queue claim: only one worker can move a job to APPLYING."""
        if self.settle_cancelled(job_id):  # cancelled, then requeued by a restart or a retry: never start it
            return False
        with self._tx() as conn:
            return self._move(conn, job_id, JobStatus.APPLYING, "system", "claimed by worker",
                              where_status=from_statuses)

    def recover_interrupted(self, inflight: set[str] | None = None) -> dict:
        """Restart recovery for work a previous process left half-done.

        * a pending submit intent -> uncertain; its job -> submit_uncertain (never auto-resubmitted)
        * any other job stuck in APPLYING -> back to the queue (Submit was never clicked, so retrying is safe)
        * applications stuck RUNNING -> FAILED (interrupted)
        """
        inflight = inflight or set()
        out = {"uncertain": 0, "requeued": 0, "apps_closed": 0}
        now = _iso(utcnow())
        with self._tx() as conn:
            pend = conn.execute(select(submit_intents.c.application_id, submit_intents.c.job_id)
                                .where(submit_intents.c.state == "pending")).all()
            for r in pend:
                if r.job_id in inflight:
                    continue
                conn.execute(update(submit_intents).where(submit_intents.c.application_id == r.application_id)
                             .values(state="uncertain"))
                conn.execute(update(applications).where(applications.c.id == r.application_id).values(
                    status="uncertain", error="interrupted after Submit was clicked; outcome unknown", finished_at=now))
                old, _ = self._status_of(conn, r.job_id)
                if old == JobStatus.APPLYING:
                    self._move(conn, r.job_id, JobStatus.SUBMIT_UNCERTAIN, "recovery",
                               "process stopped after Submit was clicked")
                elif old is not None and old not in lc.PROTECTED:
                    # Status already moved on but the intent never resolved: still in doubt. Force it, recorded.
                    conn.execute(update(jobs).where(jobs.c.id == r.job_id).values(
                        status=JobStatus.SUBMIT_UNCERTAIN.value, lifecycle=lc.Lifecycle.SUBMITTED.value))
                    self._dirty = True
                    conn.execute(state_transitions.insert(), dict(
                        ts=now, job_id=r.job_id, application_id=r.application_id, kind="status",
                        from_status=old.value, to_status=JobStatus.SUBMIT_UNCERTAIN.value, from_state=None,
                        to_state=lc.Lifecycle.SUBMITTED.value, actor="recovery", reason="unresolved submit intent"))
                out["uncertain"] += 1
            for r in conn.execute(select(jobs.c.id).where(jobs.c.status == JobStatus.APPLYING.value)).all():
                if r.id in inflight:
                    continue
                if self._cancelled(conn, r.id):
                    self._back_from_queue(conn, r.id, "cancelled by you before Submit")
                    continue
                self._move(conn, r.id, JobStatus.QUEUED_AUTO, "recovery", "interrupted before Submit")
                out["requeued"] += 1
            for r in conn.execute(select(applications.c.id, applications.c.job_id)
                                  .where(applications.c.status == "running")).all():
                if r.job_id in inflight:
                    continue
                conn.execute(update(applications).where(applications.c.id == r.id).values(
                    status="failed", error="interrupted (process stopped)", finished_at=now))
                out["apps_closed"] += 1
        return out

    # ------------------------------------------------------------ pending questions
    def add_question(self, pq: PendingQuestion) -> PendingQuestion:
        with self._tx() as conn:
            existing = conn.execute(select(pending_questions.c.id, pending_questions.c.reason).where(
                pending_questions.c.job_id == pq.job_id, pending_questions.c.question == pq.question,
                pending_questions.c.status == "open")).first()
            if existing:
                pq.id = existing.id
                if pq.options or pq.answer is not None or existing.reason == "check":
                    conn.execute(update(pending_questions).where(pending_questions.c.id == existing.id)
                                 .values(options=json.dumps(pq.options), field_type=pq.field_type, answer=pq.answer,
                                         reason=pq.reason, application_id=pq.application_id))
                return pq
            pq.id = conn.execute(pending_questions.insert(), dict(
                job_id=pq.job_id, application_id=pq.application_id, question=pq.question, field_type=pq.field_type,
                options=json.dumps(pq.options), reason=pq.reason, answer=pq.answer, status=pq.status,
                created_at=_iso(pq.created_at))).inserted_primary_key[0]
        return pq

    @staticmethod
    def _row_to_question(r: dict) -> PendingQuestion:
        return PendingQuestion(
            id=r["id"], job_id=r["job_id"], application_id=r["application_id"], question=r["question"],
            field_type=r["field_type"], options=json.loads(r["options"] or "[]"), reason=r["reason"],
            answer=r["answer"], status=r["status"], created_at=_dt(r["created_at"]),
        )

    def list_questions(self, status: str = "open") -> list[PendingQuestion]:
        rows = self._all(select(pending_questions).where(pending_questions.c.status == status)
                         .order_by(pending_questions.c.id))
        return [self._row_to_question(r) for r in rows]

    def answer_question(self, qid: int, answer: str, category: str | None = None, scope: str = "general",
                        reusable: bool = True, context: str = "") -> PendingQuestion | None:
        rows = self._all(select(pending_questions).where(pending_questions.c.id == qid))
        if not rows:
            return None
        question = rows[0]["question"]
        if category is None:
            # Direct CLI answers must use the same scope as the dashboard.
            from .agents.resolver import categorize, scope_for

            job = self.get_job(rows[0]["job_id"])
            category = categorize(question)
            scope = scope_for(category, job.company if job else "", answer, question)
            reusable = scope == "general"
        with self._tx() as conn:
            changed = conn.execute(update(pending_questions).where(pending_questions.c.id == qid,
                                   pending_questions.c.status == "open").values(answer=answer, status="answered"))
            if not changed.rowcount:
                return None
            # Only QuestionResolver.remember may propagate across postings after checking scope and options.
        # Every answer a human gives becomes verified knowledge (reusable where its category allows).
        self.kb_put(question, answer, source="user", category=category, scope=scope, reusable=reusable, context=context)
        rows = self._all(select(pending_questions).where(pending_questions.c.id == qid))
        return self._row_to_question(rows[0]) if rows else None

    def dismiss_questions(self, job_id: str, keep: set[str] | None = None) -> int:
        """Close a job's open questions (e.g. the job turned out to be ineligible), except those in `keep`. An answer
        that was only proposed ("Check this") goes with the question: nobody gave it."""
        q = update(pending_questions).where(pending_questions.c.job_id == job_id, pending_questions.c.status == "open")
        if keep:
            q = q.where(pending_questions.c.question.not_in(list(keep)))
        return self._exec(q.values(status="dismissed", answer=None)).rowcount

    def open_question_count(self, job_id: str) -> int:
        q = select(func.count().label("n")).select_from(pending_questions).where(
            pending_questions.c.job_id == job_id, pending_questions.c.status == "open")
        return self._one(q)["n"]

    # ------------------------------------------------------------ knowledge base (verified answers)
    @staticmethod
    def kb_key(question: str, scope: str = "general") -> str:
        """General answers are keyed by the normalized question; employer-specific ones also by the employer, so
        two companies' arbitration agreements never overwrite each other."""
        k = qkey(question)
        return k if scope == "general" else f"{scope}|{k}"

    SENSITIVE_CATEGORIES = frozenset({"eeo", "work_auth", "clearance", "criminal", "accommodation"})
    # Sources that mean the person stated or confirmed the answer. Only these are reused as memory.
    CONFIRMED_SOURCES = frozenset({"user", "profile"})

    def kb_put(self, question: str, answer: str, source: str = "user", category: str | None = None,
               scope: str = "general", reusable: bool = True, context: str = "", sensitive: bool | None = None,
               enabled: bool = True, expires_at: str | None = None) -> str:
        """Save an answer. A person-confirmed answer (source in CONFIRMED_SOURCES) is verified now; anything else is
        stored unverified, is never used as memory, and never overwrites a confirmed answer. Changing a stored
        answer is a correction: answers generated from the old one are cleared (see clear_generated)."""
        now = _iso(utcnow())
        if sensitive is None:
            sensitive = (category or "") in self.SENSITIVE_CATEGORIES
        key = self.kb_key(question, scope)
        confirmed = source in self.CONFIRMED_SOURCES
        old = self._all(select(kb_answers.c.answer, kb_answers.c.source).where(kb_answers.c.qkey == key))
        if old and not confirmed and old[0]["source"] in self.CONFIRMED_SOURCES:
            return key  # an inference never replaces what the person said
        self._exec(self._upsert(kb_answers, ("qkey",), ("question", "answer", "source", "updated_at", "category",
                                                         "scope", "reusable", "context", "verified_at", "sensitive",
                                                         "enabled", "expires_at")),
                   dict(qkey=key, question=question, answer=answer, source=source,
                        updated_at=now, category=category, scope=scope or "general", reusable=int(reusable),
                        context=context, verified_at=now if confirmed else None, sensitive=int(bool(sensitive)),
                        enabled=int(enabled), expires_at=expires_at))
        if old and old[0]["answer"] != answer:
            self.clear_generated()
        return key

    def kb_set_enabled(self, key: str, enabled: bool) -> int:
        n = self._exec(kb_answers.update().where(kb_answers.c.qkey == key).values(enabled=int(enabled))).rowcount
        if n and not enabled:
            self.clear_generated()
        return n

    def kb_all(self, usable_only: bool = False) -> list[dict]:
        """Every saved answer; with `usable_only`, only person-confirmed ones that are switched on and not expired."""
        rows = self._all(select(kb_answers))
        if not usable_only:
            return rows
        now = _iso(utcnow())
        return [r for r in rows if (r.get("enabled") is None or r.get("enabled"))
                and (r.get("source") or "user") in self.CONFIRMED_SOURCES
                and not (r.get("expires_at") and r["expires_at"] < now)]

    def kb_delete(self, key: str) -> int:
        n = self._exec(kb_answers.delete().where(kb_answers.c.qkey == key)).rowcount
        if n:
            self.clear_generated()
        return n

    # Purposes whose cached output was written from the candidate's facts and saved answers.
    GENERATED_PURPOSES = ("response", "cover_letter", "resolve")

    def clear_generated(self, matching: bool = False) -> dict[str, int]:
        """Forget answers written from facts that just changed: the generated-answer cache, and cached model output
        for writing and field resolution (with `matching`, cached match reviews too). Cheap: they regenerate."""
        purposes = list(self.GENERATED_PURPOSES) + (["matching"] if matching else [])
        with self._tx() as conn:
            answers = conn.execute(answer_cache.delete()).rowcount
            cached = conn.execute(llm_cache.delete().where(llm_cache.c.purpose.in_(purposes))).rowcount
            # AI-written answers still waiting with their application were written from the old facts: reopen them
            # so the writer redoes them, and Needs Attention never shows text that will not be typed.
            waiting = select(jobs.c.id).where(jobs.c.status == JobStatus.NEEDS_INPUT.value)
            reopened = conn.execute(update(pending_questions).where(pending_questions.c.status == "written",
                                                                    pending_questions.c.job_id.in_(waiting))
                                    .values(status="open", answer=None, reason="unknown")).rowcount
        return {"generated_answers_cleared": answers, "llm_cache_cleared": cached, "written_reopened": reopened}

    def kb_get(self, question: str, scope: str = "general") -> str | None:
        rows = self._all(select(kb_answers.c.answer, kb_answers.c.enabled, kb_answers.c.expires_at)
                         .where(kb_answers.c.qkey == self.kb_key(question, scope)))
        if not rows or rows[0].get("enabled") == 0:
            return None
        if rows[0].get("expires_at") and rows[0]["expires_at"] < _iso(utcnow()):
            return None
        return rows[0]["answer"]

    # ------------------------------------------------------------ question resolution log
    def log_questions(self, rows: list[dict]) -> None:
        if not rows:
            return
        now = _iso(utcnow())
        with self._tx() as conn:
            conn.execute(question_log.insert(), [{"ts": now, **r} for r in rows])

    def question_log_rows(self, since: str | None = None) -> list[dict]:
        q = select(question_log)
        if since:
            q = q.where(question_log.c.ts >= since)
        return self._all(q.order_by(question_log.c.id))

    def open_questions_like(self, exclude_id: int) -> list[dict]:
        """Open questions on paused jobs, with their employer: candidates for reusing an answer just given."""
        P, J = pending_questions.c, jobs.c
        return self._all(select(P.id, P.job_id, P.question, P.field_type, P.options, P.reason, J.company)
                         .select_from(pending_questions.join(jobs, J.id == P.job_id))
                         .where(P.status == "open", P.id != exclude_id))

    def answer_questions(self, ids: list[int], answer: str) -> None:
        if ids:
            self._exec(update(pending_questions).where(pending_questions.c.id.in_(ids), pending_questions.c.status == "open")
                       .values(answer=answer, status="answered"))

    # ------------------------------------------------------------ events / usage / state
    def log(self, message: str, agent: str = "system", level: str = "info", job_id: str | None = None,
            data: dict | None = None) -> None:
        with self._tx() as conn:
            conn.execute(events.insert(), dict(ts=_iso(utcnow()), level=level, agent=agent, job_id=job_id,
                                               message=message, data=json.dumps(data or {})))
            self._dirty = True
        _audit.log(_LEVELS.get(level, logging.INFO), message, extra={"agent": agent, "job_id": job_id})

    def events(self, after_id: int = 0, limit: int = 200) -> list[dict]:
        return self._all(select(events).where(events.c.id > after_id).order_by(events.c.id.desc()).limit(limit))

    def record_usage(self, purpose: str, model: str, input_tokens: int, output_tokens: int, cost: float,
                     job_id: str | None = None, session_id: str | None = None, cached: bool = False,
                     **extra: Any) -> int | None:
        """One accounting row. `extra` takes the 0013 columns (provider, tier, cache_read_tokens, ...)."""
        cols = {k: v for k, v in extra.items() if k in llm_usage.c and v is not None}
        if cached and "status" not in cols:
            cols["status"] = "cached"
        r = self._exec(llm_usage.insert(), dict(
            ts=_iso(utcnow()), purpose=purpose, model=model, input_tokens=input_tokens, output_tokens=output_tokens,
            cost_usd=cost, job_id=job_id, session_id=session_id, cached=int(cached), **cols))
        try:
            return int(r.inserted_primary_key[0])
        except (AttributeError, IndexError, TypeError):
            return None

    def mark_usage(self, row_id: int | None, validated: bool | None = None, status: str | None = None) -> None:
        if row_id is None:
            return
        vals: dict[str, Any] = {}
        if validated is not None:
            vals["validated"] = int(validated)
        if status is not None:
            vals["status"] = status
        if vals:
            self._exec(update(llm_usage).where(llm_usage.c.id == row_id).values(**vals))

    # ------------------------------------------------------------ spending limits (inference/budget.py)
    def cost_since(self, since: datetime, purpose: str | None = None) -> float:
        q = select(func.coalesce(func.sum(llm_usage.c.cost_usd), 0).label("c")).where(llm_usage.c.ts >= _iso(since))
        if purpose is not None:
            q = q.where(llm_usage.c.purpose == purpose)
        return float(self._one(q)["c"])

    def job_spend(self, job_id: str) -> dict:
        """AI spend on one application: USD, paid steps (calls that reached a model) and frontier-tier calls."""
        u = llm_usage.c
        from .inference.router import POLICIES

        app = [p for p, pol in POLICIES.items() if pol.application]
        paid = func.coalesce(u.cached, 0) == 0
        r = self._one(select(
            func.coalesce(func.sum(u.cost_usd), 0).label("usd"),
            func.coalesce(func.sum(case((paid, 1), else_=0)), 0).label("calls"),
            func.coalesce(func.sum(case((and_(paid, u.tier >= 3), 1), else_=0)), 0).label("frontier"),
        ).where(u.job_id == job_id, u.purpose.in_(app)))
        return {"usd": float(r["usd"]), "calls": int(r["calls"]), "frontier": int(r["frontier"])}

    def frontier_today(self) -> int:
        start = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
        u = llm_usage.c
        return int(self._one(select(func.count().label("n")).where(
            u.ts >= _iso(start), u.tier >= 3, func.coalesce(u.cached, 0) == 0))["n"])

    def validation_stats(self, days: int = 14) -> dict[str, dict[str, tuple[int, int]]]:
        """{purpose: {model: (validated calls, passed)}} over recent days: the router's record of past performance."""
        u = llm_usage.c
        since = _iso(utcnow() - timedelta(days=days))
        rows = self._all(select(u.purpose, u.model, func.count().label("n"),
                                func.coalesce(func.sum(u.validated), 0).label("ok"))
                         .where(u.ts >= since, u.validated.is_not(None)).group_by(u.purpose, u.model))
        out: dict[str, dict[str, tuple[int, int]]] = {}
        for r in rows:
            out.setdefault(r["purpose"], {})[r["model"]] = (int(r["n"]), int(r["ok"]))
        return out

    def count_op(self, purpose: str, tier: int, n: int = 1) -> None:
        """Count a routine operation and the tier that settled it (0 = deterministic, no model)."""
        day = utcnow().strftime("%Y-%m-%d")
        with self._tx() as conn:
            done = conn.execute(update(op_counts).where(op_counts.c.day == day, op_counts.c.purpose == purpose,
                                                        op_counts.c.tier == tier)
                                .values(n=op_counts.c.n + n)).rowcount
            if not done:
                conn.execute(op_counts.insert(), dict(day=day, purpose=purpose, tier=tier, n=n))

    def op_tiers(self, since_day: str | None = None) -> dict[str, dict[int, int]]:
        q = select(op_counts.c.purpose, op_counts.c.tier, func.sum(op_counts.c.n).label("n"))
        if since_day:
            q = q.where(op_counts.c.day >= since_day)
        out: dict[str, dict[int, int]] = {}
        for r in self._all(q.group_by(op_counts.c.purpose, op_counts.c.tier)):
            out.setdefault(r["purpose"], {})[int(r["tier"])] = int(r["n"])
        return out

    # ------------------------------------------------------------ form plans and public research (0013)
    def form_plan_get(self, key: str) -> str | None:
        with self._tx() as conn:
            r = conn.execute(select(form_plans.c.plan).where(form_plans.c.key == key)).first()
            if r is None:
                return None
            conn.execute(update(form_plans).where(form_plans.c.key == key).values(hits=form_plans.c.hits + 1))
            return r.plan

    def form_plan_put(self, key: str, host: str, plan: str, model: str) -> None:
        self._exec(self._upsert(form_plans, ("key",), ("host", "plan", "model", "created_at", "hits")),
                   dict(key=key, host=host, plan=plan, model=model, created_at=_iso(utcnow()), hits=0))

    def research_get(self, key: str) -> str | None:
        r = self._all(select(research_cache.c.body, research_cache.c.expires_at).where(research_cache.c.key == key))
        if not r or (r[0]["expires_at"] and r[0]["expires_at"] < _iso(utcnow())):
            return None
        return r[0]["body"]

    def research_put(self, key: str, company: str, kind: str, body: str, days: int = 30) -> None:
        now = utcnow()
        self._exec(self._upsert(research_cache, ("key",), ("company", "kind", "body", "created_at", "expires_at")),
                   dict(key=key, company=company, kind=kind, body=body, created_at=_iso(now),
                        expires_at=_iso(now + timedelta(days=days))))

    # ------------------------------------------------------------ embedding cache
    def emb_get_many(self, keys: list[str]) -> dict:
        import numpy as np

        out = {}
        for i in range(0, len(keys), 500):
            part = keys[i:i + 500]
            for r in self._all(select(embeddings.c.key, embeddings.c.vec).where(embeddings.c.key.in_(part))):
                out[r["key"]] = np.frombuffer(bytes(r["vec"]), dtype=np.float32)
        return out

    def emb_put_many(self, model: str, vecs: dict) -> None:
        if not vecs:
            return
        now = _iso(utcnow())
        rows = [dict(key=k, model=model, dim=len(v), vec=v.astype("float32").tobytes(), created_at=now)
                for k, v in vecs.items()]
        with self._tx() as conn:
            conn.execute(self._upsert(embeddings, ("key",), ("model", "dim", "vec", "created_at")), rows)

    # ------------------------------------------------------------ generated-answer cache
    def answers_in_scope(self, scope: str) -> list[dict]:
        return self._all(select(answer_cache.c.id, answer_cache.c.question, answer_cache.c.answer)
                         .where(answer_cache.c.scope == scope))

    def answer_cache_put(self, scope: str, question: str, answer: str, model: str = "") -> None:
        self._exec(answer_cache.insert(), dict(scope=scope, question=question, answer=answer, model=model,
                                               created_at=_iso(utcnow()), uses=0))

    def answer_cache_used(self, row_id: int) -> None:
        self._exec(update(answer_cache).where(answer_cache.c.id == row_id).values(uses=answer_cache.c.uses + 1))

    # ------------------------------------------------------------ LLM response cache
    def cache_get(self, key: str) -> str | None:
        with self._tx() as conn:
            r = conn.execute(select(llm_cache.c.output).where(llm_cache.c.key == key)).first()
            if r is None:
                return None
            conn.execute(update(llm_cache).where(llm_cache.c.key == key).values(hits=llm_cache.c.hits + 1))
            return r.output

    def cache_put(self, key: str, purpose: str, model: str, output: str) -> None:
        self._exec(self._upsert(llm_cache, ("key",), ("purpose", "model", "output", "created_at", "hits")),
                   dict(key=key, purpose=purpose, model=model, output=output, created_at=_iso(utcnow()), hits=0))

    def usage_summary(self) -> dict:
        start = utcnow().replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
        u = llm_usage.c
        z = lambda col: func.coalesce(func.sum(col), 0)  # noqa: E731
        today = self._one(select(z(u.cost_usd).label("c"), z(u.input_tokens).label("i"),
                                 z(u.output_tokens).label("o"), func.count().label("n")).where(u.ts >= start))
        total = self._one(select(z(u.cost_usd).label("c"), func.count().label("n")))
        by_purpose = self._all(select(u.purpose, func.count().label("n"), func.sum(u.cost_usd).label("c"),
                                      func.sum(u.cached).label("h")).group_by(u.purpose))
        by_model = self._all(select(u.model, func.count().label("n"), func.sum(u.input_tokens).label("i"),
                                    func.sum(u.output_tokens).label("o"), func.sum(u.cost_usd).label("c"))
                             .where(func.coalesce(u.cached, 0) == 0).group_by(u.model))
        hits = self._one(select(func.count().label("n"), z(u.cached).label("h")))
        submitted = self._one(select(func.count().label("n")).select_from(applications)
                              .where(applications.c.status == "submitted"))["n"]
        app_cost = self._one(select(z(u.cost_usd).label("c")).select_from(
            llm_usage.join(applications, applications.c.job_id == u.job_id))
            .where(applications.c.status == "submitted"))["c"]
        f = float
        return {
            "today_usd": round(f(today["c"]), 4), "today_calls": today["n"], "today_input_tokens": int(today["i"]),
            "today_output_tokens": int(today["o"]), "total_usd": round(f(total["c"]), 4), "total_calls": total["n"],
            "by_purpose": {r["purpose"]: {"calls": r["n"], "usd": round(f(r["c"] or 0), 6), "cache_hits": int(r["h"] or 0)}
                           for r in by_purpose},
            "by_model": {r["model"]: {"calls": r["n"], "input_tokens": int(r["i"] or 0),
                                      "output_tokens": int(r["o"] or 0), "usd": round(f(r["c"] or 0), 6)}
                         for r in by_model},
            "cache_hit_rate": round(int(hits["h"]) / hits["n"], 3) if hits["n"] else 0.0,
            "submitted_applications": submitted,
            "usd_per_submitted_application": round(f(total["c"]) / submitted, 4) if submitted else None,
            "llm_usd_on_submitted_jobs": round(f(app_cost), 4),
        }

    def usage_by_session(self, session_id: str) -> dict:
        u = llm_usage.c
        r = self._one(select(func.count().label("n"), func.coalesce(func.sum(u.cost_usd), 0).label("c"),
                             func.coalesce(func.sum(u.input_tokens), 0).label("i"),
                             func.coalesce(func.sum(u.output_tokens), 0).label("o")).where(u.session_id == session_id))
        return {"calls": r["n"], "usd": round(float(r["c"]), 4), "input_tokens": int(r["i"]), "output_tokens": int(r["o"])}

    def cost_today(self, purpose: str | None = None, exclude: tuple[str, ...] = ()) -> float:
        """Spend since UTC midnight; only one purpose's, or all but some (recruiter research has its own allowance)."""
        start = utcnow().replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
        q = select(func.coalesce(func.sum(llm_usage.c.cost_usd), 0).label("c")).where(llm_usage.c.ts >= start)
        if purpose is not None:
            q = q.where(llm_usage.c.purpose == purpose)
        if exclude:
            q = q.where(llm_usage.c.purpose.not_in(exclude))
        return float(self._one(q)["c"])

    def get_state(self, key: str, default: str | None = None) -> str | None:
        rows = self._all(select(state.c.value).where(state.c.key == key))
        return rows[0]["value"] if rows else default

    def set_state(self, key: str, value: str) -> None:
        self._exec(self._upsert(state, ("key",), ("value",)), dict(key=key, value=value))

    def stale_jobs(self, source: str, seen_ids: set[str], older_than: timedelta = timedelta(hours=1)) -> list[Job]:
        cutoff = (datetime.now(timezone.utc) - older_than).isoformat()
        rows = self._all(select(jobs).where(jobs.c.source == source, jobs.c.last_seen_at < cutoff))
        return [self._row_to_job(r) for r in rows if r["id"] not in seen_ids]


__all__ = ["BLOCKING_INTENT", "Database", "database_url", "migrate", "qkey"]
