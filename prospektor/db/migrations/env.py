"""Alembic environment. The URL comes from the caller, else from `PROSPEKTOR_DATABASE_URL`."""

from alembic import context
from sqlalchemy import create_engine, text
from sqlalchemy.pool import NullPool

from prospektor.db import models  # noqa: F401  (registers the tables on Base.metadata)
from prospektor.db.base import Base
from prospektor.db.engine import database_url, normalise_url
from prospektor.db.migrate import COMPARE_OPTIONS

# Two `migrate` runs must not overlap. Released when the connection closes.
MIGRATION_LOCK_KEY = 7_707_220_001

target_metadata = Base.metadata


def _url() -> str:
    given = context.config.attributes.get("url")
    return normalise_url(given) if given else database_url()


def run_migrations_offline() -> None:
    context.configure(url=_url(), target_metadata=target_metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(_url(), poolclass=NullPool)
    with engine.connect() as connection:
        connection.execute(text("SELECT pg_advisory_lock(:key)"), {"key": MIGRATION_LOCK_KEY})
        connection.commit()
        context.configure(connection=connection, target_metadata=target_metadata, **COMPARE_OPTIONS)
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
