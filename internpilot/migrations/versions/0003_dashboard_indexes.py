"""Indexes for the dashboard's aggregate and paginated queries.

Revision ID: 0003_dashboard_indexes
Revises: 0002_lifecycle
Create Date: 2026-12-04
"""
from __future__ import annotations

from alembic import op

revision = "0003_dashboard_indexes"
down_revision = "0002_lifecycle"
branch_labels = None
depends_on = None

INDEXES = [
    ("ix_jobs_lifecycle", "jobs", ["lifecycle"]),
    ("ix_jobs_discovered", "jobs", ["discovered_at"]),
    ("ix_jobs_score", "jobs", ["score"]),
    ("ix_apps_started", "applications", ["started_at"]),
    ("ix_apps_status", "applications", ["status"]),
    ("ix_usage_job", "llm_usage", ["job_id"]),
    ("ix_usage_ts", "llm_usage", ["ts"]),
    ("ix_questions_status", "pending_questions", ["status", "job_id"]),
    ("ix_events_level", "events", ["level", "id"]),
]


def upgrade() -> None:
    for name, table, cols in INDEXES:
        op.create_index(name, table, cols)


def downgrade() -> None:
    for name, table, _ in INDEXES:
        op.drop_index(name, table)
