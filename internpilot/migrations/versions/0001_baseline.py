"""Baseline: the schema as it stood before Alembic (end of Phase 2).

Adopts an existing database in place: every table and index is created only if it is missing, and the
llm_usage columns added in Phase 2 are added only if absent. No rows are copied, rewritten or dropped.
On an empty database (or PostgreSQL) it simply creates the schema.

Revision ID: 0001_baseline
Revises:
Create Date: 2026-12-04
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0001_baseline"
down_revision = None
branch_labels = None
depends_on = None

T, I, F = sa.Text, sa.Integer, sa.Float
AUTO = {"sqlite_autoincrement": True}


def _id() -> sa.Column:
    return sa.Column("id", I, primary_key=True, autoincrement=True)


TABLES = {
    "jobs": lambda: [sa.Column("id", T, primary_key=True)] + [sa.Column(n, t) for n, t in [
        ("source", T), ("external_id", T), ("company", T), ("title", T), ("location", T), ("remote", I),
        ("description", T), ("url", T), ("apply_url", T), ("posted_at", T), ("deadline", T),
        ("discovered_at", T), ("last_seen_at", T), ("ats", T), ("status", T), ("score", F),
        ("score_breakdown", T), ("explanation", T), ("flags", T), ("dedupe_key", T), ("duplicate_of", T)]],
    "applications": lambda: [_id()] + [sa.Column(n, t) for n, t in [
        ("job_id", T), ("status", T), ("started_at", T), ("finished_at", T), ("attempt", I), ("ats", T),
        ("confirmation", T), ("receipt_path", T), ("screenshots", T), ("answers", T), ("error", T),
        ("dry_run", I)]],
    "pending_questions": lambda: [_id()] + [sa.Column(n, t) for n, t in [
        ("job_id", T), ("application_id", I), ("question", T), ("field_type", T), ("options", T),
        ("reason", T), ("answer", T), ("status", T), ("created_at", T)]],
    "kb_answers": lambda: [sa.Column("qkey", T, primary_key=True)] + [sa.Column(n, T) for n in
                                                                    ("question", "answer", "source", "updated_at")],
    "events": lambda: [_id()] + [sa.Column(n, T) for n in ("ts", "level", "agent", "job_id", "message", "data")],
    "llm_usage": lambda: [_id()] + [sa.Column(n, t) for n, t in [
        ("ts", T), ("purpose", T), ("model", T), ("input_tokens", I), ("output_tokens", I), ("cost_usd", F),
        ("job_id", T), ("session_id", T)]] + [sa.Column("cached", I, server_default=sa.text("0"))],
    "state": lambda: [sa.Column("key", T, primary_key=True), sa.Column("value", T)],
    "embeddings": lambda: [sa.Column("key", T, primary_key=True), sa.Column("model", T), sa.Column("dim", I),
                           sa.Column("vec", sa.LargeBinary), sa.Column("created_at", T)],
    "answer_cache": lambda: [_id()] + [sa.Column(n, T) for n in ("scope", "question", "answer", "model", "created_at")]
    + [sa.Column("uses", I, server_default=sa.text("0"))],
    "llm_cache": lambda: [sa.Column("key", T, primary_key=True)] + [sa.Column(n, T) for n in
                                                                  ("purpose", "model", "output", "created_at")]
    + [sa.Column("hits", I, server_default=sa.text("0"))],
    "submit_intents": lambda: [sa.Column("application_id", I, primary_key=True, autoincrement=False),
                               sa.Column("job_id", T, nullable=False), sa.Column("dedupe_key", T),
                               sa.Column("apply_url", T), sa.Column("state", T, nullable=False),
                               sa.Column("created_at", T), sa.Column("resolved_at", T)],
}
AUTOINC = {"applications", "pending_questions", "events", "llm_usage", "answer_cache"}
OPEN = sa.text("state IN ('pending','uncertain')")
INDEXES = [  # name, table, columns, unique, partial
    ("ix_jobs_status", "jobs", ["status"], False, None),
    ("ix_jobs_dedupe", "jobs", ["dedupe_key"], False, None),
    ("ix_jobs_apply", "jobs", ["apply_url"], False, None),
    ("ix_apps_job", "applications", ["job_id"], False, None),
    ("ix_answer_scope", "answer_cache", ["scope"], False, None),
    ("ux_intent_open", "submit_intents", ["job_id"], True, OPEN),
    ("ix_intent_key", "submit_intents", ["dedupe_key"], False, None),
]


def upgrade() -> None:
    insp = sa.inspect(op.get_bind())
    have = set(insp.get_table_names())
    for name, cols in TABLES.items():
        if name not in have:
            op.create_table(name, *cols(), **(AUTO if name in AUTOINC else {}))
    # Databases created before Phase 2 lack the per-job / per-session cost attribution columns.
    if "llm_usage" in have:
        cols = {c["name"] for c in insp.get_columns("llm_usage")}
        for col in (sa.Column("job_id", T), sa.Column("session_id", T),
                    sa.Column("cached", I, server_default=sa.text("0"))):
            if col.name not in cols:
                op.add_column("llm_usage", col)
    insp = sa.inspect(op.get_bind())
    for name, table, cols, unique, where in INDEXES:
        if name not in {i["name"] for i in insp.get_indexes(table)}:
            op.create_index(name, table, cols, unique=unique,
                            **({"sqlite_where": where, "postgresql_where": where} if where is not None else {}))


def downgrade() -> None:
    raise NotImplementedError("the baseline is not reversible: it may have adopted a pre-existing database")
