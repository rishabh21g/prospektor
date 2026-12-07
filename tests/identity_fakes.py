"""Fakes for the account services where no Postgres is available.

`ScriptedSessions` answers each SQL statement of `prospektor/core/identity` with rows a test
supplies, so the rules around the statements (order, branches, what is audited) run without a
database. It does not run SQL: the statements themselves are exercised by the Postgres-gated tests.
"""

from collections.abc import Callable, Iterable, Mapping
from types import SimpleNamespace
from typing import Any

from prospektor.core.identity import IdentitySettings

Script = Mapping[Any, Any]


def fast_settings(**overrides: Any) -> IdentitySettings:
    """Argon2 at its smallest, so a test hashes in a millisecond."""
    values = {"argon2_memory_kib": 8, "argon2_time_cost": 1, "argon2_wait_seconds": 2}
    return IdentitySettings(_env_file=None, **(values | overrides))


def row(**columns: Any) -> SimpleNamespace:
    return SimpleNamespace(**columns)


class Rows:
    def __init__(self, rows: Iterable[Any]):
        self._rows = list(rows)

    def __iter__(self):
        return iter(self._rows)

    def all(self) -> list[Any]:
        return self._rows

    def first(self) -> Any:
        return self._rows[0] if self._rows else None

    one_or_none = first
    scalar = first
    scalar_one_or_none = first

    def one(self) -> Any:
        return self._rows[0]

    scalar_one = one

    def scalars(self) -> "Rows":
        return self


class ScriptedDb:
    def __init__(self, owner: "ScriptedSessions"):
        self._owner = owner

    async def execute(self, statement: Any, params: Any = None) -> Rows:
        self._owner.log.append((statement, dict(params or {})))
        answer = self._owner.script.get(statement, ())
        return Rows(answer(params or {}) if callable(answer) else answer)

    def begin(self) -> "_Transaction":
        return _Transaction(self._owner)

    async def __aenter__(self) -> "ScriptedDb":
        return self

    async def __aexit__(self, kind: Any, error: Any, trace: Any) -> None:
        return None


class _Transaction:
    def __init__(self, owner: "ScriptedSessions"):
        self._owner = owner

    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, kind: Any, error: Any, trace: Any) -> None:
        self._owner.outcomes.append("rollback" if error else "commit")


class ScriptedSessions:
    """Stands in for an `async_sessionmaker`. `log` is every statement run, with its parameters."""

    def __init__(self, script: Script | None = None):
        self.script: dict[Any, Any] = dict(script or {})
        self.log: list[tuple[Any, dict[str, Any]]] = []
        self.outcomes: list[str] = []

    def __call__(self) -> ScriptedDb:
        return ScriptedDb(self)

    def ran(self, statement: Any) -> list[dict[str, Any]]:
        return [params for run, params in self.log if run is statement]

    def audited(self) -> list[str]:
        """The `action` of every audit row written, in order."""
        actions = []
        for statement, _ in self.log:
            table = getattr(getattr(statement, "table", None), "name", None)
            if table == "audit_log":
                actions.append(statement.compile().params["action"])
        return actions


def answers(known: Mapping[str, Any], key: str) -> Callable[[Mapping[str, Any]], list[Any]]:
    """Rows for the parameter `key` when it names something in `known`, none otherwise."""
    return lambda params: [known[params[key]]] if params.get(key) in known else []
