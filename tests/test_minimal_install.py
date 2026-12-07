"""The CLI and the MCP server run on the base install: nothing they import needs the `server` extra."""

import subprocess
import sys
import textwrap

import pytest

from prospektor import server_entry

# The top-level modules of the `server` extra that the base install does not bring in some other way.
SERVER_ONLY = ("fastapi", "sqlalchemy", "psycopg", "psycopg_pool", "alembic", "redis", "taskiq", "taskiq_redis",
               "argon2", "pydantic_settings", "ulid")  # fmt: skip

BLOCKED_IMPORT = textwrap.dedent(
    """
    import importlib, sys
    blocked = set(sys.argv[1].split(","))

    class Blocker:
        def find_spec(self, name, path=None, target=None):
            if name.split(".")[0] in blocked:
                raise ImportError(f"{name} is in the server extra")

    sys.meta_path.insert(0, Blocker())
    for module in sys.argv[2:]:
        importlib.import_module(module)
    """
)


def _import_without_server(*modules: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-c", BLOCKED_IMPORT, ",".join(SERVER_ONLY), *modules],
        capture_output=True, text=True, timeout=60, check=False,
    )  # fmt: skip


@pytest.mark.parametrize(
    "module", ["prospektor.cli", "prospektor.interfaces.mcp_server", "prospektor.pipeline.local", "prospektor.core.pipeline"]
)
def test_the_local_entry_points_import_without_the_server_extra(module: str) -> None:
    result = _import_without_server(module)
    assert result.returncode == 0, result.stderr


def test_the_blocker_does_block_a_server_module() -> None:
    result = _import_without_server("prospektor.interfaces.api_v2.app")
    assert result.returncode != 0 and "server extra" in result.stderr


def test_a_server_command_without_the_extra_names_the_install(monkeypatch, capsys) -> None:
    monkeypatch.setattr(server_entry, "find_spec", lambda name: None if name == "fastapi" else object())
    with pytest.raises(SystemExit) as stopped:
        server_entry.api()
    message = str(stopped.value.code)
    assert "prospektor[server]" in message and "fastapi" in message
