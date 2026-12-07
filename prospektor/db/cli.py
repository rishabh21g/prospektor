"""`prospektor-admin db ...`: the commands the `migrate` service runs."""

import os
from typing import Annotated

import typer
from sqlalchemy import create_engine
from sqlalchemy.exc import DBAPIError, ProgrammingError
from sqlalchemy.pool import NullPool

from prospektor.db import bootstrap, migrate
from prospektor.db.engine import database_url as configured_url
from prospektor.db.engine import normalise_url

db_app = typer.Typer(no_args_is_help=True, help="Postgres schema migrations (v2).")

BOOTSTRAP_URL_ENV = "PROSPEKTOR_DB_BOOTSTRAP_URL"

DatabaseUrl = Annotated[
    str | None, typer.Option("--database-url", help="Defaults to PROSPEKTOR_DATABASE_URL.")
]
AdminUrl = Annotated[
    str | None,
    typer.Option("--admin-url", help=f"A superuser login. Defaults to {BOOTSTRAP_URL_ENV}, then PROSPEKTOR_DATABASE_URL."),
]


@db_app.command("bootstrap")
def db_bootstrap(
    admin_url: AdminUrl = None,
    reset_passwords: Annotated[
        bool, typer.Option("--reset-passwords", help="Set every role's password from PROSPEKTOR_DB_*_PASSWORD again.")
    ] = False,
) -> None:
    """Create the four login roles and the admin role's grants that are missing. Safe to repeat."""
    url = admin_url or os.environ.get(BOOTSTRAP_URL_ENV) or configured_url()
    engine = create_engine(normalise_url(url), poolclass=NullPool)
    try:
        with engine.begin() as connection:
            steps = bootstrap.apply(connection, bootstrap.passwords_from_env(os.environ), reset_passwords=reset_passwords)
    except bootstrap.BootstrapError as error:
        raise _fail(str(error)) from None
    except ProgrammingError as error:
        raise _fail(f"{error.orig}: bootstrap needs a superuser login ({BOOTSTRAP_URL_ENV} or --admin-url)") from None
    except DBAPIError as error:
        # The driver's message only: SQLAlchemy's own repeats the statement, and with it a role's password.
        raise _fail(f"bootstrap failed: {error.orig}") from None
    finally:
        engine.dispose()
    for step in steps:
        typer.echo(step.description)
    typer.echo("Roles and grants are in place.")


@db_app.command("upgrade")
def db_upgrade(revision: Annotated[str, typer.Argument()] = "head", database_url: DatabaseUrl = None) -> None:
    """Migrate the schema forward and create the upcoming monthly lead partitions."""
    migrate.upgrade(database_url, revision)
    typer.echo(f"Schema is at {revision}.")


@db_app.command("downgrade")
def db_downgrade(revision: Annotated[str, typer.Argument()], database_url: DatabaseUrl = None) -> None:
    """Migrate the schema back. A manual, reviewed action: it drops data."""
    migrate.downgrade(revision, database_url)
    typer.echo(f"Schema is at {revision}.")


def _fail(message: str) -> typer.Exit:
    typer.echo(message, err=True)
    return typer.Exit(1)
