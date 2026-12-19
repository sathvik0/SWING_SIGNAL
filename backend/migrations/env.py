from __future__ import annotations

from alembic import context

import backend.core.models  # noqa: F401  (registers tables on Base.metadata)
from backend.core.db import Base, make_engine

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    from backend.core.config import get_env

    context.configure(
        url=get_env().resolved_database_url,
        target_metadata=target_metadata,
        literal_binds=True,
        render_as_batch=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    # Reuse a connection handed in by backend.core.db.upgrade_db (tests, app start-up).
    connection = context.config.attributes.get("connection")
    if connection is not None:
        context.configure(
            connection=connection, target_metadata=target_metadata, render_as_batch=True
        )
        with context.begin_transaction():
            context.run_migrations()
        return

    engine = make_engine()
    with engine.connect() as conn:
        context.configure(connection=conn, target_metadata=target_metadata, render_as_batch=True)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
