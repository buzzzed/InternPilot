"""Alembic environment. The application runs migrations in-process (Database.__init__ -> migrate());
the `alembic` CLI works too, using INTERNPILOT_DATABASE_URL or the db_path in config.yaml."""
from __future__ import annotations

from alembic import context
from sqlalchemy import create_engine

from internpilot.schema import metadata

config = context.config
target_metadata = metadata


def _url() -> str:
    from internpilot.db import database_url
    from internpilot.config import load_settings

    return config.get_main_option("sqlalchemy.url") or database_url(load_settings().db_path)


def run() -> None:
    conn = config.attributes.get("connection")
    if conn is not None:
        context.configure(connection=conn, target_metadata=target_metadata, render_as_batch=True)
        with context.begin_transaction():
            context.run_migrations()
        return
    engine = create_engine(_url())
    with engine.begin() as c:
        context.configure(connection=c, target_metadata=target_metadata, render_as_batch=True)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    context.configure(url=_url(), target_metadata=target_metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    run()
