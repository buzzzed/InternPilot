"""Read-only Outlook email: messages from employers that InternPilot linked to an application.

Revision ID: 0008_mail
Revises: 0007_outreach
Create Date: 2026-12-06
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0008_mail"
down_revision = "0007_outreach"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "emails",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("message_id", sa.Text, nullable=False, unique=True),
        sa.Column("received_at", sa.Text, nullable=False),
        sa.Column("sender_name", sa.Text), sa.Column("sender_address", sa.Text),
        sa.Column("subject", sa.Text), sa.Column("snippet", sa.Text),
        sa.Column("kind", sa.Text, nullable=False), sa.Column("code", sa.Text),
        sa.Column("classified_by", sa.Text, nullable=False),
        sa.Column("company", sa.Text), sa.Column("job_id", sa.Text), sa.Column("application_id", sa.Integer),
        sa.Column("match", sa.Text, nullable=False), sa.Column("action", sa.Text),
        sa.Column("web_link", sa.Text), sa.Column("created_at", sa.Text),
        sa.Column("dismissed", sa.Integer, server_default=sa.text("0")),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_emails_job", "emails", ["job_id", "received_at"])
    op.create_index("ix_emails_kind", "emails", ["kind", "received_at"])


def downgrade() -> None:
    op.drop_index("ix_emails_kind", "emails")
    op.drop_index("ix_emails_job", "emails")
    op.drop_table("emails")
