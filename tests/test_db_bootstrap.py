"""`prospektor-admin db bootstrap`: the plan is pure; applying it needs PROSPEKTOR_TEST_DATABASE_URL.

The database test runs in a transaction it rolls back: roles belong to the whole server, and the
test must leave the server's roles as it found them.
"""

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.pool import NullPool

from prospektor.db import bootstrap
from prospektor.db.bootstrap import BootstrapError, DatabaseState, RoleState, plan
from prospektor.db.roles import Role

PASSWORDS = {role: f"pw-{role.value}" for role in Role}
LOGIN = RoleState(can_login=True, bypass_rls=False)
READY = DatabaseState(
    database="prospektor",
    roles={Role.API: LOGIN, Role.WORKER: LOGIN, Role.CRAWL: LOGIN, Role.ADMIN: RoleState(True, True)},
    admin_creates_in_database=True,
    admin_uses_schema=True,
    admin_creates_in_schema=True,
)


def sql_of(steps: list[bootstrap.Step]) -> list[str]:
    return [step.sql for step in steps]


def test_an_empty_server_gets_four_login_roles_and_the_admin_grants() -> None:
    assert sql_of(plan(DatabaseState(database="prospektor"), PASSWORDS)) == [
        """CREATE ROLE "prospektor_api" WITH LOGIN PASSWORD 'pw-prospektor_api'""",
        """CREATE ROLE "prospektor_worker" WITH LOGIN PASSWORD 'pw-prospektor_worker'""",
        """CREATE ROLE "prospektor_crawl" WITH LOGIN PASSWORD 'pw-prospektor_crawl'""",
        """CREATE ROLE "prospektor_admin" WITH LOGIN BYPASSRLS PASSWORD 'pw-prospektor_admin'""",
        'GRANT CREATE ON DATABASE "prospektor" TO "prospektor_admin"',
        'GRANT USAGE, CREATE ON SCHEMA public TO "prospektor_admin"',
    ]


def test_a_ready_database_needs_nothing_and_no_password() -> None:
    assert plan(READY, {}) == []


def test_roles_the_migrations_made_without_login_are_given_login_and_a_password() -> None:
    nologin = DatabaseState(
        database="prospektor",
        roles={**READY.roles, Role.CRAWL: RoleState(False, False), Role.ADMIN: RoleState(False, False)},
        admin_creates_in_database=True,
        admin_uses_schema=True,
        admin_creates_in_schema=True,
    )
    assert sql_of(plan(nologin, {Role.CRAWL: "c", Role.ADMIN: "a"})) == [
        """ALTER ROLE "prospektor_crawl" WITH LOGIN PASSWORD 'c'""",
        """ALTER ROLE "prospektor_admin" WITH LOGIN BYPASSRLS PASSWORD 'a'""",
    ]


def test_reset_passwords_sets_each_password_again() -> None:
    steps = plan(READY, PASSWORDS, reset_passwords=True)
    assert [step.description for step in steps] == [f"update role {role}" for role in Role]
    assert all("PASSWORD 'pw-" in step.sql for step in steps)


def test_only_the_missing_grants_are_planned() -> None:
    state = DatabaseState("prospektor", READY.roles, admin_creates_in_database=True, admin_uses_schema=True)
    assert sql_of(plan(state, {})) == ['GRANT USAGE, CREATE ON SCHEMA public TO "prospektor_admin"']


def test_a_missing_password_names_every_variable_it_needs() -> None:
    with pytest.raises(BootstrapError) as raised:
        plan(DatabaseState(database="prospektor"), {Role.API: "a", Role.WORKER: "w"})
    assert "PROSPEKTOR_DB_CRAWL_PASSWORD, PROSPEKTOR_DB_ADMIN_PASSWORD" in str(raised.value)


def test_quotes_and_odd_characters_stay_inside_the_literal() -> None:
    sql = sql_of(plan(DatabaseState('my"db'), {**PASSWORDS, Role.API: "it's:a%b"}))
    assert sql[0] == """CREATE ROLE "prospektor_api" WITH LOGIN PASSWORD 'it''s:a%b'"""
    assert sql[4] == 'GRANT CREATE ON DATABASE "my""db" TO "prospektor_admin"'


def test_descriptions_never_hold_a_password() -> None:
    steps = plan(DatabaseState(database="prospektor"), PASSWORDS, reset_passwords=True)
    assert not any("pw-" in step.description for step in steps)


def test_passwords_come_from_the_documented_variables() -> None:
    env = {"PROSPEKTOR_DB_API_PASSWORD": "a", "PROSPEKTOR_DB_ADMIN_PASSWORD": "", "OTHER": "x"}
    assert bootstrap.passwords_from_env(env) == {Role.API: "a"}


def test_bootstrap_on_postgres_is_idempotent(pk_empty_database_url: str) -> None:
    engine = create_engine(pk_empty_database_url, poolclass=NullPool)
    odd = {**PASSWORDS, Role.API: "it's:a%b"}
    try:
        with engine.connect() as connection, connection.begin() as transaction:
            bootstrap.apply(connection, odd)
            roles = connection.execute(
                text("SELECT rolname, rolcanlogin, rolbypassrls FROM pg_roles WHERE rolname = ANY(:names)"),
                {"names": [str(role) for role in Role]},
            ).all()
            assert set(map(tuple, roles)) == {
                ("prospektor_api", True, False),
                ("prospektor_worker", True, False),
                ("prospektor_crawl", True, False),
                ("prospektor_admin", True, True),
            }
            state = bootstrap.read_state(connection)
            assert state.admin_creates_in_database and state.admin_creates_in_schema
            assert bootstrap.apply(connection, {}) == []
            assert len(bootstrap.apply(connection, odd, reset_passwords=True)) == len(Role)
            transaction.rollback()
    finally:
        engine.dispose()


def test_a_database_error_is_reported_without_the_statement_and_its_password(monkeypatch) -> None:
    from sqlalchemy.exc import DataError
    from typer.testing import CliRunner

    from prospektor.db import cli

    statement = "CREATE ROLE \"prospektor_api\" WITH LOGIN PASSWORD 'hunter2-secret'"

    def refused(connection, passwords, **_):
        raise DataError(statement, None, Exception("password is too short"))

    monkeypatch.setattr(bootstrap, "apply", refused)
    result = CliRunner().invoke(cli.db_app, ["bootstrap", "--admin-url", "sqlite://"])
    assert result.exit_code == 1 and not isinstance(result.exception, DataError)
    assert "password is too short" in result.output and "hunter2-secret" not in result.output
