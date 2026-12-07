"""Shared fixtures. The Postgres ones skip unless `PROSPEKTOR_TEST_DATABASE_URL` is set.

They never touch the database that URL names: each creates a scratch database on the same server
and drops it afterwards.
"""

import os
import secrets
from collections.abc import Iterator
from contextlib import contextmanager

import pytest
from sqlalchemy import create_engine, make_url, text
from sqlalchemy.pool import NullPool

from prospektor.db import migrate
from prospektor.db.engine import normalise_url

TEST_DATABASE_ENV = "PROSPEKTOR_TEST_DATABASE_URL"


@contextmanager
def _scratch_database(server_url: str) -> Iterator[str]:
    name = f"pk_test_{secrets.token_hex(6)}"
    admin = create_engine(server_url, poolclass=NullPool, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text(f"CREATE DATABASE {name}"))
    try:
        yield make_url(server_url).set(database=name).render_as_string(hide_password=False)
    finally:
        with admin.connect() as connection:
            connection.execute(text(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)"))
        admin.dispose()


@pytest.fixture(scope="session")
def pk_postgres_server_url() -> str:
    url = os.environ.get(TEST_DATABASE_ENV)
    if not url:
        pytest.skip(f"{TEST_DATABASE_ENV} is not set; Postgres tests are skipped.")
    return normalise_url(url)


@pytest.fixture
def pk_empty_database_url(pk_postgres_server_url: str) -> Iterator[str]:
    """A fresh database with no schema, for tests of the migrations themselves."""
    with _scratch_database(pk_postgres_server_url) as url:
        yield url


@pytest.fixture(scope="session")
def pk_migrated_database_url(pk_postgres_server_url: str) -> Iterator[str]:
    """One database at Alembic head, shared by the session. Tests use their own ids."""
    with _scratch_database(pk_postgres_server_url) as url:
        migrate.upgrade(url)
        yield url


@pytest.fixture(autouse=True)
def _task_registry_as_it_was() -> Iterator[None]:
    """Handlers register when their module is imported, once. A test that clears the registry to use
    its own must not leave later tests without them, whatever order the files run in."""
    from prospektor.tasks import registry

    before = dict(registry._tasks)
    yield
    registry._tasks.clear()
    registry._tasks.update(before)


# The providers' keys and the email chain choices: a test sets the ones it means, so a key in the shell
# that runs the tests never sends a request to a provider.
PROVIDER_ENV = tuple(
    prefix + name
    for name in (
        "ICYPEAS_API_KEY", "HUNTER_API_KEY", "ANYMAILFINDER_API_KEY", "FINDYMAIL_API_KEY", "PROSPEO_API_KEY",
        "MILLIONVERIFIER_API_KEY", "ZEROBOUNCE_API_KEY", "NEVERBOUNCE_API_KEY", "EMAIL_FINDERS", "EMAIL_VERIFIERS",
        "GOOGLE_PLACES_API_KEY", "GOOGLE_MAPS_API_KEY",
    )
    for prefix in ("PROSPEKTOR_", "")
)  # fmt: skip


@pytest.fixture(autouse=True)
def _no_provider_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in PROVIDER_ENV:
        monkeypatch.delenv(name, raising=False)
