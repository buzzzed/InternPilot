"""Candidate memory: categorized, scoped verified answers and a per-question resolution log.

Revision ID: 0005_candidate_memory
Revises: 0004_answer_sources
Create Date: 2026-12-05
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0005_candidate_memory"
down_revision = "0004_answer_sources"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("kb_answers") as b:
        b.add_column(sa.Column("category", sa.Text))
        b.add_column(sa.Column("scope", sa.Text, server_default=sa.text("'general'")))
        b.add_column(sa.Column("reusable", sa.Integer, server_default=sa.text("1")))
        b.add_column(sa.Column("context", sa.Text))
        b.add_column(sa.Column("verified_at", sa.Text))
    op.create_table(
        "question_log",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("ts", sa.Text), sa.Column("job_id", sa.Text), sa.Column("application_id", sa.Integer),
        sa.Column("company", sa.Text), sa.Column("question", sa.Text), sa.Column("qkey", sa.Text),
        sa.Column("field_type", sa.Text), sa.Column("required", sa.Integer), sa.Column("category", sa.Text),
        sa.Column("stage", sa.Text), sa.Column("outcome", sa.Text), sa.Column("detail", sa.Text),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_question_log_stage", "question_log", ["stage", "qkey"])


def downgrade() -> None:
    op.drop_index("ix_question_log_stage", "question_log")
    op.drop_table("question_log")
    with op.batch_alter_table("kb_answers") as b:
        for c in ("verified_at", "context", "reusable", "scope", "category"):
            b.drop_column(c)
