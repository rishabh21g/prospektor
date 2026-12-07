"""The API's statement timeout: Postgres cancels a request's slow statement, answered 503.

The first part needs nothing: what a connection starts with and that the API asks for it. The second
needs `PROSPEKTOR_TEST_DATABASE_URL`: the statement is cancelled, as the API's role, and the
connection goes on working.
"""

from typing import Any

import pytest
from api_v2_fixtures import make_settings
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from prospektor.db import engine as db_engine
from prospektor.db.engine import create_engine, startup_options
from prospektor.db.roles import Role
from prospektor.interfaces.api_v2 import resources
from prospektor.interfaces.api_v2.errors import from_unhandled, is_outage

pytestmark = pytest.mark.asyncio


async def test_a_connection_starts_with_its_role_and_its_timeout() -> None:
    assert startup_options() == {} == startup_options(None, 0)
    assert startup_options(Role.API) == {"options": "-c role=prospektor_api"}
    assert startup_options(None, 5_000) == {"options": "-c statement_timeout=5000"}
    assert startup_options("prospektor_api", 5_000) == {"options": "-c role=prospektor_api -c statement_timeout=5000"}
    with pytest.raises(ValueError):
        startup_options("postgres; DROP TABLE leads", 5_000)


async def test_an_engine_keeps_the_callers_own_connection_arguments(monkeypatch: pytest.MonkeyPatch) -> None:
    made: dict[str, Any] = {}
    monkeypatch.setattr(db_engine, "create_async_engine", lambda url, **options: made.update(url=url, **options))
    monkeypatch.delenv("PROSPEKTOR_DATABASE_ROLE", raising=False)

    create_engine("postgresql://db/x", statement_timeout_ms=250, connect_args={"connect_timeout": 3})
    assert made["connect_args"] == {"connect_timeout": 3, "options": "-c statement_timeout=250"}

    # A worker or the scheduler passes no timeout and gets none.
    made.clear()
    create_engine("postgresql://db/x")
    assert "connect_args" not in made


async def test_the_api_opens_its_engine_with_five_seconds_unless_told_otherwise(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[dict[str, Any]] = []
    real = resources.create_engine

    def recording(url: str, **options: Any) -> Any:
        asked.append(options)
        return real(url, **options)

    monkeypatch.setattr(resources, "create_engine", recording)
    for overrides in ({}, {"db_statement_timeout_ms": 1_500}, {"db_statement_timeout_ms": 0}):
        opened = await resources.open_resources(make_settings(rl_enabled=False, **overrides))
        await opened.close()

    assert [options["statement_timeout_ms"] for options in asked] == [5_000, 1_500, 0]
    with pytest.raises(ValueError):
        make_settings(db_statement_timeout_ms=-1)


# On Postgres


async def test_pg_a_statement_past_the_timeout_is_cancelled_and_answered_as_an_outage(pk_migrated_database_url: str) -> None:
    engine = create_engine(pk_migrated_database_url, role="prospektor_api", statement_timeout_ms=200, pool_size=1, max_overflow=0)
    try:
        async with engine.connect() as connection:
            assert (await connection.execute(text("SELECT current_user"))).scalar() == "prospektor_api"
            assert (await connection.execute(text("SHOW statement_timeout"))).scalar() == "200ms"
            with pytest.raises(OperationalError) as cancelled:
                await connection.execute(text("SELECT pg_sleep(2)"))
            assert is_outage(cancelled.value) and from_unhandled(cancelled.value).status == 503
            await connection.rollback()
            # Only the statement was lost: the connection, its role and its timeout are as before.
            assert (await connection.execute(text("SELECT 1"))).scalar() == 1
            assert (await connection.execute(text("SHOW statement_timeout"))).scalar() == "200ms"
    finally:
        await engine.dispose()


async def test_pg_a_wait_on_a_row_lock_is_cut_at_the_timeout(pk_migrated_database_url: str) -> None:
    holder = create_engine(pk_migrated_database_url, pool_size=1, max_overflow=0)
    waiter = create_engine(pk_migrated_database_url, statement_timeout_ms=200, pool_size=1, max_overflow=0)
    try:
        async with holder.begin() as held:
            await held.execute(text("INSERT INTO orgs (id, name) VALUES ('org_timeout_lock', 'Held') ON CONFLICT DO NOTHING"))
        async with holder.begin() as held, waiter.connect() as waiting:
            await held.execute(text("SELECT id FROM orgs WHERE id = 'org_timeout_lock' FOR UPDATE"))
            with pytest.raises(OperationalError) as cancelled:
                await waiting.execute(text("SELECT id FROM orgs WHERE id = 'org_timeout_lock' FOR NO KEY UPDATE"))
            assert is_outage(cancelled.value)
        async with holder.begin() as held:
            await held.execute(text("DELETE FROM orgs WHERE id = 'org_timeout_lock'"))
    finally:
        await holder.dispose()
        await waiter.dispose()
