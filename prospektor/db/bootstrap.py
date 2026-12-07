"""The four login roles and the admin role's grants, made from inside the application.

A database with no init scripts (a managed Postgres, a restore onto a new server) gets them from
`prospektor-admin db bootstrap`, run as a superuser before `db upgrade`. It reads what exists and
changes only what is missing, so it is safe to run on every deploy.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field

from sqlalchemy import Connection, text

from prospektor.db.roles import Role

PASSWORD_ENV: dict[Role, str] = {
    Role.API: "PROSPEKTOR_DB_API_PASSWORD",
    Role.WORKER: "PROSPEKTOR_DB_WORKER_PASSWORD",
    Role.CRAWL: "PROSPEKTOR_DB_CRAWL_PASSWORD",
    Role.ADMIN: "PROSPEKTOR_DB_ADMIN_PASSWORD",
}
BYPASSES_ROW_SECURITY = frozenset({Role.ADMIN})


class BootstrapError(RuntimeError):
    """A password the plan needs is missing, or the login may not create roles."""


@dataclass(frozen=True)
class RoleState:
    can_login: bool
    bypass_rls: bool


@dataclass(frozen=True)
class DatabaseState:
    database: str
    roles: Mapping[Role, RoleState] = field(default_factory=dict)  # a role left out does not exist
    admin_creates_in_database: bool = False
    admin_uses_schema: bool = False
    admin_creates_in_schema: bool = False


@dataclass(frozen=True)
class Step:
    description: str  # safe to print: never holds a password
    sql: str


def quote_literal(value: str) -> str:
    if "\x00" in value:
        raise BootstrapError("a database password cannot contain a NUL character")
    return "'" + value.replace("'", "''") + "'"


def quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def passwords_from_env(env: Mapping[str, str]) -> dict[Role, str]:
    return {role: env[name] for role, name in PASSWORD_ENV.items() if env.get(name)}


def plan(state: DatabaseState, passwords: Mapping[Role, str], *, reset_passwords: bool = False) -> list[Step]:
    """The statements that bring `state` to four login roles and the admin role's grants."""
    missing = [PASSWORD_ENV[role] for role in Role if _needs_password(state, role, reset_passwords) and not passwords.get(role)]
    if missing:
        raise BootstrapError(f"set {', '.join(missing)}: the roles need a password to log in")
    steps = [step for role in Role for step in _role_steps(state, role, passwords, reset_passwords)]
    return steps + _grant_steps(state)


def _needs_password(state: DatabaseState, role: Role, reset_passwords: bool) -> bool:
    current = state.roles.get(role)
    return current is None or not current.can_login or reset_passwords


def _role_steps(state: DatabaseState, role: Role, passwords: Mapping[Role, str], reset: bool) -> list[Step]:
    current = state.roles.get(role)
    bypass = role in BYPASSES_ROW_SECURITY
    password = f"PASSWORD {quote_literal(passwords[role])}" if _needs_password(state, role, reset) else ""
    if current is None:
        options = " ".join(part for part in ("LOGIN", "BYPASSRLS" if bypass else "", password) if part)
        return [Step(f"create role {role}", f"CREATE ROLE {quote_ident(role)} WITH {options}")]
    changes = [
        "LOGIN" if not current.can_login else "",
        "BYPASSRLS" if bypass and not current.bypass_rls else "",
        password,
    ]
    options = " ".join(part for part in changes if part)
    if not options:
        return []
    return [Step(f"update role {role}", f"ALTER ROLE {quote_ident(role)} WITH {options}")]


def _grant_steps(state: DatabaseState) -> list[Step]:
    admin = quote_ident(Role.ADMIN)
    steps = []
    # The migrations create the tables and the trusted citext extension as the admin role.
    if not state.admin_creates_in_database:
        database = quote_ident(state.database)
        steps.append(Step(f"grant CREATE on database {state.database} to {Role.ADMIN}",
                          f"GRANT CREATE ON DATABASE {database} TO {admin}"))  # fmt: skip
    if not (state.admin_uses_schema and state.admin_creates_in_schema):
        steps.append(Step(f"grant USAGE, CREATE on schema public to {Role.ADMIN}",
                          f"GRANT USAGE, CREATE ON SCHEMA public TO {admin}"))  # fmt: skip
    return steps


def read_state(connection: Connection) -> DatabaseState:
    rows = connection.execute(
        text("SELECT rolname, rolcanlogin, rolbypassrls FROM pg_roles WHERE rolname = ANY(:names)"),
        {"names": [str(role) for role in Role]},
    ).all()
    roles = {Role(name): RoleState(can_login=login, bypass_rls=bypass) for name, login, bypass in rows}
    database = connection.execute(text("SELECT current_database()")).scalar_one()
    if Role.ADMIN not in roles:
        return DatabaseState(database=database, roles=roles)
    grants = connection.execute(
        text(
            "SELECT has_database_privilege(:admin, current_database(), 'CREATE'),"
            " has_schema_privilege(:admin, 'public', 'USAGE'),"
            " has_schema_privilege(:admin, 'public', 'CREATE')"
        ),
        {"admin": str(Role.ADMIN)},
    ).one()
    return DatabaseState(database, roles, *grants)


def apply(connection: Connection, passwords: Mapping[Role, str], *, reset_passwords: bool = False) -> list[Step]:
    """Read, plan and run in the caller's transaction; returns what was done."""
    steps = plan(read_state(connection), passwords, reset_passwords=reset_passwords)
    for step in steps:
        # Sent as written: a password may hold `:name` or `%`, which bind-parameter parsing would rewrite.
        connection.exec_driver_sql(step.sql, execution_options={"no_parameters": True})
    return steps
