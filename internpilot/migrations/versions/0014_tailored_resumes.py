"""Tailored résumé versions per job (decision 078).

Revision ID: 0014_tailored_resumes
Revises: 0013_cost_platform
Create Date: 2026-12-17
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0014_tailored_resumes"
down_revision = "0013_cost_platform"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "tailored_resumes",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("job_id", sa.Text, nullable=False),
        sa.Column("sha256", sa.Text, nullable=False),
        sa.Column("created_at", sa.Text),
        sa.Column("coverage", sa.Integer),
        sa.Column("approved", sa.Integer, server_default=sa.text("0")),
        sa.Column("keywords", sa.Text),
        sa.Column("text", sa.Text),
        sa.Column("filename", sa.Text),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_tailored_job", "tailored_resumes", ["job_id"])


def downgrade() -> None:
    op.drop_index("ix_tailored_job", "tailored_resumes")
    op.drop_table("tailored_resumes")
