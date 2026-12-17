"""The gateway's own database (data/gateway.db): accounts, sessions, invitations and beta administration.

Nothing about a person's candidate profile, resume, answers or applications is stored here: those live only in
their own agent's folder. Every query is parameterised (SQLAlchemy Core).
"""
from __future__ import annotations

import json
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from sqlalchemy import (
    Column,
    ForeignKey,
    Integer,
    MetaData,
    Table,
    Text,
    create_engine,
    delete,
    event,
    func,
    insert,
    select,
    text,
    update,
)
from sqlalchemy.engine import Connection, Engine

metadata = MetaData()

users = Table(
    "users", metadata,
    Column("id", Text, primary_key=True),
    Column("email", Text, unique=True, nullable=False),          # lower-cased
    Column("name", Text), Column("password_hash", Text),
    Column("email_verified", Integer, server_default=text("0")),
    Column("totp_secret", Text), Column("totp_enabled", Integer, server_default=text("0")),
    Column("totp_last_step", Integer), Column("recovery_codes", Text),  # JSON list of SHA-256 hashes
    Column("role", Text, nullable=False, server_default=text("'user'")),      # admin | user
    Column("status", Text, nullable=False, server_default=text("'active'")),  # active | pending | suspended
    Column("agent_authorized", Integer, server_default=text("1")),
    Column("invitation_id", Integer), Column("created_at", Integer), Column("last_login_at", Integer),
    Column("terms_version", Text), Column("limits", Text),   # JSON overrides of the beta caps for this person
)
sessions = Table(
    "sessions", metadata,
    Column("id", Text, primary_key=True),                 # SHA-256 of the cookie value
    Column("user_id", Text, nullable=False, index=True),
    Column("created_at", Integer), Column("seen_at", Integer), Column("expires_at", Integer),
    Column("ip", Text), Column("agent", Text), Column("mfa", Integer, server_default=text("0")),
)
# A Google-only owner session can open its own workspace, never the administration API.
# Bind it to the linked subject and remove it with its session on logout, revocation or expiry.
owner_sessions = Table(
    "owner_sessions", metadata,
    Column("session_id", Text, ForeignKey("sessions.id", ondelete="CASCADE"), primary_key=True),
    Column("identity_key", Text, nullable=False),
)
invitations = Table(
    "invitations", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("token_hash", Text, unique=True), Column("code_hash", Text, unique=True),
    Column("email", Text), Column("note", Text),
    Column("max_uses", Integer, nullable=False, server_default=text("1")),
    Column("uses", Integer, nullable=False, server_default=text("0")),
    Column("expires_at", Integer, nullable=False), Column("revoked_at", Integer),
    Column("created_by", Text), Column("created_at", Integer), Column("last_used_at", Integer),
    Column("emailed", Integer, server_default=text("0")), Column("waitlist_id", Integer),
)
redemptions = Table(
    "redemptions", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("invitation_id", Integer, nullable=False), Column("user_id", Text), Column("at", Integer),
)
tokens = Table(
    "tokens", metadata,
    Column("hash", Text, primary_key=True),
    Column("purpose", Text, nullable=False),               # verify | reset
    Column("user_id", Text, nullable=False), Column("email", Text),
    Column("created_at", Integer), Column("expires_at", Integer), Column("used_at", Integer),
)
waitlist = Table(
    "waitlist", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("email", Text, unique=True, nullable=False), Column("name", Text), Column("school", Text),
    Column("note", Text), Column("status", Text, server_default=text("'pending'")),  # pending | invited | denied
    Column("created_at", Integer), Column("decided_at", Integer), Column("invitation_id", Integer),
)
feedback = Table(
    "feedback", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("user_id", Text), Column("kind", Text), Column("message", Text), Column("context", Text),
    Column("status", Text, server_default=text("'new'")),   # new | triaged | resolved
    Column("admin_note", Text), Column("created_at", Integer), Column("updated_at", Integer),
)
audit = Table(
    "audit", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("ts", Integer), Column("actor", Text), Column("action", Text), Column("target", Text),
    Column("detail", Text), Column("ip", Text),
)
security_events = Table(
    "security_events", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("ts", Integer, index=True), Column("kind", Text), Column("ip", Text), Column("subject", Text),
    Column("detail", Text),
)
outbox = Table(
    "outbox", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("ts", Integer), Column("to_addr", Text), Column("subject", Text), Column("body", Text),
    Column("status", Text), Column("error", Text),          # sent | held | failed
)
kv = Table("kv", metadata, Column("key", Text, primary_key=True), Column("value", Text))

# Beta defaults. Every one can be changed from the admin dashboard's Controls.
DEFAULTS: dict[str, Any] = {
    "max_users": 10,                 # accounts besides administrators
    "registration_enabled": True,    # invitations can be redeemed
    "waitlist_enabled": True,
    "require_approval": False,       # new accounts wait for an administrator before they can use the agent
    "agents_enabled": True,          # beta users' agents may run (the owner's is never stopped by this)
    "live_submissions": False,       # beta users' agents stay in dry run until this is turned on
    "invite_days": 7,
    "max_per_day": 15,               # applications per person per day
    "workers": 1,                    # applications filled at once per person
    "daily_ai_usd": 1.00,            # AI spend per person per day
    "monthly_ai_usd_platform": 40.0, # all beta users together; past it their agents pause
    "storage_mb": 200,               # per person: resumes, receipts, screenshots, database
    "outreach_per_day": 10,          # recruiter research runs per person per day
    "max_running_agents": 2,         # agent processes alive at once (the server has 1.6 GB)
    "idle_minutes": 15,
    "server_usd_month": 12.0,        # what the server costs, for the per-user cost estimate
    "daily_ai_usd_platform": 5.0,    # all beta users together per UTC day; calls past it are refused
    "per_application_ai_usd": 0.03,  # AI ceiling per application (the target average is under $0.01)
    "default_plan": "beta",          # plan for accounts without an assigned one (gateway/plans.py)
}

class Store:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.engine: Engine = create_engine(f"sqlite:///{self.path}", future=True,
                                            connect_args={"check_same_thread": False, "timeout": 15})

        @event.listens_for(self.engine, "connect")
        def _pragmas(dbapi_conn: Any, _rec: Any) -> None:
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute("PRAGMA busy_timeout=15000")
            cur.close()

        metadata.create_all(self.engine)
        self.path.chmod(0o600)
        self.lock = threading.RLock()

    # ------------------------------------------------------------ plumbing
    @contextmanager
    def tx(self) -> Iterator[Connection]:
        """One write transaction at a time (BEGIN IMMEDIATE): checks and the writes that depend on them can't
        interleave with another request's, so a single-use invitation is redeemed once even under a race."""
        with self.lock, self.engine.connect() as conn:
            conn.exec_driver_sql("BEGIN IMMEDIATE")
            try:
                yield conn
                conn.exec_driver_sql("COMMIT")
            except BaseException:
                conn.exec_driver_sql("ROLLBACK")
                raise

    def all(self, stmt: Any) -> list[dict[str, Any]]:
        with self.engine.connect() as conn:
            return [dict(r._mapping) for r in conn.execute(stmt)]

    def one(self, stmt: Any) -> dict[str, Any] | None:
        rows = self.all(stmt)
        return rows[0] if rows else None

    def run(self, stmt: Any) -> int:
        with self.tx() as conn:
            return conn.execute(stmt).rowcount

    # ------------------------------------------------------------ settings
    def setting(self, key: str) -> Any:
        r = self.one(select(kv.c.value).where(kv.c.key == f"setting:{key}"))
        return json.loads(r["value"]) if r else DEFAULTS.get(key)

    def settings(self) -> dict[str, Any]:
        out = dict(DEFAULTS)
        for r in self.all(select(kv).where(kv.c.key.like("setting:%"))):
            out[r["key"].removeprefix("setting:")] = json.loads(r["value"])
        return out

    def set_setting(self, key: str, value: Any) -> None:
        with self.tx() as conn:
            conn.execute(delete(kv).where(kv.c.key == f"setting:{key}"))
            conn.execute(insert(kv).values(key=f"setting:{key}", value=json.dumps(value)))

    def get_kv(self, key: str) -> str | None:
        r = self.one(select(kv.c.value).where(kv.c.key == key))
        return r["value"] if r else None

    def set_kv(self, key: str, value: str | None) -> None:
        with self.tx() as conn:
            conn.execute(delete(kv).where(kv.c.key == key))
            if value is not None:
                conn.execute(insert(kv).values(key=key, value=value))

    # ------------------------------------------------------------ users
    def user(self, user_id: str) -> dict[str, Any] | None:
        return self.one(select(users).where(users.c.id == user_id))

    def user_by_email(self, email: str) -> dict[str, Any] | None:
        return self.one(select(users).where(users.c.email == email.strip().lower()))

    def beta_user_count(self, conn: Connection | None = None) -> int:
        stmt = select(func.count()).select_from(users).where(users.c.role != "admin")
        if conn is not None:
            return int(conn.execute(stmt).scalar() or 0)
        with self.engine.connect() as c:
            return int(c.execute(stmt).scalar() or 0)

    def update_user(self, user_id: str, **vals: Any) -> None:
        self.run(update(users).where(users.c.id == user_id).values(**vals))

    # ------------------------------------------------------------ audit and security events
    def audit(self, actor: str, action: str, target: str = "", detail: dict | None = None, ip: str = "") -> None:
        self.run(insert(audit).values(ts=int(time.time()), actor=actor, action=action, target=target,
                                      detail=json.dumps(detail or {}), ip=ip))

    def security(self, kind: str, ip: str = "", subject: str = "", detail: dict | None = None) -> None:
        self.run(insert(security_events).values(ts=int(time.time()), kind=kind, ip=ip, subject=subject,
                                                detail=json.dumps(detail or {})))


def new_id() -> str:
    return uuid.uuid4().hex
