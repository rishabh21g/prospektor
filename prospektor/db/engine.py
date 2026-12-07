"""Async engine and session factory on psycopg 3, from `PROSPEKTOR_DATABASE_URL`."""

from functools import lru_cache
from typing import Any

from sqlalchemy import Connection, event, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import Session

from prospektor.config import get_settings
from prospektor.db.roles import Role, configured_role, connect_args

_DRIVER = "postgresql+psycopg://"
_BARE_SCHEMES = ("postgresql://", "postgres://")


def normalise_url(url: str) -> str:
    """Name the psycopg 3 driver when the URL has none, so a plain libpq URL works."""
    for scheme in _BARE_SCHEMES:
        if url.startswith(scheme):
            return _DRIVER + url[len(scheme) :]
    return url


def database_url() -> str:
    url = get_settings().database_url
    if not url:
        raise RuntimeError("PROSPEKTOR_DATABASE_URL is not set.")
    return normalise_url(url)


def startup_options(role: Role | str | None = None, statement_timeout_ms: int | None = None) -> dict[str, Any]:
    """What every connection starts with: the role to take, and how long one statement may run."""
    settings = [connect_args(role).get("options", "")]
    if statement_timeout_ms:
        settings.append(f"-c statement_timeout={int(statement_timeout_ms)}")
    joined = " ".join(setting for setting in settings if setting)
    return {"options": joined} if joined else {}


def create_engine(
    url: str | None = None, *, role: Role | str | None = None, statement_timeout_ms: int | None = None, **options: Any
) -> AsyncEngine:
    """`role` (else `PROSPEKTOR_DATABASE_ROLE`) is taken at connection start: for a superuser
    login standing in for a service's own role. A service that logs in as its role passes none.

    `statement_timeout_ms` is the API's: Postgres cancels a statement that runs, or waits on a
    lock, for longer. The workers and the scheduler pass none.
    """
    options.setdefault("pool_pre_ping", True)
    at_start = startup_options(role or configured_role(), statement_timeout_ms)
    if at_start:
        options["connect_args"] = {**options.get("connect_args", {}), **at_start}
    return create_async_engine(normalise_url(url) if url else database_url(), **options)


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    # Rows stay readable after commit: tasks send messages and publish events once committed.
    return async_sessionmaker(engine, expire_on_commit=False)


@lru_cache
def get_engine() -> AsyncEngine:
    """The process-wide engine. Create it inside the running event loop that will use it."""
    return create_engine()


@lru_cache
def get_session_factory() -> async_sessionmaker[AsyncSession]:
    return create_session_factory(get_engine())


_SET_ORG = text("SELECT set_config('app.org_id', :org_id, true)")


async def set_org(session: AsyncSession, org_id: str) -> None:
    """Scope the current transaction to one org: what the row-level-security policies read."""
    await session.execute(_SET_ORG, {"org_id": org_id})


class OrgSessions:
    """A session factory whose sessions scope every transaction they begin to one org.

    For code that opens several short transactions for one task or request: no statement can
    run before the scope is set, so none is refused or left empty by row-level security.
    """

    def __init__(self, sessions: async_sessionmaker[AsyncSession], org_id: str):
        self._sessions = sessions
        self.org_id = org_id

    def __call__(self, **options: Any) -> AsyncSession:
        session = self._sessions(**options)
        event.listen(session.sync_session, "after_begin", self._scope)
        return session

    def _scope(self, session: Session, transaction: Any, connection: Connection) -> None:
        connection.execute(_SET_ORG, {"org_id": self.org_id})


def org_sessions(sessions: async_sessionmaker[AsyncSession], org_id: str) -> OrgSessions:
    return OrgSessions(sessions, org_id)
