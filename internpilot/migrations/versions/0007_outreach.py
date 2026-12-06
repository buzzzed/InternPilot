"""Outreach: message presets, recruiters found at companies you picked, and the message drafted for each.

Revision ID: 0007_outreach
Revises: 0006_auto_submit
Create Date: 2026-12-06
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0007_outreach"
down_revision = "0006_auto_submit"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "outreach_presets",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("name", sa.Text, nullable=False), sa.Column("guidance", sa.Text, nullable=False),
        sa.Column("channel", sa.Text, nullable=False), sa.Column("is_default", sa.Integer, server_default=sa.text("0")),
        sa.Column("created_at", sa.Text), sa.Column("updated_at", sa.Text),
        sqlite_autoincrement=True,
    )
    op.create_table(
        "outreach_contacts",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("contact_key", sa.Text, nullable=False, unique=True),
        sa.Column("company", sa.Text, nullable=False), sa.Column("company_key", sa.Text, nullable=False),
        sa.Column("name", sa.Text, nullable=False), sa.Column("title", sa.Text),
        sa.Column("linkedin_url", sa.Text), sa.Column("email", sa.Text),
        sa.Column("source", sa.Text, nullable=False), sa.Column("source_url", sa.Text),
        sa.Column("relevance", sa.Integer, server_default=sa.text("0")), sa.Column("reason", sa.Text),
        sa.Column("found_at", sa.Text), sa.Column("dismissed", sa.Integer, server_default=sa.text("0")),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_outreach_contacts_company", "outreach_contacts", ["company_key"])
    op.create_index("ix_outreach_contacts_linkedin", "outreach_contacts", ["linkedin_url"])
    op.create_table(
        "outreach_messages",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        # One message per recruiter, ever: the unique contact is what stops a second message.
        sa.Column("contact_id", sa.Integer, nullable=False, unique=True),
        sa.Column("company", sa.Text, nullable=False), sa.Column("job_id", sa.Text),
        sa.Column("preset_id", sa.Integer), sa.Column("channel", sa.Text, nullable=False),
        sa.Column("subject", sa.Text), sa.Column("body", sa.Text, nullable=False),
        sa.Column("status", sa.Text, nullable=False), sa.Column("edited", sa.Integer, server_default=sa.text("0")),
        sa.Column("created_at", sa.Text), sa.Column("updated_at", sa.Text),
        sa.Column("opened_at", sa.Text), sa.Column("sent_at", sa.Text),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_outreach_messages_status", "outreach_messages", ["status", "sent_at"])


def downgrade() -> None:
    op.drop_index("ix_outreach_messages_status", "outreach_messages")
    op.drop_table("outreach_messages")
    op.drop_index("ix_outreach_contacts_linkedin", "outreach_contacts")
    op.drop_index("ix_outreach_contacts_company", "outreach_contacts")
    op.drop_table("outreach_contacts")
    op.drop_table("outreach_presets")
