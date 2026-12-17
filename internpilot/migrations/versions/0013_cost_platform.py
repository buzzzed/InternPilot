"""Cost platform: provider, tier, cache and reasoning tokens, latency, status, escalation and validation per model
call; per-tier operation counts; validated form plans; public company research cache.

Revision ID: 0013_cost_platform
Revises: 0012_discovery_quality
Create Date: 2026-12-16
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0013_cost_platform"
down_revision = "0012_discovery_quality"
branch_labels = None
depends_on = None

USAGE_INT = ("tier", "cache_read_tokens", "cache_write_tokens", "reasoning_tokens", "latency_ms", "attempt",
             "escalated", "validated")


def upgrade() -> None:
    op.add_column("llm_usage", sa.Column("provider", sa.Text))
    for name in USAGE_INT:
        op.add_column("llm_usage", sa.Column(name, sa.Integer))
    op.add_column("llm_usage", sa.Column("status", sa.Text))
    op.add_column("llm_usage", sa.Column("estimate_usd", sa.Float))
    op.add_column("llm_usage", sa.Column("baseline_usd", sa.Float))
    op.create_table(
        "op_counts",
        sa.Column("day", sa.Text, primary_key=True), sa.Column("purpose", sa.Text, primary_key=True),
        sa.Column("tier", sa.Integer, primary_key=True), sa.Column("n", sa.Integer, server_default=sa.text("0")),
    )
    op.create_table(
        "form_plans",
        sa.Column("key", sa.Text, primary_key=True), sa.Column("host", sa.Text), sa.Column("plan", sa.Text),
        sa.Column("model", sa.Text), sa.Column("created_at", sa.Text),
        sa.Column("hits", sa.Integer, server_default=sa.text("0")),
    )
    op.create_table(
        "research_cache",
        sa.Column("key", sa.Text, primary_key=True), sa.Column("company", sa.Text), sa.Column("kind", sa.Text),
        sa.Column("body", sa.Text), sa.Column("created_at", sa.Text), sa.Column("expires_at", sa.Text),
    )


def downgrade() -> None:
    op.drop_table("research_cache")
    op.drop_table("form_plans")
    op.drop_table("op_counts")
    with op.batch_alter_table("llm_usage") as b:
        for name in ("provider", "status", "estimate_usd", "baseline_usd", *USAGE_INT):
            b.drop_column(name)
