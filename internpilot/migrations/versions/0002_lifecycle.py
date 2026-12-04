"""Lifecycle state machine: persisted transitions, checkpoints, bounded retries.

* jobs.lifecycle (current spec state), jobs.retry_count, jobs.next_attempt_at
* applications.checkpoint (last checkpoint reached inside an attempt)
* state_transitions: every status change and checkpoint
* backfills jobs.lifecycle from the existing status; existing rows are otherwise untouched

Revision ID: 0002_lifecycle
Revises: 0001_baseline
Create Date: 2026-12-04
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0002_lifecycle"
down_revision = "0001_baseline"
branch_labels = None
depends_on = None

STATUS_LIFECYCLE = {  # frozen copy of internpilot.core.lifecycle.STATUS_LIFECYCLE at this revision
    "new": "NORMALIZED", "rejected": "FILTERED", "skipped": "SKIPPED", "expired": "SKIPPED",
    "duplicate": "SKIPPED", "queued_review": "REVIEW_REQUIRED", "needs_input": "REVIEW_REQUIRED",
    "queued_auto": "QUEUED", "applying": "IN_PROGRESS", "needs_login": "AUTHENTICATION_REQUIRED",
    "needs_human": "HUMAN_VERIFICATION_REQUIRED", "dry_run_ok": "READY_TO_SUBMIT", "submit_uncertain": "SUBMITTED",
    "submitted": "VERIFIED", "retry_scheduled": "RETRY_SCHEDULED", "failed": "FAILED",
}


def upgrade() -> None:
    with op.batch_alter_table("jobs") as b:
        b.add_column(sa.Column("lifecycle", sa.Text))
        b.add_column(sa.Column("retry_count", sa.Integer, server_default=sa.text("0")))
        b.add_column(sa.Column("next_attempt_at", sa.Text))
    with op.batch_alter_table("applications") as b:
        b.add_column(sa.Column("checkpoint", sa.Text))
    op.create_table(
        "state_transitions",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("ts", sa.Text, nullable=False),
        sa.Column("job_id", sa.Text, nullable=False),
        sa.Column("application_id", sa.Integer),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("from_status", sa.Text), sa.Column("to_status", sa.Text),
        sa.Column("from_state", sa.Text), sa.Column("to_state", sa.Text, nullable=False),
        sa.Column("actor", sa.Text), sa.Column("reason", sa.Text),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_transitions_job", "state_transitions", ["job_id", "id"])
    jobs = sa.table("jobs", sa.column("status", sa.Text), sa.column("lifecycle", sa.Text))
    op.execute(jobs.update().values(lifecycle=sa.case(STATUS_LIFECYCLE, value=jobs.c.status, else_=None)))


def downgrade() -> None:
    op.drop_index("ix_transitions_job", "state_transitions")
    op.drop_table("state_transitions")
    with op.batch_alter_table("applications") as b:
        b.drop_column("checkpoint")
    with op.batch_alter_table("jobs") as b:
        b.drop_column("next_attempt_at")
        b.drop_column("retry_count")
        b.drop_column("lifecycle")
