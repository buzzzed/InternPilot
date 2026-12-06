"""Recruiter research: what the web research found and verified for each recruiter, and a record of each run.

Revision ID: 0009_recruiter_research
Revises: 0008_mail
Create Date: 2026-12-06
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0009_recruiter_research"
down_revision = "0008_mail"
branch_labels = None
depends_on = None

NEW = ("confidence", "headline", "location", "focus", "evidence", "checks", "doubts", "verified_at")


def upgrade() -> None:
    for name in NEW:
        op.add_column("outreach_contacts", sa.Column(name, sa.Text))
    op.create_table(
        "outreach_research",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("company", sa.Text, nullable=False), sa.Column("company_key", sa.Text, nullable=False),
        sa.Column("started_at", sa.Text, nullable=False), sa.Column("seconds", sa.Float),
        sa.Column("searches", sa.Integer), sa.Column("input_tokens", sa.Integer), sa.Column("output_tokens", sa.Integer),
        sa.Column("cost_usd", sa.Float), sa.Column("model", sa.Text),
        sa.Column("candidates", sa.Integer), sa.Column("kept", sa.Integer),
        sa.Column("dropped", sa.Text), sa.Column("queries", sa.Text), sa.Column("notes", sa.Text),
        sa.Column("status", sa.Text, nullable=False),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_outreach_research_company", "outreach_research", ["company_key", "started_at"])


def downgrade() -> None:
    op.drop_index("ix_outreach_research_company", "outreach_research")
    op.drop_table("outreach_research")
    with op.batch_alter_table("outreach_contacts") as b:
        for name in reversed(NEW):
            b.drop_column(name)
