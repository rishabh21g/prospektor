"""Operator commands: accounts, credits, searches and the schema, all in Postgres.

Run where the database login is `prospektor_admin` (the `scheduler` container in production): the
commands work across organisations, which row-level security refuses every other role.
"""

import typer

from prospektor.core.identity.cli import identity_app, key_app, org_app, user_app
from prospektor.db.cli import db_app
from prospektor.workers.cli import search_app, search_grant

app = typer.Typer(no_args_is_help=True, help="Operate a Prospektor deployment.")
credits_app = typer.Typer(no_args_is_help=True, help="Credits.")
credits_app.command("grant")(search_grant)

app.add_typer(org_app, name="org")
app.add_typer(user_app, name="user")
app.add_typer(key_app, name="key")
app.add_typer(credits_app, name="credits")
app.add_typer(search_app, name="search")
app.add_typer(db_app, name="db")
# The names the runbook used before the account commands moved to the top level.
app.add_typer(identity_app, name="identity", hidden=True)
