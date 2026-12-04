"""SQLite persistence. One file, thread-safe, JSON columns for flexible fields."""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

from .models import (
    AppStatus,
    Application,
    Job,
    JobStatus,
    PendingQuestion,
    make_dedupe_key,
    utcnow,
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY,
  source TEXT, external_id TEXT, company TEXT, title TEXT, location TEXT,
  remote INTEGER, description TEXT, url TEXT, apply_url TEXT,
  posted_at TEXT, deadline TEXT, discovered_at TEXT, last_seen_at TEXT,
  ats TEXT, status TEXT, score REAL, score_breakdown TEXT, explanation TEXT,
  flags TEXT, dedupe_key TEXT, duplicate_of TEXT
);
CREATE INDEX IF NOT EXISTS ix_jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS ix_jobs_dedupe ON jobs(dedupe_key);
CREATE INDEX IF NOT EXISTS ix_jobs_apply ON jobs(apply_url);

CREATE TABLE IF NOT EXISTS applications (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  job_id TEXT, status TEXT, started_at TEXT, finished_at TEXT, attempt INTEGER,
  ats TEXT, confirmation TEXT, receipt_path TEXT, screenshots TEXT,
  answers TEXT, error TEXT, dry_run INTEGER
);
CREATE INDEX IF NOT EXISTS ix_apps_job ON applications(job_id);

CREATE TABLE IF NOT EXISTS pending_questions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  job_id TEXT, application_id INTEGER, question TEXT, field_type TEXT,
  options TEXT, reason TEXT, answer TEXT, status TEXT, created_at TEXT
);

CREATE TABLE IF NOT EXISTS kb_answers (
  qkey TEXT PRIMARY KEY, question TEXT, answer TEXT, source TEXT, updated_at TEXT
);

CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT, level TEXT, agent TEXT, job_id TEXT, message TEXT, data TEXT
);

CREATE TABLE IF NOT EXISTS llm_usage (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT, purpose TEXT, model TEXT, input_tokens INTEGER, output_tokens INTEGER, cost_usd REAL
);

CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS embeddings (
  key TEXT PRIMARY KEY, model TEXT, dim INTEGER, vec BLOB, created_at TEXT
);

CREATE TABLE IF NOT EXISTS answer_cache (
  id INTEGER PRIMARY KEY AUTOINCREMENT, scope TEXT, question TEXT, answer TEXT, model TEXT, created_at TEXT,
  uses INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_answer_scope ON answer_cache(scope);

CREATE TABLE IF NOT EXISTS llm_cache (
  key TEXT PRIMARY KEY, purpose TEXT, model TEXT, output TEXT, created_at TEXT, hits INTEGER DEFAULT 0
);

-- Write-ahead record of every live Submit click. A 'pending' row that outlives its process means the
-- outcome is unknown: the job becomes submit_uncertain and is never resubmitted automatically.
CREATE TABLE IF NOT EXISTS submit_intents (
  application_id INTEGER PRIMARY KEY, job_id TEXT NOT NULL, dedupe_key TEXT, apply_url TEXT,
  state TEXT NOT NULL, created_at TEXT, resolved_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_intent_open ON submit_intents(job_id) WHERE state IN ('pending','uncertain');
CREATE INDEX IF NOT EXISTS ix_intent_key ON submit_intents(dedupe_key);
"""

BLOCKING_INTENT = ("pending", "uncertain", "confirmed")


def _iso(d: datetime | None) -> str | None:
    return d.isoformat() if d else None


def _dt(s: str | None) -> datetime | None:
    return datetime.fromisoformat(s) if s else None


def qkey(question: str) -> str:
    import re

    q = re.sub(r"[^a-z0-9 ]", " ", question.lower())
    q = re.sub(r"\b(please|your|you|the|a|an|do|are|is|of|for|in|to)\b", " ", q)
    return " ".join(q.split())[:200]


class Database:
    def __init__(self, path: str | Path):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(SCHEMA)
        self._add_columns("llm_usage", {"job_id": "TEXT", "session_id": "TEXT", "cached": "INTEGER DEFAULT 0"})
        self._conn.commit()

    def _add_columns(self, table: str, cols: dict[str, str]) -> None:
        have = {r[1] for r in self._conn.execute(f"PRAGMA table_info({table})")}
        for name, decl in cols.items():
            if name not in have:
                self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")

    # ------------------------------------------------------------ helpers
    def _exec(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self._conn.execute(sql, tuple(params))
            self._conn.commit()
            return cur

    def _all(self, sql: str, params: Iterable[Any] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return list(self._conn.execute(sql, tuple(params)).fetchall())

    # ------------------------------------------------------------ jobs
    @staticmethod
    def _row_to_job(r: sqlite3.Row) -> Job:
        return Job(
            id=r["id"], source=r["source"], external_id=r["external_id"] or "",
            company=r["company"], title=r["title"], location=r["location"] or "",
            remote=bool(r["remote"]), description=r["description"] or "", url=r["url"] or "",
            apply_url=r["apply_url"] or "", posted_at=_dt(r["posted_at"]), deadline=_dt(r["deadline"]),
            discovered_at=_dt(r["discovered_at"]), last_seen_at=_dt(r["last_seen_at"]),
            ats=r["ats"] or "unknown", status=JobStatus(r["status"]), score=r["score"],
            score_breakdown=json.loads(r["score_breakdown"] or "{}"), explanation=r["explanation"] or "",
            flags=json.loads(r["flags"] or "[]"), dedupe_key=r["dedupe_key"], duplicate_of=r["duplicate_of"],
        )

    def save_job(self, j: Job) -> None:
        self._exec(
            """INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET
              company=excluded.company, title=excluded.title, location=excluded.location,
              remote=excluded.remote, description=excluded.description, url=excluded.url,
              apply_url=excluded.apply_url, posted_at=excluded.posted_at, deadline=excluded.deadline,
              last_seen_at=excluded.last_seen_at, ats=excluded.ats, status=excluded.status,
              score=excluded.score, score_breakdown=excluded.score_breakdown,
              explanation=excluded.explanation, flags=excluded.flags,
              dedupe_key=excluded.dedupe_key, duplicate_of=excluded.duplicate_of""",
            (
                j.id, j.source, j.external_id, j.company, j.title, j.location, int(j.remote),
                j.description, j.url, j.apply_url, _iso(j.posted_at), _iso(j.deadline),
                _iso(j.discovered_at), _iso(j.last_seen_at), j.ats, j.status.value, j.score,
                json.dumps(j.score_breakdown), j.explanation, json.dumps(j.flags), j.dedupe_key,
                j.duplicate_of,
            ),
        )

    def get_job(self, job_id: str) -> Job | None:
        rows = self._all("SELECT * FROM jobs WHERE id=?", (job_id,))
        return self._row_to_job(rows[0]) if rows else None

    def find_duplicate(self, job: Job) -> Job | None:
        """Same role from another source/URL: matching dedupe key or apply URL."""
        key = job.dedupe_key or make_dedupe_key(job.company, job.title, job.location)
        rows = self._all(
            "SELECT * FROM jobs WHERE id != ? AND duplicate_of IS NULL AND (dedupe_key=? OR (apply_url != '' AND apply_url=?))",
            (job.id, key, job.apply_url),
        )
        return self._row_to_job(rows[0]) if rows else None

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
        where, params = [], []
        if status:
            sts = [status] if isinstance(status, str) else status
            where.append(f"status IN ({','.join('?' * len(sts))})")
            params += sts
        if company:
            where.append("lower(company) LIKE ?")
            params.append(f"%{company.lower()}%")
        if q:
            where.append("(lower(title) LIKE ? OR lower(company) LIKE ? OR lower(location) LIKE ?)")
            params += [f"%{q.lower()}%"] * 3
        if min_score is not None:
            where.append("score >= ?")
            params.append(min_score)
        if since:
            where.append("discovered_at >= ?")
            params.append(since.isoformat())
        if source:
            where.append("source = ?")
            params.append(source)
        sql = "SELECT * FROM jobs"
        if where:
            sql += " WHERE " + " AND ".join(where)
        allowed = {"score DESC", "discovered_at DESC", "posted_at DESC", "company ASC"}
        sql += f" ORDER BY {order if order in allowed else 'score DESC'} LIMIT ?"
        params.append(limit)
        return [self._row_to_job(r) for r in self._all(sql, params)]

    def set_job_status(self, job_id: str, status: JobStatus) -> None:
        self._exec("UPDATE jobs SET status=? WHERE id=?", (status.value, job_id))

    def job_count(self) -> int:
        return self._all("SELECT COUNT(*) n FROM jobs")[0]["n"]

    def job_counts(self) -> dict[str, int]:
        return {r["status"]: r["n"] for r in self._all("SELECT status, COUNT(*) n FROM jobs GROUP BY status")}

    def seen_ids_for_source(self, source: str) -> set[str]:
        return {r["id"] for r in self._all("SELECT id FROM jobs WHERE source=?", (source,))}

    # ------------------------------------------------------------ applications
    @staticmethod
    def _row_to_app(r: sqlite3.Row) -> Application:
        return Application(
            id=r["id"], job_id=r["job_id"], status=AppStatus(r["status"]), started_at=_dt(r["started_at"]),
            finished_at=_dt(r["finished_at"]), attempt=r["attempt"], ats=r["ats"], confirmation=r["confirmation"],
            receipt_path=r["receipt_path"], screenshots=json.loads(r["screenshots"] or "[]"),
            answers=json.loads(r["answers"] or "{}"), error=r["error"], dry_run=bool(r["dry_run"]),
        )

    def save_application(self, a: Application) -> Application:
        vals = (
            a.job_id, a.status.value, _iso(a.started_at), _iso(a.finished_at), a.attempt, a.ats,
            a.confirmation, a.receipt_path, json.dumps(a.screenshots), json.dumps(a.answers), a.error,
            int(a.dry_run),
        )
        if a.id is None:
            cur = self._exec(
                "INSERT INTO applications (job_id,status,started_at,finished_at,attempt,ats,confirmation,"
                "receipt_path,screenshots,answers,error,dry_run) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                vals,
            )
            a.id = cur.lastrowid
        else:
            self._exec(
                "UPDATE applications SET job_id=?,status=?,started_at=?,finished_at=?,attempt=?,ats=?,"
                "confirmation=?,receipt_path=?,screenshots=?,answers=?,error=?,dry_run=? WHERE id=?",
                (*vals, a.id),
            )
        return a

    def list_applications(self, job_id: str | None = None, limit: int = 500) -> list[Application]:
        if job_id:
            rows = self._all("SELECT * FROM applications WHERE job_id=? ORDER BY id DESC", (job_id,))
        else:
            rows = self._all("SELECT * FROM applications ORDER BY id DESC LIMIT ?", (limit,))
        return [self._row_to_app(r) for r in rows]

    def submitted_today(self) -> int:
        start = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
        rows = self._all(
            "SELECT COUNT(*) n FROM applications WHERE status='submitted' AND finished_at >= ?",
            (start.isoformat(),),
        )
        return rows[0]["n"]

    def already_submitted(self, job: Job) -> bool:
        """True if this role (or a duplicate of it) has a submitted application or an open/uncertain submit."""
        rows = self._all(
            """SELECT 1 FROM applications a JOIN jobs j ON a.job_id=j.id
               WHERE a.status='submitted' AND (j.id=? OR j.dedupe_key=? OR (j.apply_url!='' AND j.apply_url=?))
               LIMIT 1""",
            (job.id, job.dedupe_key, job.apply_url),
        )
        return bool(rows) or self._intent_blocks(job)

    def _intent_blocks(self, job: Job, exclude_app: int | None = None) -> bool:
        rows = self._all(
            f"""SELECT 1 FROM submit_intents WHERE state IN ({",".join("?" * len(BLOCKING_INTENT))})
                AND application_id != ? AND (job_id=? OR dedupe_key=? OR (apply_url!='' AND apply_url=?)) LIMIT 1""",
            (*BLOCKING_INTENT, exclude_app or -1, job.id, job.dedupe_key, job.apply_url),
        )
        return bool(rows)

    # ------------------------------------------------------------ idempotent submission
    def begin_submit(self, app: Application, job: Job) -> bool:
        """Atomically record the intent to click Submit. False if this role is already submitted or in doubt."""
        with self._lock:
            if self.already_submitted(job):
                return False
            try:
                self._conn.execute(
                    "INSERT INTO submit_intents VALUES (?,?,?,?,?,?,NULL)",
                    (app.id, job.id, job.dedupe_key, job.apply_url, "pending", utcnow().isoformat()))
                self._conn.commit()
            except sqlite3.IntegrityError:
                self._conn.rollback()
                return False
            return True

    def resolve_submit(self, app_id: int, state: str) -> None:
        assert state in {"confirmed", "not_submitted", "uncertain"}
        self._exec("UPDATE submit_intents SET state=?, resolved_at=? WHERE application_id=?",
                   (state, utcnow().isoformat(), app_id))

    def intent_state(self, app_id: int) -> str | None:
        rows = self._all("SELECT state FROM submit_intents WHERE application_id=?", (app_id,))
        return rows[0]["state"] if rows else None

    def clear_uncertain(self, job_id: str, submitted: bool) -> None:
        """The user resolved an uncertain submit: it went through, or it did not and may be retried."""
        self._exec("UPDATE submit_intents SET state=?, resolved_at=? WHERE job_id=? AND state IN ('pending','uncertain')",
                   ("confirmed" if submitted else "not_submitted", utcnow().isoformat(), job_id))

    def claim_job(self, job_id: str, from_statuses: tuple[str, ...] = ("queued_auto",)) -> bool:
        """Atomic queue claim: only one worker can move a job to APPLYING."""
        cur = self._exec(f"UPDATE jobs SET status='applying' WHERE id=? AND status IN ({','.join('?' * len(from_statuses))})",
                         (job_id, *from_statuses))
        return cur.rowcount == 1

    def recover_interrupted(self, inflight: set[str] | None = None) -> dict:
        """Restart recovery for work a previous process left half-done.

        * a pending submit intent -> uncertain; its job -> submit_uncertain (never auto-resubmitted)
        * any other job stuck in APPLYING -> back to the queue (Submit was never clicked, so retrying is safe)
        * applications stuck RUNNING -> FAILED (interrupted)
        """
        inflight = inflight or set()
        out = {"uncertain": 0, "requeued": 0, "apps_closed": 0}
        with self._lock:
            for r in self._conn.execute("SELECT application_id, job_id FROM submit_intents WHERE state='pending'").fetchall():
                if r["job_id"] in inflight:
                    continue
                self._conn.execute("UPDATE submit_intents SET state='uncertain' WHERE application_id=?", (r["application_id"],))
                self._conn.execute("UPDATE applications SET status='uncertain', error=?, finished_at=? WHERE id=?",
                                   ("interrupted after Submit was clicked; outcome unknown", utcnow().isoformat(),
                                    r["application_id"]))
                self._conn.execute("UPDATE jobs SET status='submit_uncertain' WHERE id=?", (r["job_id"],))
                out["uncertain"] += 1
            for r in self._conn.execute("SELECT id FROM jobs WHERE status='applying'").fetchall():
                if r["id"] in inflight:
                    continue
                self._conn.execute("UPDATE jobs SET status='queued_auto' WHERE id=?", (r["id"],))
                out["requeued"] += 1
            rows = self._conn.execute("SELECT id, job_id FROM applications WHERE status='running'").fetchall()
            for r in rows:
                if r["job_id"] in inflight:
                    continue
                self._conn.execute("UPDATE applications SET status='failed', error='interrupted (process stopped)', "
                                   "finished_at=? WHERE id=?", (utcnow().isoformat(), r["id"]))
                out["apps_closed"] += 1
            self._conn.commit()
        return out

    # ------------------------------------------------------------ pending questions
    def add_question(self, pq: PendingQuestion) -> PendingQuestion:
        existing = self._all(
            "SELECT id FROM pending_questions WHERE job_id=? AND question=? AND status='open'",
            (pq.job_id, pq.question),
        )
        if existing:
            pq.id = existing[0]["id"]
            return pq
        cur = self._exec(
            "INSERT INTO pending_questions (job_id,application_id,question,field_type,options,reason,answer,status,created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (pq.job_id, pq.application_id, pq.question, pq.field_type, json.dumps(pq.options), pq.reason,
             pq.answer, pq.status, _iso(pq.created_at)),
        )
        pq.id = cur.lastrowid
        return pq

    def list_questions(self, status: str = "open") -> list[PendingQuestion]:
        rows = self._all("SELECT * FROM pending_questions WHERE status=? ORDER BY id", (status,))
        return [
            PendingQuestion(
                id=r["id"], job_id=r["job_id"], application_id=r["application_id"], question=r["question"],
                field_type=r["field_type"], options=json.loads(r["options"] or "[]"), reason=r["reason"],
                answer=r["answer"], status=r["status"], created_at=_dt(r["created_at"]),
            )
            for r in rows
        ]

    def answer_question(self, qid: int, answer: str) -> PendingQuestion | None:
        rows = self._all("SELECT * FROM pending_questions WHERE id=?", (qid,))
        if not rows:
            return None
        r = rows[0]
        self._exec("UPDATE pending_questions SET answer=?, status='answered' WHERE id=?", (answer, qid))
        # Every answer a human gives becomes reusable knowledge.
        self.kb_put(r["question"], answer, source="user")
        # Same question open on other jobs? answer them too.
        self._exec(
            "UPDATE pending_questions SET answer=?, status='answered' WHERE status='open' AND question=?",
            (answer, r["question"]),
        )
        return next((q for q in self.list_questions("answered") if q.id == qid), None)

    def dismiss_questions(self, job_id: str) -> int:
        """Close a job's open questions (e.g. the job turned out to be ineligible)."""
        return self._exec("UPDATE pending_questions SET status='dismissed' WHERE job_id=? AND status='open'",
                          (job_id,)).rowcount

    def open_question_count(self, job_id: str) -> int:
        return self._all(
            "SELECT COUNT(*) n FROM pending_questions WHERE job_id=? AND status='open'", (job_id,)
        )[0]["n"]

    # ------------------------------------------------------------ knowledge base
    def kb_put(self, question: str, answer: str, source: str = "user") -> None:
        self._exec(
            "INSERT INTO kb_answers VALUES (?,?,?,?,?) ON CONFLICT(qkey) DO UPDATE SET "
            "answer=excluded.answer, source=excluded.source, updated_at=excluded.updated_at",
            (qkey(question), question, answer, source, _iso(utcnow())),
        )

    def kb_all(self) -> list[dict]:
        return [dict(r) for r in self._all("SELECT * FROM kb_answers")]

    def kb_get(self, question: str) -> str | None:
        rows = self._all("SELECT answer FROM kb_answers WHERE qkey=?", (qkey(question),))
        return rows[0]["answer"] if rows else None

    # ------------------------------------------------------------ events / usage / state
    def log(self, message: str, agent: str = "system", level: str = "info", job_id: str | None = None,
            data: dict | None = None) -> None:
        self._exec(
            "INSERT INTO events (ts,level,agent,job_id,message,data) VALUES (?,?,?,?,?,?)",
            (_iso(utcnow()), level, agent, job_id, message, json.dumps(data or {})),
        )

    def events(self, after_id: int = 0, limit: int = 200) -> list[dict]:
        rows = self._all("SELECT * FROM events WHERE id > ? ORDER BY id DESC LIMIT ?", (after_id, limit))
        return [dict(r) for r in rows]

    def record_usage(self, purpose: str, model: str, input_tokens: int, output_tokens: int, cost: float,
                     job_id: str | None = None, session_id: str | None = None, cached: bool = False) -> None:
        self._exec(
            "INSERT INTO llm_usage (ts,purpose,model,input_tokens,output_tokens,cost_usd,job_id,session_id,cached)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (_iso(utcnow()), purpose, model, input_tokens, output_tokens, cost, job_id, session_id, int(cached)),
        )

    # ------------------------------------------------------------ embedding cache
    def emb_get_many(self, keys: list[str]) -> dict:
        import numpy as np

        out = {}
        for i in range(0, len(keys), 500):
            part = keys[i:i + 500]
            for r in self._all(f"SELECT key, vec FROM embeddings WHERE key IN ({','.join('?' * len(part))})", part):
                out[r["key"]] = np.frombuffer(r["vec"], dtype=np.float32)
        return out

    def emb_put_many(self, model: str, vecs: dict) -> None:
        now = _iso(utcnow())
        with self._lock:
            self._conn.executemany("INSERT OR REPLACE INTO embeddings VALUES (?,?,?,?,?)",
                                   [(k, model, len(v), v.astype("float32").tobytes(), now) for k, v in vecs.items()])
            self._conn.commit()

    # ------------------------------------------------------------ generated-answer cache
    def answers_in_scope(self, scope: str) -> list[sqlite3.Row]:
        return self._all("SELECT id, question, answer FROM answer_cache WHERE scope=?", (scope,))

    def answer_cache_put(self, scope: str, question: str, answer: str, model: str = "") -> None:
        self._exec("INSERT INTO answer_cache (scope,question,answer,model,created_at) VALUES (?,?,?,?,?)",
                   (scope, question, answer, model, _iso(utcnow())))

    def answer_cache_used(self, row_id: int) -> None:
        self._exec("UPDATE answer_cache SET uses=uses+1 WHERE id=?", (row_id,))

    # ------------------------------------------------------------ LLM response cache
    def cache_get(self, key: str) -> str | None:
        rows = self._all("SELECT output FROM llm_cache WHERE key=?", (key,))
        if not rows:
            return None
        self._exec("UPDATE llm_cache SET hits=hits+1 WHERE key=?", (key,))
        return rows[0]["output"]

    def cache_put(self, key: str, purpose: str, model: str, output: str) -> None:
        self._exec("INSERT OR REPLACE INTO llm_cache (key,purpose,model,output,created_at,hits) VALUES (?,?,?,?,?,0)",
                   (key, purpose, model, output, _iso(utcnow())))

    def usage_summary(self) -> dict:
        start = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
        today = self._all(
            "SELECT COALESCE(SUM(cost_usd),0) c, COALESCE(SUM(input_tokens),0) i, COALESCE(SUM(output_tokens),0) o,"
            " COUNT(*) n FROM llm_usage WHERE ts >= ?", (start.isoformat(),))[0]
        total = self._all(
            "SELECT COALESCE(SUM(cost_usd),0) c, COUNT(*) n FROM llm_usage")[0]
        by_purpose = self._all("SELECT purpose, COUNT(*) n, SUM(cost_usd) c, SUM(cached) h FROM llm_usage GROUP BY purpose")
        by_model = self._all("SELECT model, COUNT(*) n, SUM(input_tokens) i, SUM(output_tokens) o, SUM(cost_usd) c "
                             "FROM llm_usage WHERE COALESCE(cached,0)=0 GROUP BY model")
        hits = self._all("SELECT COUNT(*) n, COALESCE(SUM(cached),0) h FROM llm_usage")[0]
        submitted = self._all("SELECT COUNT(*) n FROM applications WHERE status='submitted'")[0]["n"]
        app_cost = self._all("SELECT COALESCE(SUM(u.cost_usd),0) c FROM llm_usage u JOIN applications a "
                             "ON a.job_id=u.job_id WHERE a.status='submitted'")[0]["c"]
        return {
            "today_usd": round(today["c"], 4), "today_calls": today["n"], "today_input_tokens": today["i"],
            "today_output_tokens": today["o"], "total_usd": round(total["c"], 4), "total_calls": total["n"],
            "by_purpose": {r["purpose"]: {"calls": r["n"], "usd": round(r["c"] or 0, 6), "cache_hits": r["h"] or 0}
                           for r in by_purpose},
            "by_model": {r["model"]: {"calls": r["n"], "input_tokens": r["i"], "output_tokens": r["o"],
                                      "usd": round(r["c"] or 0, 6)} for r in by_model},
            "cache_hit_rate": round(hits["h"] / hits["n"], 3) if hits["n"] else 0.0,
            "submitted_applications": submitted,
            "usd_per_submitted_application": round(total["c"] / submitted, 4) if submitted else None,
            "llm_usd_on_submitted_jobs": round(app_cost, 4),
        }

    def usage_by_session(self, session_id: str) -> dict:
        r = self._all("SELECT COUNT(*) n, COALESCE(SUM(cost_usd),0) c, COALESCE(SUM(input_tokens),0) i, "
                      "COALESCE(SUM(output_tokens),0) o FROM llm_usage WHERE session_id=?", (session_id,))[0]
        return {"calls": r["n"], "usd": round(r["c"], 4), "input_tokens": r["i"], "output_tokens": r["o"]}

    def cost_today(self) -> float:
        start = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
        return self._all("SELECT COALESCE(SUM(cost_usd),0) c FROM llm_usage WHERE ts >= ?", (start.isoformat(),))[0]["c"]

    def get_state(self, key: str, default: str | None = None) -> str | None:
        rows = self._all("SELECT value FROM state WHERE key=?", (key,))
        return rows[0]["value"] if rows else default

    def set_state(self, key: str, value: str) -> None:
        self._exec("INSERT INTO state VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

    def stale_jobs(self, source: str, seen_ids: set[str], older_than: timedelta = timedelta(hours=1)) -> list[Job]:
        cutoff = (datetime.now(timezone.utc) - older_than).isoformat()
        rows = self._all("SELECT * FROM jobs WHERE source=? AND last_seen_at < ?", (source, cutoff))
        return [self._row_to_job(r) for r in rows if r["id"] not in seen_ids]
