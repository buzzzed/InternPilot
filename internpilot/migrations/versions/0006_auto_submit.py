"""Auto Submit: per-job submit authorizations recorded with each Apply batch, and submission evidence.

Revision ID: 0006_auto_submit
Revises: 0005_candidate_memory
Create Date: 2026-12-05
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0006_auto_submit"
down_revision = "0005_candidate_memory"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("applications") as b:
        b.add_column(sa.Column("evidence", sa.Text))
    op.create_table(
        "submit_authorizations",
        sa.Column("job_id", sa.Text, primary_key=True),
        sa.Column("batch_id", sa.Text, nullable=False), sa.Column("source", sa.Text),
        sa.Column("authorized_at", sa.Text), sa.Column("revoked_at", sa.Text), sa.Column("revoked_reason", sa.Text),
    )


def downgrade() -> None:
    op.drop_table("submit_authorizations")
    with op.batch_alter_table("applications") as b:
        b.drop_column("evidence")
