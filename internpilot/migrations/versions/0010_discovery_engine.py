"""Independent discovery: the employer directory, and per-posting change, closure and source facts.

Revision ID: 0010_discovery_engine
Revises: 0009_recruiter_research
Create Date: 2026-12-09
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0010_discovery_engine"
down_revision = "0009_recruiter_research"
branch_labels = None
depends_on = None

TEXT = ("updated_at", "content_hash", "closed_at", "season", "compensation", "workplace")


def upgrade() -> None:
    for name in TEXT:
        op.add_column("jobs", sa.Column(name, sa.Text))
    op.add_column("jobs", sa.Column("missing_count", sa.Integer, server_default=sa.text("0")))
    op.create_index("ix_jobs_posted", "jobs", ["posted_at"])
    op.create_index("ix_jobs_source", "jobs", ["source"])
    op.create_table(
        "employers",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("name", sa.Text, nullable=False), sa.Column("ats", sa.Text, nullable=False),
        sa.Column("token", sa.Text, nullable=False), sa.Column("careers_url", sa.Text), sa.Column("origin", sa.Text),
        sa.Column("enabled", sa.Integer, server_default=sa.text("1")),
        sa.Column("created_at", sa.Text), sa.Column("last_attempt_at", sa.Text), sa.Column("last_success_at", sa.Text),
        sa.Column("next_sync_at", sa.Text), sa.Column("failures", sa.Integer, server_default=sa.text("0")),
        sa.Column("last_error", sa.Text), sa.Column("postings", sa.Integer), sa.Column("internships", sa.Integer),
        sqlite_autoincrement=True,
    )
    op.create_index("ux_employers_board", "employers", ["ats", "token"], unique=True)
    op.create_index("ix_employers_next", "employers", ["next_sync_at"])
    # Existing postings: their content is as of when they were found.
    op.execute("UPDATE jobs SET updated_at = discovered_at WHERE updated_at IS NULL")


def downgrade() -> None:
    op.drop_index("ix_employers_next", "employers")
    op.drop_index("ux_employers_board", "employers")
    op.drop_table("employers")
    op.drop_index("ix_jobs_source", "jobs")
    op.drop_index("ix_jobs_posted", "jobs")
    with op.batch_alter_table("jobs") as b:
        for name in ("missing_count", *reversed(TEXT)):
            b.drop_column(name)
