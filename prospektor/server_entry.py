"""The server commands' entry points: each says how to install the `server` extra when it is missing.

The CLI and the MCP server need only the base install; the API, the workers, the scheduler and the
admin commands need `prospektor[server]` (Postgres, Redis, the task queue, FastAPI).
"""

import importlib
import sys
from importlib.util import find_spec

# One module of each distribution the extra adds that every server command imports.
SERVER_MODULES = ("fastapi", "sqlalchemy", "psycopg", "alembic", "redis", "taskiq", "argon2", "pydantic_settings")
INSTALL_HINT = "pip install 'prospektor[server]'  (or: uv sync --extra server)"


def missing_server_modules() -> list[str]:
    return [name for name in SERVER_MODULES if find_spec(name) is None]


def _run(command: str, target: str) -> None:
    if missing := missing_server_modules():
        sys.exit(f"{command} needs the server extra, which is not installed (missing: {', '.join(missing)}).\n"
                 f"Install it with: {INSTALL_HINT}")
    module, attribute = target.split(":")
    getattr(importlib.import_module(module), attribute)()


def api() -> None:
    _run("prospektor-api-v2", "prospektor.interfaces.api_v2.app:main")


def worker() -> None:
    _run("prospektor-worker", "prospektor.tasks.worker:main")


def scheduler() -> None:
    _run("prospektor-scheduler", "prospektor.workers.scheduler:main")


def admin() -> None:
    _run("prospektor-admin", "prospektor.admin_cli:app")
