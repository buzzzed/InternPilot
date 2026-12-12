"""Discovery quality: posting kind and source confidence, structured match results, employer directory facts,
conditional requests, regression flags and a per-sync log.

Revision ID: 0012_discovery_quality
Revises: 0011_candidate_profile
Create Date: 2026-12-11
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0012_discovery_quality"
down_revision = "0011_candidate_profile"
branch_labels = None
depends_on = None

JOB_TEXT = ("kind", "source_confidence", "match")
EMP_TEXT = ("tier", "domain", "industry", "aliases", "university_url", "limitations", "etag", "last_nonempty_at",
            "flag", "employer_key")


def upgrade() -> None:
    for name in JOB_TEXT:
        op.add_column("jobs", sa.Column(name, sa.Text))
    op.add_column("jobs", sa.Column("kind_confidence", sa.Float))
    op.create_index("ix_jobs_company", "jobs", ["company"])
    for name in EMP_TEXT:
        op.add_column("employers", sa.Column(name, sa.Text))
    op.add_column("employers", sa.Column("empty_streak", sa.Integer, server_default=sa.text("0")))
    op.add_column("employers", sa.Column("last_ms", sa.Integer))
    op.create_table(
        "employer_syncs",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("employer_id", sa.Integer), sa.Column("at", sa.Text), sa.Column("ok", sa.Integer),
        sa.Column("ms", sa.Integer), sa.Column("internships", sa.Integer), sa.Column("new", sa.Integer),
        sa.Column("not_modified", sa.Integer), sa.Column("error", sa.Text),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_employer_syncs_at", "employer_syncs", ["at"])
    # Postings stored before this revision came from title-filtered internship searches.
    op.execute("UPDATE jobs SET kind = 'internship', kind_confidence = 0.9 WHERE kind IS NULL")
    op.execute("UPDATE jobs SET source_confidence = CASE WHEN source LIKE 'community%' THEN 'community' "
               "WHEN source LIKE 'import%' OR source LIKE 'manual%' THEN 'import' ELSE 'official' END "
               "WHERE source_confidence IS NULL")


def downgrade() -> None:
    op.drop_index("ix_employer_syncs_at", "employer_syncs")
    op.drop_table("employer_syncs")
    with op.batch_alter_table("employers") as b:
        for name in ("last_ms", "empty_streak", *reversed(EMP_TEXT)):
            b.drop_column(name)
    op.drop_index("ix_jobs_company", "jobs")
    with op.batch_alter_table("jobs") as b:
        for name in ("kind_confidence", *reversed(JOB_TEXT)):
            b.drop_column(name)
