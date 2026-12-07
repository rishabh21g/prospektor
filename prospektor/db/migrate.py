"""Run the Alembic migrations from code, so `migrate` needs neither an ini file nor a checkout."""

from pathlib import Path
from typing import Any

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool

from prospektor.db.engine import database_url, normalise_url
from prospektor.db.partitions import ensure_upcoming_partitions, is_partition
from prospektor.db.roles import hand_tables_to_admin

MIGRATIONS_DIR = Path(__file__).parent / "migrations"


def include_name(name: str | None, type_: str, parent_names: dict[str, str | None]) -> bool:
    """Monthly and DEFAULT partitions are created outside the models; leave them out of a compare."""
    return not (type_ == "table" and name is not None and is_partition(name))


def include_object(obj: Any, name: str | None, type_: str, reflected: bool, compare_to: Any) -> bool:
    """Postgres also lists a foreign key to `leads` once per partition of `leads`; skip those copies."""
    if type_ == "foreign_key_constraint" and reflected:
        return not is_partition(obj.referred_table.name)
    return True


COMPARE_OPTIONS: dict[str, Any] = {
    "include_name": include_name,
    "include_object": include_object,
    "compare_type": True,
    "compare_server_default": True,
}


def alembic_config(url: str | None = None) -> Config:
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    config.attributes["url"] = url
    return config


def upgrade(url: str | None = None, revision: str = "head") -> None:
    """Migrate, then make sure this month's and the next three months' lead partitions exist.

    The new partitions go to `prospektor_admin` like every other table.
    """
    command.upgrade(alembic_config(url), revision)
    engine = create_engine(normalise_url(url) if url else database_url(), poolclass=NullPool)
    with engine.begin() as connection:
        ensure_upcoming_partitions(connection)
        hand_tables_to_admin(connection)
    engine.dispose()


def downgrade(revision: str, url: str | None = None) -> None:
    command.downgrade(alembic_config(url), revision)
