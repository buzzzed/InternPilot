"""Candidate profile: resume versions with their extracted facts, and a fuller saved-answer library.

Revision ID: 0011_candidate_profile
Revises: 0010_discovery_engine
Create Date: 2026-12-09
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0011_candidate_profile"
down_revision = "0010_discovery_engine"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Saved answers: whether an answer is sensitive (never shown to a model), switched off, or expires.
    op.add_column("kb_answers", sa.Column("sensitive", sa.Integer, server_default=sa.text("0")))
    op.add_column("kb_answers", sa.Column("enabled", sa.Integer, server_default=sa.text("1")))
    op.add_column("kb_answers", sa.Column("expires_at", sa.Text))
    op.execute("UPDATE kb_answers SET sensitive = 1 WHERE category IN ('eeo', 'work_auth', 'clearance', 'criminal', "
               "'accommodation')")
    op.create_table(
        "resumes",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("sha256", sa.Text, nullable=False), sa.Column("filename", sa.Text), sa.Column("stored", sa.Text),
        sa.Column("bytes", sa.Integer), sa.Column("uploaded_at", sa.Text),
        sa.Column("active", sa.Integer, server_default=sa.text("0")),
        # What was read from it (JSON), when, and by which model; reviewed facts go to the profile, not here.
        sa.Column("extracted", sa.Text), sa.Column("extracted_at", sa.Text), sa.Column("extract_model", sa.Text),
        sa.Column("extract_error", sa.Text),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_resumes_sha", "resumes", ["sha256"])


def downgrade() -> None:
    op.drop_index("ix_resumes_sha", "resumes")
    op.drop_table("resumes")
    for c in ("expires_at", "enabled", "sensitive"):
        op.drop_column("kb_answers", c)
