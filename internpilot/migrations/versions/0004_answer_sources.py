"""Where each filled answer came from (profile, kb, rule, llm), so the app can show what the AI wrote.

Revision ID: 0004_answer_sources
Revises: 0003_dashboard_indexes
Create Date: 2026-12-04
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0004_answer_sources"
down_revision = "0003_dashboard_indexes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("applications", sa.Column("answer_sources", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("applications", "answer_sources")
