"""One organisation cannot read or affect another.

Two halves. The first needs nothing: it reads the storage code itself and shows that every function
handed a database session is also handed the org, and that every statement it sends about a tenant
table names `org_id`. The second needs `PROSPEKTOR_TEST_DATABASE_URL`: the real app as
`prospektor_api`, two organisations, and one case per mounted route, generated from the route table
so that a new route without a case fails here.
"""

import ast
import asyncio
import importlib
import inspect
import pkgutil
import re
import secrets
import types
import typing
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import httpx
import pytest
import pytest_asyncio
from api_v2_fixtures import (
    ORIGIN,
    Clock,
    Sent,
    bare_app,
    declared_access,
    lead,
    make_settings,
    mounted_routes,
)
from identity_fakes import fast_settings
from sqlalchemy import Table, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.sql import visitors
from sqlalchemy.sql.dml import Insert
from sqlalchemy.sql.elements import TextClause

import prospektor.core.identity
import prospektor.storage
from prospektor.core import ids
from prospektor.core.identity import Identity
from prospektor.core.identity.mail import MemoryMailer
from prospektor.core.principal import Principal
from prospektor.core.ratelimit import MemoryRateLimiter
from prospektor.db import models
from prospektor.db.base import Base
from prospektor.db.engine import create_engine, create_session_factory
from prospektor.interfaces.api_v2.app import create_app
from prospektor.interfaces.api_v2.resources import Resources, deployment_of
from prospektor.storage.idempotency import MemoryIdempotencyStore
from prospektor.storage.leads import PgLeads
from prospektor.storage.objects import LinkSigner, LocalObjectStore
from prospektor.storage.redis import MemoryCoordination

pytestmark = pytest.mark.asyncio

V2 = "/api/v2"
PACKAGES = (prospektor.storage, prospektor.core.identity)
API_SOURCES = Path(prospektor.__file__).parent / "interfaces" / "api_v2"

TABLE_OF = {mapper.class_.__name__: mapper.local_table.name for mapper in Base.registry.mappers}
ALL_TABLES = set(Base.metadata.tables)
TENANT_TABLES = {name for name, table in Base.metadata.tables.items() if "org_id" in table.c}
# No `org_id` column: the account tables and the caches every organisation shares.
SHARED_TABLES = {
    "users": "an account belongs to a person, who may be in several organisations",
    "sessions": "a session belongs to a user; its active org is checked against `memberships` on every request",
    "orgs": "the organisation itself, addressed by its own id",
    "site_cache": "crawled public pages, shared; customer-key data never enters it",
    "verification_cache": "email verification results, shared",
    "email_finder_cache": "email finder results, shared",
    "geocode_cache": "geocoder answers, shared",
    "source_snapshots": "bulk source releases, platform data",
}

# Whole modules that work across organisations by design. None is imported by the API (tested below).
CROSS_ORG_MODULES = {
    "prospektor.storage.caches": "the shared caches: no org column",
    "prospektor.storage.sweeps": "the scheduler's sweeps act on every org's searches, as `prospektor_worker`",
    "prospektor.storage.task_store": "the task protocol addresses a task by its id and lease, as a worker role",
    "prospektor.storage.suppression_purge": "the scheduler's purge for the global list reaches every org, as `prospektor_admin`",
    "prospektor.storage.org_purge": "the scheduler's purge of orgs deleted 30 days ago, as `prospektor_admin`; every "
    "statement names the one org it purges (`tests/test_org_purge.py`)",
    "prospektor.storage.sync_routing": "an inbound webhook names a vendor account, and the scheduler polls every org's "
    "connections: ids only, and what follows runs scoped to one org (`tests/test_integration_inbound.py`)",
    "prospektor.core.identity.users": "the `users` table has no org; `everyone` is the operator's listing",
    "prospektor.core.identity.sessions": "the `sessions` table has no org",
    "prospektor.core.identity.tokens": "a token is found by its secret's hash, before any org is known",
    "prospektor.core.identity.cli": "the operator's command line, as `prospektor_admin`",
    "prospektor.core.identity.platform": "the platform admin's listings of every user and org: account "
    "tables only, behind `/admin/*`; `searches` is counted one org at a time, in a transaction scoped to it",
}
WORKER_ONLY = (
    "prospektor.storage.sweeps",
    "prospektor.storage.task_store",
    "prospektor.storage.suppression_purge",
    "prospektor.storage.org_purge",
    "prospektor.storage.sync_routing",
)

# Single functions handed a session and no org, each with the reason.
NO_ORG_ARGUMENT = {
    "prospektor.storage.exports.email_verified": "reads `users` by the caller's own user id",
    "prospektor.storage.search_reads.email_verified": "reads `users` by the caller's own user id",
    "prospektor.storage.search_reads.lead_partition_ready": "reads the catalogue, no tenant table",
    "prospektor.storage.exports.sweep_open": "scheduler: resends or fails stalled exports of every org",
    "prospektor.storage.exports.due_for_expiry": "scheduler: expires files of every org",
    "prospektor.storage.exports.mark_expired": "scheduler: expires files of every org",
    "prospektor.storage.searches.load_search": "worker: a task names its search; the session is already org-scoped",
    "prospektor.storage.suppression_store.open_removal_request": "public endpoint: the global list, no org",
    "prospektor.storage.suppression_store.confirm_removal": "public endpoint: the global list, no org",
    "prospektor.storage.share_links.by_token": "public page: a share link is found by its token's hash, which is "
    "how the org becomes known (tests/test_api_v2_share_links.py)",
    "prospektor.core.identity.api_keys.authenticate": "finds the key by its hash: this is how the org becomes known",
    "prospektor.core.identity.invitations.offer": "finds the invitation by its secret's hash",
    "prospektor.core.identity.invitations.accept": "finds the invitation by its secret's hash",
    "prospektor.core.identity.orgs.create": "creates the org",
    "prospektor.core.identity.orgs.create_unowned": "creates the org (operator)",
    "prospektor.core.identity.orgs.find": "operator lookup by id or name",
    "prospektor.core.identity.orgs.everything": "operator listing",
    "prospektor.core.identity.orgs.held_grant_org": "a user's own orgs, by user id",
    "prospektor.core.identity.orgs.memberships": "a user's own memberships, by user id",
    "prospektor.core.identity.orgs.home": "a user's own first org, by user id",
    "prospektor.core.identity.orgs.release_ownerships": "a user's own memberships, by user id",
}

# Statements about a tenant table with no `org_id` in them, by the function that sends them.
_CHILD_ROWS = (
    "worker port: contacts are addressed by the id of a lead just read or locked under the org predicate "
    "(`_lock`), in a session row-level security scopes"
)
NO_ORG_PREDICATE = {
    "prospektor.storage.exports.sweep_open": "scheduler, every org",
    "prospektor.storage.exports.due_for_expiry": "scheduler, every org",
    "prospektor.storage.exports.mark_expired": "scheduler, every org; by export ids it just read",
    "prospektor.core.identity.invitations.offer": "the invitation is found by its secret's hash",
    "prospektor.core.identity.invitations.accept": "the invitation is found by its secret's hash",
    "prospektor.storage.leads.PgLeads.get": _CHILD_ROWS,
    "prospektor.storage.leads.PgLeads.list": _CHILD_ROWS,
    "prospektor.storage.leads.PgLeads.set_contacts": _CHILD_ROWS,
    "prospektor.storage.leads.PgLeads.set_emails": _CHILD_ROWS,
    "prospektor.storage.leads.PgLeads.remove_emails": _CHILD_ROWS,
    "prospektor.storage.searches.SearchRepo.fail": "settles through `core/credits`, which locks the search by id",
    "prospektor.storage.searches.load_search": "worker: by search id, in a session scoped to the task's org",
    "prospektor.storage.suppression_store.open_removal_request": "an `auth_tokens` row with no org: a public request",
}


# Reading the storage code


@dataclass(frozen=True)
class Function:
    module: str
    name: str  # `page`, or `PgLeads.add`
    call: Callable[..., Any]
    owner: type | None

    @property
    def path(self) -> str:
        return f"{self.module}.{self.name}"

    @property
    def parameters(self) -> list[str]:
        return list(inspect.signature(self.call).parameters)

    @property
    def owner_parameters(self) -> list[str]:
        if self.owner is None or "__init__" not in vars(self.owner):
            return []
        return list(inspect.signature(self.owner.__init__).parameters)

    @property
    def takes_session(self) -> bool:
        return bool({"session", "db"} & (set(self.parameters) | set(self.owner_parameters)))

    @property
    def takes_org(self) -> bool:
        names = set(self.parameters) | set(self.owner_parameters)
        # `principal`, `actor` and `context` carry the caller's org.
        return any("org" in name for name in names) or bool(names & {"principal", "actor", "context"})


def storage_modules() -> Iterator[types.ModuleType]:
    for package in PACKAGES:
        for found in pkgutil.iter_modules(package.__path__):
            yield importlib.import_module(f"{package.__name__}.{found.name}")


def storage_functions() -> list[Function]:
    """Every function and method defined in the storage and account modules."""
    functions = []
    for module in storage_modules():
        for name, value in vars(module).items():
            if inspect.isfunction(value) and value.__module__ == module.__name__:
                functions.append(Function(module.__name__, name, value, None))
            elif inspect.isclass(value) and value.__module__ == module.__name__:
                for method_name, method in vars(value).items():
                    if inspect.isfunction(method) and method_name != "__init__":
                        functions.append(Function(module.__name__, f"{name}.{method_name}", method, value))
    return functions


def _public(function: Function) -> bool:
    return not function.name.rpartition(".")[2].startswith("_")


async def test_the_table_lists_cover_the_schema() -> None:
    assert TENANT_TABLES | set(SHARED_TABLES) == ALL_TABLES
    assert TENANT_TABLES.isdisjoint(SHARED_TABLES)
    assert {"searches", "leads", "lead_contacts", "lists", "exports", "api_keys", "suppression_entries"} <= TENANT_TABLES


async def test_every_function_handed_a_session_is_handed_the_org() -> None:
    functions = [function for function in storage_functions() if function.takes_session and _public(function)]
    assert len(functions) > 150
    without = {function.path for function in functions if not function.takes_org and function.module not in CROSS_ORG_MODULES}

    assert without == set(NO_ORG_ARGUMENT), f"new: {sorted(without - set(NO_ORG_ARGUMENT))}, stale: {sorted(set(NO_ORG_ARGUMENT) - without)}"
    assert set(CROSS_ORG_MODULES) <= {module.__name__ for module in storage_modules()}


def _imports(source: Path) -> set[str]:
    found = set()
    for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom) and node.module:
            found |= {node.module} | {f"{node.module}.{alias.name}" for alias in node.names}
        elif isinstance(node, ast.Import):
            found |= {alias.name for alias in node.names}
    return found


async def test_the_api_imports_no_module_that_works_across_orgs_as_a_worker() -> None:
    for source in API_SOURCES.rglob("*.py"):
        assert not _imports(source) & set(WORKER_ONLY), source.name


# Every statement, as sent


class Answer:
    """What a statement answers with: nothing at all, or one row of anything."""

    def __init__(self, found: bool):
        self.found = found
        self.rowcount = 1 if found else 0

    def _one(self) -> Any:
        return MagicMock() if self.found else None

    def scalar(self) -> Any:
        return self._one()

    scalar_one_or_none = first = one_or_none = scalar

    def scalar_one(self) -> Any:
        return MagicMock() if self.found else 0

    one = scalar_one

    def all(self) -> list[Any]:
        return [MagicMock()] if self.found else []

    fetchall = all

    def scalars(self) -> "Answer":
        return self

    mappings = unique = scalars

    def __iter__(self) -> Iterator[Any]:
        return iter(self.all())


class _Block:
    async def __aenter__(self) -> "_Block":
        return self

    async def __aexit__(self, *error: Any) -> bool:
        return False


class RecordingSession:
    """Stands where an `AsyncSession` would and keeps every statement it is given."""

    def __init__(self, found: bool):
        self.found = found
        self.statements: list[Any] = []
        # What `Lane` asks for, to scope each transaction once.
        self.sync_session = types.SimpleNamespace(get_transaction=lambda: self)

    async def execute(self, statement: Any, *args: Any, **kwargs: Any) -> Answer:
        self.statements.append(statement)
        return Answer(self.found)

    async def scalar(self, statement: Any, *args: Any, **kwargs: Any) -> Any:
        return (await self.execute(statement)).scalar()

    async def scalars(self, statement: Any, *args: Any, **kwargs: Any) -> Answer:
        return await self.execute(statement)

    async def get(self, model: Any, ident: Any, **kwargs: Any) -> Any:
        self.statements.append(("get", model))
        return Answer(self.found).scalar()

    def add(self, row: Any) -> None:
        self.statements.append(("add", row))

    def add_all(self, rows: Any) -> None:
        for row in rows:
            self.add(row)

    async def flush(self, *args: Any) -> None: ...

    async def refresh(self, *args: Any) -> None: ...

    async def delete(self, row: Any) -> None:
        self.statements.append(("delete", row))

    def begin(self) -> _Block:
        return _Block()

    begin_nested = begin

    def in_transaction(self) -> bool:
        return True


_NOW = datetime(2026, 10, 4, tzinfo=UTC)
_BY_NAME: dict[str, Any] = {
    "org_id": "org_a",
    "values": ["info@example.com", "example.com"],
    "limit": 10,
    "now": _NOW,
    "role": "admin",
    "inviter_role": "owner",
    "kind": "email",
    "email": "ada@example.com",
    "hashed": bytes(32),
    "principal": Principal(kind="user", org_id="org_a", user_id="usr_a", role="owner", session_id="sess_a"),
    "leads": [lead("r1", website="https://example.com", emails=("info@example.com",))],
}


def _sample(name: str, annotation: Any, session: RecordingSession) -> Any:
    """A plausible argument for a parameter, from its name and annotation."""
    if name in ("session", "db"):
        return session
    if name in _BY_NAME:
        return _BY_NAME[name]
    origin, arguments = typing.get_origin(annotation), typing.get_args(annotation)
    if origin in (typing.Union, types.UnionType):
        present = [argument for argument in arguments if argument is not type(None)]
        return _sample(name, present[0], session)
    if origin is typing.Literal:
        return arguments[0]
    if origin is tuple:
        return tuple(_sample(name, argument, session) for argument in arguments if argument is not Ellipsis)
    if origin is not None and origin is not dict and hasattr(origin, "__iter__"):
        return [_sample(name, arguments[0] if arguments else str, session)]
    simple = {str: name, int: 1, bool: session.found, float: 1.0, datetime: _NOW, timedelta: timedelta(hours=1)}
    if annotation in simple:
        return simple[annotation]
    if inspect.isclass(annotation) and hasattr(annotation, "model_fields"):
        try:
            return annotation()
        except Exception:
            fields = {key: _sample(key, info.annotation, session) for key, info in annotation.model_fields.items()}
            try:
                return annotation(**fields)
            except Exception:
                return annotation.model_construct(**fields)
    return MagicMock()


def _arguments(call: Callable[..., Any], session: RecordingSession) -> dict[str, Any]:
    try:
        hints = typing.get_type_hints(call)
    except Exception:
        hints = {}
    return {
        name: _sample(name, hints.get(name), session)
        for name, parameter in inspect.signature(call).parameters.items()
        if name != "self" and parameter.kind not in (parameter.VAR_POSITIONAL, parameter.VAR_KEYWORD)
    }


async def statements_of(function: Function) -> list[Any]:
    """What the function sends when nothing is found and when something is. Its own errors end a run early."""
    sent: list[Any] = []
    for found in (False, True):
        session = RecordingSession(found)
        try:
            if function.owner is None:
                await _maybe(function.call(**_arguments(function.call, session)))
            else:
                owner = function.owner(**_arguments(function.owner.__init__, session))
                await _maybe(function.call(owner, **_arguments(function.call, session)))
        except Exception:  # noqa: S110  (a fake row was not what the code needed; what was sent is kept)
            pass
        sent += session.statements
    return sent


async def _maybe(value: Any) -> Any:
    return await value if inspect.isawaitable(value) else value


def _sql(statement: Any) -> tuple[set[str], str, bool]:
    """The tables a statement names, its SQL as Postgres gets it, and whether it inserts."""
    if isinstance(statement, tuple):  # `session.add(row)`, `session.get(Model, id)`, `session.delete(row)`
        how, row = statement
        table = getattr(row, "__tablename__", None)
        columns = "org_id" if how == "add" and getattr(row, "org_id", None) is not None else ""
        return ({table} if table else set()), f"<{how} {table}> {columns}", how == "add"
    if isinstance(statement, TextClause | str):
        sql = str(statement)
        return {name for name in ALL_TABLES if re.search(rf"\b{name}\b", sql)}, sql, bool(re.match(r"\s*INSERT", sql, re.I))
    tables = {element.name for element in visitors.iterate(statement) if isinstance(element, Table)}
    return tables, str(statement.compile(dialect=postgresql.dialect())), isinstance(statement, Insert)


def names_the_org(sql: str, inserts: bool) -> bool:
    """`org_id` among the inserted columns, or in what restricts the rows: not merely among those returned."""
    if inserts or sql.startswith("<"):
        return "org_id" in sql
    body = " ".join(sql.split()).split(" RETURNING ")[0]
    head, where, rest = body.partition(" WHERE ")
    if re.match(r"\s*(WITH|SELECT)", body, re.I):
        # Joins restrict too: everything after the first FROM counts.
        return "org_id" in body.partition("FROM")[2]
    return bool(where) and "org_id" in rest


async def test_the_org_check_reads_predicates_not_column_lists() -> None:
    assert names_the_org("SELECT leads.id FROM leads WHERE leads.org_id = %(org_id_1)s", False)
    assert not names_the_org("SELECT leads.id, leads.org_id FROM leads WHERE leads.id = %(id_1)s", False)
    assert not names_the_org("UPDATE leads SET name=%(name)s WHERE leads.id = %(id_1)s RETURNING leads.org_id", False)
    assert not names_the_org("DELETE FROM leads", False)
    assert names_the_org("DELETE FROM leads WHERE leads.org_id = %(org_id_1)s AND leads.id = %(id_1)s", False)
    assert names_the_org("INSERT INTO lists (id, org_id, name) VALUES (%(id)s, %(org_id)s, %(name)s)", True)
    assert not names_the_org("INSERT INTO lists (id, name) VALUES (%(id)s, %(name)s)", True)


async def test_every_statement_about_a_tenant_table_names_the_org() -> None:
    functions = [function for function in storage_functions() if function.takes_session]
    driven, unscoped = 0, set()
    for function in functions:
        sent = await statements_of(function)
        driven += bool(sent)
        if function.module in CROSS_ORG_MODULES:
            continue
        for statement in sent:
            tables, sql, inserts = _sql(statement)
            if tables & TENANT_TABLES and not names_the_org(sql, inserts):
                unscoped.add(function.path)

    # The harness must keep reaching most of the code, or this test proves nothing.
    assert driven >= 150, driven
    assert unscoped == set(NO_ORG_PREDICATE), f"new: {sorted(unscoped - set(NO_ORG_PREDICATE))}"


def _api_storage_calls() -> set[str]:
    """`module.function` for every storage or account function the API's own modules name."""
    modules = {module.__name__: module for module in storage_modules()}
    called = set()
    for source in API_SOURCES.rglob("*.py"):
        tree = ast.parse(source.read_text(encoding="utf-8"))
        aliases: dict[str, str] = {}
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom) or not node.module:
                continue
            for alias in node.names:
                if f"{node.module}.{alias.name}" in modules:
                    aliases[alias.asname or alias.name] = f"{node.module}.{alias.name}"
                elif node.module in modules and inspect.isfunction(getattr(modules[node.module], alias.name, None)):
                    called.add(f"{node.module}.{alias.name}")
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in aliases:
                module = aliases[node.value.id]
                if inspect.isfunction(getattr(modules[module], node.attr, None)):
                    called.add(f"{module}.{node.attr}")
    return called


# Called by the API, yet the harness cannot make them send a statement: each is covered where named.
NOT_DRIVEN = {
    "prospektor.storage.suppression_store.confirm_removal": "refuses a made-up token before any statement; "
    "the global list has no org (tests/test_api_v2_suppression.py)",
}


async def test_every_storage_function_the_api_calls_is_driven_and_scoped() -> None:
    by_path = {function.path: function for function in storage_functions()}
    called = _api_storage_calls()
    assert len(called) > 60

    silent = set()
    for path in sorted(called):
        function = by_path[path]
        if not function.takes_session:
            continue
        assert function.takes_org or path in NO_ORG_ARGUMENT or function.module in CROSS_ORG_MODULES, path
        if not await statements_of(function):
            silent.add(path)
    assert silent == set(NOT_DRIVEN), f"not driven: {sorted(silent - set(NOT_DRIVEN))}"


# The same, read from the source: nothing escapes the harness

_SQLISH = re.compile(r"\b(SELECT|UPDATE|DELETE|INSERT|FROM|JOIN)\b")
_TENANT_MODELS = {name for name, table in TABLE_OF.items() if table in TENANT_TABLES}


def _mentions(
    node: ast.AST, constants: dict[str, tuple[set[str], bool]], scoped_methods: frozenset[str] = frozenset()
) -> tuple[set[str], bool]:
    """The tenant tables a piece of code names, and whether it names the org: itself, or through a
    method of its own class that does (`self._mine(search_id)`)."""
    tables: set[str] = set()
    org = False
    for child in ast.walk(node):
        if isinstance(child, ast.Attribute):
            if child.attr in _TENANT_MODELS and isinstance(child.value, ast.Name) and child.value.id == "models":
                tables.add(TABLE_OF[child.attr])
            org = org or "org" in child.attr or child.attr in scoped_methods
        elif isinstance(child, ast.Name):
            if child.id in _TENANT_MODELS:
                tables.add(TABLE_OF[child.id])
            if child.id in constants:
                tables |= constants[child.id][0]
                org = org or constants[child.id][1]
            org = org or "org" in child.id
        elif isinstance(child, ast.keyword | ast.arg):
            org = org or "org" in (child.arg or "")
        elif isinstance(child, ast.Constant) and isinstance(child.value, str) and _SQLISH.search(child.value):
            tables |= {name for name in TENANT_TABLES if re.search(rf"\b{name}\b", child.value)}
            org = org or "org_id" in child.value
    return tables, org


def _unscoped_in_source(module: types.ModuleType) -> set[str]:
    tree = ast.parse(inspect.getsource(module))
    constants: dict[str, tuple[set[str], bool]] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign | ast.AnnAssign) and node.value is not None:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    constants[target.id] = _mentions(node.value, constants)
    found = set()

    def visit(body: list[ast.stmt], prefix: str) -> None:
        functions = [node for node in body if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)]
        # Inside a class, a method that calls a scoped method is scoped: repeat until nothing changes.
        scoped: frozenset[str] = frozenset()
        while prefix:
            grown = frozenset(node.name for node in functions if _mentions(node, constants, scoped)[1])
            if grown == scoped:
                break
            scoped = grown
        for node in functions:
            tables, org = _mentions(node, constants, scoped)
            if tables and not org:
                found.add(f"{module.__name__}.{prefix}{node.name}")
        for node in body:
            if isinstance(node, ast.ClassDef):
                visit(node.body, f"{prefix}{node.name}.")

    visit(tree.body, "")
    return found


# Functions that name a tenant table and never the org, read from the source. Either they build no
# statement of their own (a column picked for a query that is scoped where it is built), or they are
# the worker's, whose session is already scoped and whose search was loaded under that scope.
UNSCOPED_IN_SOURCE = {
    "prospektor.storage.credit_reads._dimension": "picks a column for `usage`, which names the org",
    "prospektor.storage.lead_reads._sort_value": "picks a column for `page`, which names the org",
    "prospektor.storage.leads._lead": "turns a row into a `Lead`: no statement",
    "prospektor.storage.searches.search_params": "reads a row it is given: no statement",
    "prospektor.storage.searches.search_of": "reads a row it is given: no statement",
    "prospektor.storage.searches.load_search": "worker: by search id, in a session scoped to the task's org",
    "prospektor.storage.suppression_store.confirm_removal": "public: the token is found by its hash; no org",
}


async def test_no_function_names_a_tenant_table_without_naming_the_org() -> None:
    unscoped: set[str] = set()
    for module in storage_modules():
        if module.__name__ not in CROSS_ORG_MODULES:
            unscoped |= _unscoped_in_source(module)
    listed = set(UNSCOPED_IN_SOURCE) | set(NO_ORG_PREDICATE)
    assert unscoped <= listed, f"new: {sorted(unscoped - listed)}"
    assert set(UNSCOPED_IN_SOURCE) <= unscoped, f"stale: {sorted(set(UNSCOPED_IN_SOURCE) - unscoped)}"


# One case per mounted route
#
# Every case is asked by organisation B, with its owner's session and with its read-write key, about
# organisation A's records. What it must get is one of:
#
#   not_found  404 `not_found`, exactly as for a record that does not exist; never 403, never 200
#   empty      200 with no rows: a filter naming A's record selects nothing
#   nothing    200 `{"matched": 0, "affected": 0}`: a selection of A's leads names none of B's
#   unblocked  200 with nothing blocked: A's suppression list does not apply to B
#   refused    422: the field is refused for every caller, so it cannot reach A's record
#   own        200 holding nothing of A's
#
# and after all of them every row of A is byte for byte what it was.


@dataclass
class Tenant:
    org_id: str
    org_name: str
    user_id: str  # the owner
    email: str
    session_id: str
    member_id: str
    invitation_id: str
    key_id: str
    search_id: str
    lead_ids: list[str]
    lead_names: list[str]
    list_id: str
    list_name: str
    export_id: str
    entry_id: str
    suppressed: str
    connection_id: str
    run_id: str
    source_key_id: str  # the connection holding its Google Places key
    share_link_id: str
    icp_job_id: str  # an "ICP from website" job, kept in Redis
    browser: Any = None  # the owner, signed in
    program: Any = None  # a key with `read` and `write`

    @property
    def lead_id(self) -> str:
        return self.lead_ids[0]

    @property
    def markers(self) -> list[str]:
        """Strings that appear in a response only if it holds something of this organisation's."""
        records = [self.org_id, self.org_name, self.user_id, self.email, self.session_id, self.member_id]
        records += [self.invitation_id, self.key_id, self.search_id, self.list_id, self.list_name, self.export_id]
        records += [self.connection_id, self.run_id, self.source_key_id, self.share_link_id, self.icp_job_id]
        return records + self.lead_ids + self.lead_names + [self.suppressed]


Build = Callable[[Tenant, Tenant], dict[str, Any]]


def _none(a: Tenant, b: Tenant) -> dict[str, Any]:
    return {}


def theirs(**names: str) -> Build:
    """`theirs(search_id="search_id")`: the named attributes of organisation A."""
    return lambda a, b: {name: getattr(a, attribute) for name, attribute in names.items()}


def mine(**names: str) -> Build:
    return lambda a, b: {name: getattr(b, attribute) for name, attribute in names.items()}


@dataclass(frozen=True)
class Case:
    expect: str
    path: Build = _none
    query: Build = _none
    json: Build | None = None


def _selection_of_their_leads(a: Tenant, b: Tenant) -> dict[str, Any]:
    return {"selection": {"ids": a.lead_ids}}


def _usage_window(a: Tenant, b: Tenant) -> dict[str, Any]:
    today = datetime.now(UTC).date()
    return {"from": (today - timedelta(days=7)).isoformat(), "to": today.isoformat()}


def _search_with_their_list(a: Tenant, b: Tenant) -> dict[str, Any]:
    return {"category": "dentist", "region": "Sydney", "list_id": a.list_id}


Key = tuple[str, str]
SEARCH, LEAD, LIST, EXPORT = (theirs(**{name: name}) for name in ("search_id", "lead_id", "list_id", "export_id"))
CONNECTION, RUN = theirs(connection_id="connection_id"), theirs(run_id="run_id")
# A source is addressed by its connector's name, the same for every organisation, and what a route
# reads or writes is the caller's own row. So A's records cannot be named at all: the nearest thing,
# the id of the connection that holds A's key, is no source. B asking about the source itself must
# be told only of B's own state, while A has an acknowledgement and a key on the same source.
NOT_A_SOURCE = theirs(name="source_key_id")
ACKNOWLEDGED_SOURCE = "google_places"


def _source(a: Tenant, b: Tenant) -> dict[str, Any]:
    return {"name": ACKNOWLEDGED_SOURCE}


CASES: dict[Key, list[Case]] = {
    # Auth and account
    ("GET", "/auth/session"): [Case("own")],
    ("GET", "/auth/sessions"): [Case("own")],
    ("DELETE", "/auth/sessions/{}"): [Case("not_found", theirs(session_id="session_id"))],
    ("POST", "/auth/switch-org"): [Case("not_found", json=theirs(org_id="org_id"))],
    ("GET", "/me"): [Case("own")],
    # Organisation and members
    ("GET", "/org"): [Case("own")],
    ("GET", "/org/members"): [Case("own")],
    ("PATCH", "/org/members/{}"): [Case("not_found", theirs(user_id="member_id"), json=lambda a, b: {"role": "admin"})],
    ("DELETE", "/org/members/{}"): [Case("not_found", theirs(user_id="member_id"))],
    ("GET", "/org/invitations"): [Case("own")],
    ("DELETE", "/org/invitations/{}"): [Case("not_found", theirs(invitation_id="invitation_id"))],
    ("GET", "/org/audit-log"): [Case("own"), Case("empty", query=theirs(actor_id="user_id"))],
    # API keys
    ("GET", "/api-keys"): [Case("own")],
    ("PATCH", "/api-keys/{}"): [Case("not_found", theirs(key_id="key_id"), json=lambda a, b: {"label": "taken"})],
    ("DELETE", "/api-keys/{}"): [Case("not_found", theirs(key_id="key_id"))],
    # Searches
    ("GET", "/searches"): [Case("own"), Case("empty", query=theirs(created_by="user_id"))],
    # `list_id` is refused for everyone until the pipeline can fill a list, so it reaches no list.
    ("POST", "/searches"): [Case("refused", json=_search_with_their_list)],
    ("POST", "/searches/estimate"): [Case("refused", json=_search_with_their_list)],
    ("GET", "/searches/{}"): [Case("not_found", SEARCH)],
    ("POST", "/searches/{}/cancel"): [Case("not_found", SEARCH, json=lambda a, b: {"keep_results": False})],
    ("DELETE", "/searches/{}"): [Case("not_found", SEARCH)],
    ("GET", "/searches/{}/events"): [Case("not_found", SEARCH)],
    ("GET", "/searches/{}/leads"): [
        Case("not_found", SEARCH),
        Case("empty", mine(search_id="search_id"), query=theirs(list_id="list_id")),
    ],
    ("GET", "/searches/{}/export.csv"): [
        Case("not_found", SEARCH),
        Case("own", mine(search_id="search_id"), query=theirs(list_id="list_id")),
    ],
    # Leads
    ("GET", "/leads"): [
        Case("own"),
        Case("empty", query=theirs(search_id="search_id")),
        Case("empty", query=theirs(list_id="list_id")),
    ],
    ("GET", "/leads/{}"): [Case("not_found", LEAD)],
    ("DELETE", "/leads/{}"): [Case("not_found", LEAD)],
    ("POST", "/leads/bulk"): [
        Case("nothing", json=lambda a, b: {"action": "delete", "selection": {"ids": a.lead_ids}}),
        Case("nothing", json=lambda a, b: {"action": "suppress", "selection": {"ids": a.lead_ids}}),
        Case("nothing", json=lambda a, b: {"action": "delete", "selection": {"filter": {"search_id": a.search_id}}}),
        Case("nothing", json=lambda a, b: {"action": "delete", "selection": {"filter": {"list_id": a.list_id}}}),
        Case("not_found", json=lambda a, b: {"action": "add_to_list", "list_id": a.list_id, "selection": {"ids": b.lead_ids}}),
    ],
    # Lists
    ("GET", "/lists"): [Case("own")],
    ("GET", "/lists/{}"): [Case("not_found", LIST)],
    ("PATCH", "/lists/{}"): [Case("not_found", LIST, json=lambda a, b: {"name": "Taken"})],
    ("DELETE", "/lists/{}"): [Case("not_found", LIST)],
    ("POST", "/lists/{}/leads"): [
        Case("not_found", LIST, json=_selection_of_their_leads),
        Case("nothing", mine(list_id="list_id"), json=_selection_of_their_leads),
        Case("nothing", mine(list_id="list_id"), json=lambda a, b: {"selection": {"filter": {"list_id": a.list_id}}}),
    ],
    ("POST", "/lists/{}/leads/remove"): [
        Case("not_found", LIST, json=_selection_of_their_leads),
        Case("nothing", mine(list_id="list_id"), json=_selection_of_their_leads),
    ],
    # Exports
    ("POST", "/exports"): [
        Case("not_found", json=lambda a, b: {"selection": {"search_id": a.search_id}}),
        Case("not_found", json=lambda a, b: {"selection": {"list_id": a.list_id}}),
    ],
    ("GET", "/exports"): [
        Case("own"),
        Case("empty", query=theirs(search_id="search_id")),
        Case("empty", query=theirs(list_id="list_id")),
    ],
    ("GET", "/exports/{}"): [Case("not_found", EXPORT)],
    ("GET", "/exports/{}/download"): [Case("not_found", EXPORT)],
    ("DELETE", "/exports/{}"): [Case("not_found", EXPORT)],
    # Share links
    ("POST", "/share-links"): [
        Case("not_found", json=theirs(search_id="search_id")),
        Case("not_found", json=theirs(list_id="list_id")),
    ],
    ("GET", "/share-links"): [
        Case("own"),
        Case("empty", query=theirs(search_id="search_id")),
        Case("empty", query=theirs(list_id="list_id")),
    ],
    ("DELETE", "/share-links/{}"): [Case("not_found", theirs(link_id="share_link_id"))],
    # AI
    ("GET", "/ai/icp-from-site/{}"): [Case("not_found", theirs(job_id="icp_job_id"))],
    ("POST", "/leads/{}/draft"): [Case("not_found", LEAD, json=lambda a, b: {})],
    # Suppression
    ("GET", "/suppression"): [Case("own"), Case("empty", query=theirs(value="suppressed"))],
    ("POST", "/suppression/check"): [Case("unblocked", json=lambda a, b: {"values": [a.suppressed]})],
    ("DELETE", "/suppression/{}"): [Case("not_found", theirs(entry_id="entry_id"))],
    # Credits and usage
    ("GET", "/credits"): [Case("own")],
    ("GET", "/credits/ledger"): [
        Case("own"),
        Case("empty", query=theirs(search_id="search_id")),
        Case("empty", query=theirs(actor_id="user_id")),
    ],
    ("GET", "/usage"): [Case("own", query=_usage_window)],
    ("GET", "/limits"): [Case("own")],
    # Integrations
    ("GET", "/connections"): [Case("own")],
    ("GET", "/connections/{}"): [Case("not_found", CONNECTION)],
    ("PATCH", "/connections/{}"): [Case("not_found", CONNECTION, json=lambda a, b: {"label": "taken"})],
    ("DELETE", "/connections/{}"): [Case("not_found", CONNECTION)],
    ("POST", "/connections/{}/test"): [Case("not_found", CONNECTION)],
    ("GET", "/connections/{}/fields"): [Case("not_found", CONNECTION, query=lambda a, b: {"object_kind": "company"})],
    ("GET", "/connections/{}/mappings"): [Case("not_found", CONNECTION)],
    ("PUT", "/connections/{}/mappings"): [Case("not_found", CONNECTION, json=lambda a, b: {"mappings": []})],
    ("POST", "/connections/{}/mappings/reset"): [Case("not_found", CONNECTION)],
    ("POST", "/connections/{}/pushes/preview"): [Case("not_found", CONNECTION, json=_selection_of_their_leads)],
    ("POST", "/connections/{}/pushes"): [Case("not_found", CONNECTION, json=_selection_of_their_leads)],
    ("GET", "/sync-runs"): [
        Case("own"),
        Case("empty", query=theirs(connection_id="connection_id")),
        Case("empty", query=theirs(search_id="search_id", list_id="list_id")),
    ],
    ("GET", "/sync-runs/{}"): [Case("not_found", RUN)],
    ("GET", "/sync-runs/{}/items"): [Case("not_found", RUN)],
    ("POST", "/sync-runs/{}/retry"): [Case("not_found", RUN)],
    ("POST", "/sync-runs/{}/cancel"): [Case("not_found", RUN)],
    # Sources
    ("GET", "/sources"): [Case("own")],
    ("GET", "/sources/{}"): [Case("not_found", NOT_A_SOURCE), Case("own", _source)],
    ("PATCH", "/sources/{}"): [
        Case("not_found", NOT_A_SOURCE, json=lambda a, b: {"settings": {}}),
        # `connection_id` is refused for every caller, so it cannot point B's source at A's key.
        Case("refused", _source, json=theirs(connection_id="source_key_id")),
        Case("own", _source, json=lambda a, b: {"settings": {"max_calls_per_search": 5}}),
    ],
    ("PUT", "/sources/{}/credentials"): [
        Case("not_found", NOT_A_SOURCE, json=lambda a, b: {"credentials": {"api_key": "not-a-real-key"}})
    ],
    ("DELETE", "/sources/{}/credentials"): [Case("not_found", NOT_A_SOURCE)],
    ("POST", "/sources/{}/test"): [Case("not_found", NOT_A_SOURCE)],
    ("POST", "/sources/{}/acknowledge"): [
        Case("not_found", NOT_A_SOURCE, json=lambda a, b: {"accepted": True, "acknowledgement_version": "google-places-2026-10"})
    ],
    ("GET", "/sources/{}/purge"): [Case("not_found", NOT_A_SOURCE), Case("own", _source)],
    ("POST", "/sources/{}/purge"): [Case("not_found", NOT_A_SOURCE, json=lambda a, b: {"confirm": True})],
    # Platform administration: B's owner is not a platform admin, so there is nothing here.
    ("GET", "/admin/users"): [Case("not_found")],
    ("GET", "/admin/orgs"): [Case("not_found")],
    ("POST", "/admin/users/{}/disable"): [Case("not_found", theirs(user_id="user_id"))],
    ("POST", "/admin/users/{}/enable"): [Case("not_found", theirs(user_id="user_id"))],
    ("POST", "/admin/users/{}/reset-link"): [Case("not_found", theirs(user_id="user_id"))],
    ("POST", "/admin/orgs/{}/credits"): [
        Case("not_found", theirs(org_id="org_id"), json=lambda a, b: {"amount": 100, "reason": "not an admin"})
    ],
}

_ANONYMOUS = "no credential and no record id: nothing of an organisation is addressed"
_OWN = "names no record: acts on the caller's own account or organisation, taken from the session or key"
_SHARED = "the category taxonomy and the geocoder are the same for every organisation"
_PROVIDERS = (
    "names a provider, the same list for every organisation; the connection an OAuth attempt may name is looked up "
    "under the caller's org (`tests/test_api_v2_integrations.py`)"
)
_LOOKUP = (
    "names a public website, never a record: it reads the shared `site_cache`, and what it charges, counts and "
    "suppresses is the caller's own organisation's (`tests/test_api_v2_enrich.py`)"
)
EXEMPT: dict[Key, str] = {
    **dict.fromkeys([("POST", "/enrich/company"), ("GET", "/enrich/company")], _LOOKUP),
    ("POST", "/ai/icp-from-site"): "names a public website, never a record: the job it makes is the caller's own "
    "organisation's, under its id (`tests/test_api_v2_ai.py`)",
    **dict.fromkeys(
        [
            ("POST", "/auth/signup"),
            ("POST", "/auth/login"),
            ("POST", "/auth/password/forgot"),
            ("POST", "/auth/password/reset"),
            ("POST", "/auth/email/verify"),
            ("POST", "/invitations/lookup"),
            ("POST", "/public/removal-requests"),
            ("POST", "/public/removal-requests/confirm"),
            # Its one input is a share link's secret, which is the whole of its access (tests/test_api_v2_share_links.py).
            ("POST", "/public/share-links/read"),
            ("GET", "/health"),
            ("GET", "/ready"),
            ("GET", "/meta"),
        ],
        _ANONYMOUS,
    ),
    **dict.fromkeys(
        [
            ("POST", "/auth/logout"),
            ("POST", "/auth/logout-all"),
            ("POST", "/auth/password/change"),
            ("POST", "/auth/email/resend"),
            ("PATCH", "/account"),
            ("DELETE", "/account"),
            ("POST", "/orgs"),
            ("PATCH", "/org"),
            ("DELETE", "/org"),
            ("POST", "/org/invitations"),
            ("POST", "/invitations/accept"),
            ("POST", "/api-keys"),
            ("POST", "/lists"),
            ("POST", "/suppression"),
            ("POST", "/suppression/import"),
            ("POST", "/connections"),
        ],
        _OWN,
    ),
    ("POST", "/webhooks/{}"): "no credential but the provider's signature; the account its payload names selects "
    "connections in `sync.webhook`, each handled in its own org's scope (`tests/test_integration_inbound.py`)",
    **dict.fromkeys(
        [("GET", "/categories"), ("GET", "/categories/tree"), ("GET", "/categories/{}"), ("GET", "/regions/resolve")],
        _SHARED,
    ),
    **dict.fromkeys(
        [("GET", "/integrations"), ("GET", "/integrations/{}/oauth/start"), ("GET", "/integrations/{}/oauth/callback")],
        _PROVIDERS,
    ),
}
# Inputs that name a record: a path parameter, or one of these in the query or the body.
_NAMES_A_RECORD = re.compile(r"(_id|_ids)$|^(selection|created_by|values|value)$")


def _placeholder(tag: str) -> Tenant:
    names = {name: f"{tag}-{name}" for name in Tenant.__dataclass_fields__ if name not in ("browser", "program")}
    return Tenant(**(names | {"lead_ids": [f"{tag}-lead"], "lead_names": [f"{tag}-lead-name"]}))


def _paths(app: Any) -> dict[Key, str]:
    """`(method, templated path)` to the path as mounted, with the real parameter names."""
    found = {}
    for path, item in app.openapi()["paths"].items():
        for method in item:
            found[method.upper(), re.sub(r"\{[^}]+\}", "{}", path.removeprefix(V2))] = path
    return found


async def test_every_mounted_route_has_a_case_or_a_reason_to_have_none() -> None:
    routes = set(mounted_routes(bare_app()))

    assert set(CASES).isdisjoint(EXEMPT)
    assert set(CASES) | set(EXEMPT) == routes, f"no case: {sorted(routes - set(CASES) - set(EXEMPT))}"


async def test_every_input_that_names_a_record_is_sent_by_some_case() -> None:
    app = bare_app()
    document, paths = app.openapi(), _paths(app)
    a, b = _placeholder("a"), _placeholder("b")
    for key, path in paths.items():
        operation = document["paths"][path][key[0].lower()]
        in_path = set(re.findall(r"\{(\w+)\}", path))
        in_query = {p["name"] for p in operation.get("parameters", ()) if p["in"] == "query" and _NAMES_A_RECORD.search(p["name"])}
        body = operation.get("requestBody", {}).get("content", {}).get("application/json", {}).get("schema", {})
        if "$ref" in body:
            body = document["components"]["schemas"][body["$ref"].rsplit("/", 1)[-1]]
        in_body = {name for name in body.get("properties", {}) if _NAMES_A_RECORD.search(name)}

        if key in EXEMPT:
            if EXEMPT[key] == _OWN:
                assert not in_path and not in_query, key
                # What these bodies hold are new values for the caller's own records, never another record's id.
                assert in_body <= {"values"} or key == ("POST", "/suppression"), key
            continue
        cases = CASES[key]
        for case in cases:
            assert set(case.path(a, b)) == in_path, key
            assert case.expect in ("not_found", "empty", "nothing", "unblocked", "refused", "own"), key
        if in_path:
            # A route with a record in its path is asked for A's record and must answer 404.
            assert any(case.expect == "not_found" and "a-" in "".join(map(str, case.path(a, b).values())) for case in cases), key
        sent_in_query = {name for case in cases for name in case.query(a, b)}
        sent_in_body = {name for case in cases if case.json for name in case.json(a, b)}
        assert in_query <= sent_in_query, f"{key}: no case sends {sorted(in_query - sent_in_query)}"
        assert in_body <= sent_in_body, f"{key}: no case sends {sorted(in_body - sent_in_body)}"


async def test_a_session_only_route_is_asked_with_the_session_and_the_others_with_both() -> None:
    routes = mounted_routes(bare_app())
    for key in CASES:
        access = declared_access(routes[key])
        assert access is not None, f"{key} takes no credential: it belongs in EXEMPT"
        assert _callers(routes[key]) == (("session",) if access.session_only else ("session", "key"))


def _callers(endpoint: Any) -> tuple[str, ...]:
    access = declared_access(endpoint)
    return ("session",) if access is None or access.session_only else ("session", "key")


# The cases, run on Postgres

GOOD_PASSWORD = "plum-harbour-41-kite"


@dataclass
class World:
    app: Any
    owner: Any  # sessions of the superuser login: seeding, and looking behind the API
    a: Tenant
    b: Tenant
    clients: list[httpx.AsyncClient] = field(default_factory=list)

    async def fingerprint(self, tenant: Tenant) -> dict[str, str]:
        """Every row the organisation owns, hashed per table."""
        prints = {}
        async with self.owner() as session:
            for table in sorted(TENANT_TABLES):
                sql = (
                    "SELECT count(*) || ':' || coalesce(md5(string_agg(md5(t::text), '' ORDER BY md5(t::text))), '') "
                    f"FROM {table} t WHERE org_id = :org"
                )
                prints[table] = (await session.execute(text(sql), {"org": tenant.org_id})).scalar()
            prints["orgs"] = (await session.execute(text("SELECT md5(o::text) FROM orgs o WHERE id = :org"), {"org": tenant.org_id})).scalar()
            users = text("SELECT md5(string_agg(md5(u::text), '' ORDER BY id)) FROM users u WHERE id = ANY(:ids)")
            prints["users"] = (await session.execute(users, {"ids": [tenant.user_id, tenant.member_id]})).scalar()
        return prints


def _browser(app: Any) -> httpx.AsyncClient:
    peer = f"198.51.{secrets.randbelow(250)}.{secrets.randbelow(250)}"
    transport = httpx.ASGITransport(app=app, client=(peer, 4321))
    return httpx.AsyncClient(transport=transport, base_url=ORIGIN, headers={"Origin": ORIGIN})


async def _sign_up(app: Any, email: str, **fields: Any) -> tuple[httpx.AsyncClient, dict[str, Any]]:
    client = _browser(app)
    body = {"email": email, "password": GOOD_PASSWORD, "accept_terms": True} | fields
    response = await client.post(f"{V2}/auth/signup", json=body)
    assert response.status_code == 201, response.text
    info = response.json()
    client.headers["X-CSRF-Token"] = info["csrf_token"]
    return client, info


async def _created(response: httpx.Response, status: int) -> dict[str, Any]:
    assert response.status_code == status, response.text
    return response.json()


async def _tenant(app: Any, owner: Any, tag: str, clients: list[httpx.AsyncClient]) -> Tenant:
    """An organisation with one of everything a route can address."""
    unique = secrets.token_hex(4)
    org_name = f"Org {tag} {unique}"
    email = f"owner-{unique}@{tag}-{unique}.example"
    browser, info = await _sign_up(app, email, org_name=org_name)
    org_id = info["org"]["id"]

    key = await _created(await browser.post(f"{V2}/api-keys", json={"label": f"key {unique}"}), 201)
    transport = httpx.ASGITransport(app=app, client=("192.0.2.10", 999))
    program = httpx.AsyncClient(transport=transport, base_url=ORIGIN, headers={"Authorization": f"Bearer {key['secret']}"})

    member_email = f"member-{unique}@{tag}-{unique}.example"
    invited = await _created(await browser.post(f"{V2}/org/invitations", json={"email": member_email, "role": "member"}), 201)
    member, member_info = await _sign_up(app, member_email, invitation_token=invited["accept_url"].rpartition("token=")[2])
    pending_email = f"pending-{unique}@{tag}-{unique}.example"
    pending = await _created(await browser.post(f"{V2}/org/invitations", json={"email": pending_email, "role": "member"}), 201)

    lead_names = [f"Clinic {unique} {number}" for number in range(3)]
    leads = [lead(f"{unique}-{number}", name, emails=(f"info@clinic-{unique}-{number}.example",)) for number, name in enumerate(lead_names)]
    search_id = ids.new_id("srch")
    async with owner() as session, session.begin():
        session.add(
            models.Search(
                id=search_id, org_id=org_id, origin="api", status="done", stage="done", params={},
                category_query="dentist", region_query="Sydney", sources=["overture"],
            )  # fmt: skip
        )
        await session.flush()
        lead_ids = await PgLeads(session, org_id).add(search_id, leads)

    list_name = f"Shortlist {unique}"
    made = await _created(await program.post(f"{V2}/lists", json={"name": list_name}), 201)
    added = await program.post(f"{V2}/lists/{made['id']}/leads", json={"selection": {"ids": lead_ids}})
    assert added.json() == {"matched": 3, "affected": 3}, added.text
    export = await _created(await program.post(f"{V2}/exports", json={"selection": {"search_id": search_id}}), 202)
    shared = await _created(await program.post(f"{V2}/share-links", json={"search_id": search_id}), 201)
    icp_job = await _created(await program.post(f"{V2}/ai/icp-from-site", json={"url": f"https://clinic-{unique}.com.au/"}), 202)
    suppressed = f"stop@blocked-{unique}-test.com"
    await _created(await program.post(f"{V2}/suppression", json={"entries": [{"value": suppressed}]}), 200)
    entries = await _created(await program.get(f"{V2}/suppression"), 200)

    connection_id, run_id = ids.new_id("conn"), ids.new_id("sync")
    async with owner() as session, session.begin():
        session.add(
            models.Connection(
                id=connection_id, org_id=org_id, provider="hubspot", label=f"Portal {unique}", auth_kind="oauth2",
                capabilities=["push"], external_account_id=f"hub-{unique}", credentials_enc=b"sealed", credentials_key_id="k1",
            )  # fmt: skip
        )
        await session.flush()
        session.add(models.SyncRun(id=run_id, org_id=org_id, connection_id=connection_id, kind="push", trigger="manual", status="partial", search_id=search_id))
        await session.flush()
        session.add(
            models.SyncItem(
                run_id=run_id, org_id=org_id, connection_id=connection_id, lead_id=lead_ids[0], record_key=f"overture:{unique}",
                object_kind="company", status="failed", error_code="invalid_value",
            )  # fmt: skip
        )

    # An owner's acknowledgement of Google Places and a key for it: what another organisation must never be shown.
    source_key_id = ids.new_id("conn")
    async with owner() as session, session.begin():
        session.add(
            models.Connection(
                id=source_key_id, org_id=org_id, provider=ACKNOWLEDGED_SOURCE, label="Google Places", auth_kind="api_key",
                capabilities=["discover"], external_account_id="key", credentials_enc=b"sealed", credentials_key_id="k1",
                credentials_hint="wxyz",
            )  # fmt: skip
        )
        await session.flush()
        session.add(
            models.OrgSource(
                org_id=org_id, source=ACKNOWLEDGED_SOURCE, enabled=True, connection_id=source_key_id,
                acknowledged_by=info["user"]["id"], acknowledged_at=datetime.now(UTC),
                acknowledgement_version="google-places-2026-10", settings={},
            )  # fmt: skip
        )

    clients += [browser, program, member]
    return Tenant(
        org_id=org_id, org_name=org_name, user_id=info["user"]["id"], email=email, session_id=info["session"]["id"],
        member_id=member_info["user"]["id"], invitation_id=pending["id"], key_id=key["id"], search_id=search_id,
        lead_ids=lead_ids, lead_names=lead_names, list_id=made["id"], list_name=list_name, export_id=export["id"],
        entry_id=str(entries["data"][0]["id"]), suppressed=suppressed, connection_id=connection_id, run_id=run_id,
        source_key_id=source_key_id, share_link_id=shared["id"], icp_job_id=icp_job["id"], browser=browser, program=program,
    )  # fmt: skip


@pytest_asyncio.fixture
async def world(pk_migrated_database_url: str, tmp_path: Path) -> AsyncIterator[World]:
    owner_engine = create_engine(pk_migrated_database_url, pool_size=2, max_overflow=2)
    api_engine = create_engine(pk_migrated_database_url, role="prospektor_api", pool_size=6, max_overflow=0)
    sessions = create_session_factory(api_engine)
    # Somebody is a platform admin, and it is neither organisation's owner.
    settings = make_settings(platform_admins="root@operator.example")
    identity = Identity(
        sessions, MemoryRateLimiter(), settings=fast_settings(), deployment=deployment_of(settings), mailer=MemoryMailer()
    )
    resources = Resources(
        settings=settings,
        sessions=sessions,
        authenticator=identity.authenticator,
        identity=identity,
        limiter=MemoryRateLimiter(),
        idempotency=MemoryIdempotencyStore(),
    )
    app = create_app(resources=resources)
    app.state.object_store = LocalObjectStore(tmp_path / "objects", LinkSigner(settings.secret_bytes, Clock()))
    app.state.enqueue = Sent()
    app.state.ai_jobs = MemoryCoordination()
    app.state.ai_client = None
    owner = create_session_factory(owner_engine)
    clients: list[httpx.AsyncClient] = []
    made = World(app, owner, await _tenant(app, owner, "a", clients), await _tenant(app, owner, "b", clients), clients)
    yield made
    await asyncio.gather(*(client.aclose() for client in clients))
    await asyncio.gather(owner_engine.dispose(), api_engine.dispose())


def _judge(case: Case, response: httpx.Response, a: Tenant, sent: str) -> str | None:
    """None when the answer is the one the case allows; otherwise what was wrong with it."""
    status = response.status_code
    is_json = response.headers.get("content-type", "").startswith("application/json")
    body = response.json() if is_json else None
    if 200 <= status < 300:
        # B may be told again what it sent; anything else of A's is a leak.
        leaked = [marker for marker in a.markers if marker in response.text and marker not in sent]
        if leaked:
            return f"holds {leaked}"
    match case.expect:
        case "not_found":
            ok = status == 404 and body["error"]["code"] == "not_found"
        case "empty":
            ok = status == 200 and body["data"] == []
        case "nothing":
            ok = status == 200 and body == {"matched": 0, "affected": 0}
        case "unblocked":
            ok = status == 200 and not any(result["blocked"] for result in body["results"])
        case "refused":
            ok = status == 422 and body["error"]["code"] == "validation_failed"
        case _:
            ok = status == 200
    return None if ok else f"answered {status} {response.text[:200]}"


async def test_pg_another_organisations_records_are_out_of_reach_on_every_route(world: World) -> None:
    a, b = world.a, world.b
    routes, paths = mounted_routes(world.app), _paths(world.app)
    before = await world.fingerprint(a)
    wrong: list[str] = []
    asked = 0

    for key, cases in CASES.items():
        method, template = key[0], paths[key]
        for number, case in enumerate(cases):
            url = template.format(**case.path(a, b))
            query, body = case.query(a, b), case.json(a, b) if case.json else None
            sent = repr((url, query, body))
            for caller in _callers(routes[key]):
                client = b.browser if caller == "session" else b.program
                response = await client.request(method, url, params=query or None, json=body)
                asked += 1
                problem = _judge(case, response, a, sent)
                if problem:
                    wrong.append(f"{method} {template} case {number} ({case.expect}) as B's {caller}: {problem}")

    assert not wrong, "\n".join(wrong)
    assert asked > len(CASES)
    # Nothing B did changed a row of A's, in any tenant table.
    assert await world.fingerprint(a) == before

    # And A still reaches every one of its records.
    reads = [
        f"/searches/{a.search_id}", f"/searches/{a.search_id}/leads", f"/leads/{a.lead_id}",
        f"/lists/{a.list_id}", f"/exports/{a.export_id}",
    ]  # fmt: skip
    for path in reads:
        assert (await a.program.get(f"{V2}{path}")).status_code == 200, path
    listed = (await a.program.get(f"{V2}/lists/{a.list_id}")).json()
    assert (listed["name"], listed["lead_count"]) == (a.list_name, 3)
    assert [key["id"] for key in (await a.browser.get(f"{V2}/api-keys")).json()["data"]] == [a.key_id]
    assert [row["id"] for row in (await a.browser.get(f"{V2}/org/invitations")).json()["data"]] == [a.invitation_id]
    assert len((await a.browser.get(f"{V2}/org/members")).json()["data"]) == 2
    blocked = (await a.program.post(f"{V2}/suppression/check", json={"values": [a.suppressed]})).json()
    assert blocked["results"][0]["blocked"] is True


async def test_pg_concurrent_requests_of_two_organisations_never_cross(world: World) -> None:
    """Each request scopes its own transaction: side by side on one pool, neither sees the other's rows."""
    a, b = world.a, world.b

    async def lead_names(tenant: Tenant) -> set[str]:
        page = (await tenant.program.get(f"{V2}/leads", params={"limit": 200})).json()
        return {item["name"] for item in page["data"]}

    answers = await asyncio.gather(*(lead_names(tenant) for tenant in (a, b) * 12))
    assert all(names == set(a.lead_names) for names in answers[0::2])
    assert all(names == set(b.lead_names) for names in answers[1::2])
