"""The four database roles and how a process becomes one of them.

In production each service logs in as its role through its own `PROSPEKTOR_DATABASE_URL`.
Where the only login is a superuser (a developer's database, the tests),
`PROSPEKTOR_DATABASE_ROLE` names the role to take at connection start instead.
"""

from enum import StrEnum
from typing import Any

from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import Connection, text


class Role(StrEnum):
    API = "prospektor_api"  # `api`: row-level security enforced
    WORKER = "prospektor_worker"  # `worker-search`, `worker-enrich`: enforced
    CRAWL = "prospektor_crawl"  # `worker-crawl`, `worker-browser`: no tenant table at all
    ADMIN = "prospektor_admin"  # `scheduler`, `migrate`, the import: bypasses row-level security


class RoleSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PROSPEKTOR_", extra="ignore")

    database_role: Role | None = None


def configured_role() -> Role | None:
    return RoleSettings().database_role


def connect_args(role: Role | str | None) -> dict[str, Any]:
    """Connection arguments that start every session as `role`; `RESET ROLE` returns to it too."""
    return {"options": f"-c role={Role(role)}"} if role else {}


# Partitions and later tables made by a superuser are handed to the admin role, which owns the
# schema in production and must own a table to add a partition to it.
_HAND_OVER = text("""
DO $$
DECLARE
    found record;
BEGIN
    IF current_user = 'prospektor_admin'
       OR NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'prospektor_admin') THEN
        RETURN;
    END IF;
    FOR found IN
        SELECT c.oid::regclass AS name FROM pg_class c
         WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r','p')
           AND c.relowner <> 'prospektor_admin'::regrole
    LOOP
        EXECUTE format('ALTER TABLE %s OWNER TO prospektor_admin', found.name);
    END LOOP;
END $$;
""")


def hand_tables_to_admin(connection: Connection) -> None:
    """Make `prospektor_admin` the owner of every table, once the role exists. Safe to repeat."""
    connection.execute(_HAND_OVER)
