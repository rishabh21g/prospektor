"""Tenant isolation at the database: the four roles, row-level security and the definer functions.

Needs PROSPEKTOR_TEST_DATABASE_URL; skipped without it. The sync tests seed two orgs and act as
each role with `SET LOCAL ROLE` inside one transaction that is rolled back, so they leave nothing.
The async tests connect as a role the way a service does and use ids of their own.
"""

import asyncio
import hashlib
import secrets
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import Connection, create_engine, text
from sqlalchemy.exc import IntegrityError, ProgrammingError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.pool import NullPool

from prospektor.core import ids
from prospektor.db import (
    Base,
    Role,
    create_session_factory,
    models,  # noqa: F401  (registers the tables the lists below are built from)
    org_sessions,
    partitions,
    roles,
    set_org,
)
from prospektor.db import create_engine as create_async_engine
from prospektor.storage import task_store
from prospektor.storage.protocol import ProtocolSettings
from prospektor.storage.task_store import NewTask

# Tables with an `org_id` that carry no policy, by decision: a session, key or user is looked up
# before the org is known. Anything else with an `org_id` is a tenant table.
ACCOUNT_TABLES = {"memberships", "api_keys", "auth_tokens", "audit_log"}
TENANT_TABLES = sorted(
    name for name, table in Base.metadata.tables.items() if "org_id" in table.c and name not in ACCOUNT_TABLES
)
# What `prospektor_crawl` may touch at all.
CRAWL_TABLES = {"search_tasks", "site_cache"}
APP_ROLES = (Role.API, Role.WORKER)
INSERT_ONLY = ("credit_ledger", "search_events", "audit_log")

SET_ORG = text("SELECT set_config('app.org_id', :org, true)")


def digest() -> bytes:
    return hashlib.sha256(secrets.token_bytes(16)).digest()


@dataclass
class Tenant:
    """One org and the parent rows its other rows hang from."""

    conn: Connection
    org_id: str = field(default_factory=lambda: ids.new_id("org"))
    search_id: str = field(default_factory=lambda: ids.new_id("srch"))
    list_id: str = field(default_factory=lambda: ids.new_id("list"))
    connection_id: str = field(default_factory=lambda: ids.new_id("conn"))
    run_id: str = field(default_factory=lambda: ids.new_id("sync"))
    lead_id: str = ""

    def __post_init__(self) -> None:
        self.conn.execute(text("INSERT INTO orgs (id, name) VALUES (:id, 'Isolation')"), {"id": self.org_id})
        self.lead_id = ids.lead_id(self.search_id, "seed", datetime.now(UTC))

    def row(self, table: str) -> tuple[str, dict[str, Any]]:
        """An INSERT of a new row of `table` for this org. A table with no recipe fails its test."""
        fresh = secrets.token_hex(6)
        scope = {"org": self.org_id, "search": self.search_id, "lead": self.lead_id, "list": self.list_id}
        scope |= {"connection": self.connection_id, "run": self.run_id}
        recipes: dict[str, tuple[str, dict[str, Any]]] = {
            "searches": (
                "INSERT INTO searches (id, org_id, origin, params, category_query, region_query, sources)"
                " VALUES (:id, :org, 'api', '{}', 'dentists', 'Leeds', '{overture}')",
                {"id": ids.new_id("srch")},
            ),
            "search_events": (
                "INSERT INTO search_events (search_id, seq, org_id, type, message)"
                " VALUES (:search, :seq, :org, 'search.started', 'Started')",
                {"seq": secrets.randbelow(10**9)},
            ),
            "search_tasks": (
                "INSERT INTO search_tasks (search_id, lead_id, stage, org_id, queue)"
                " VALUES (:search, :task_lead, 'merge', :org, 'search')",
                {"task_lead": f"lead_{fresh}"},
            ),
            "exports": (
                "INSERT INTO exports (id, org_id, selection, actor_type) VALUES (:id, :org, '{}', 'system')",
                {"id": ids.new_id("exp")},
            ),
            "idempotency_keys": (
                "INSERT INTO idempotency_keys (org_id, route, key, request_hash)"
                " VALUES (:org, 'POST /searches', :key, :hash)",
                {"key": fresh, "hash": digest()},
            ),
            "org_sources": (
                "INSERT INTO org_sources (org_id, source, enabled) VALUES (:org, :source, true)"
                " ON CONFLICT (org_id, source) DO UPDATE SET enabled = true",
                {"source": "overture"},
            ),
            "leads": (
                "INSERT INTO leads (id, org_id, search_id, place_key, name, lat, lng, core_source)"
                " VALUES (:id, :org, :search, :place, 'Smile Dental', 53.8, -1.55, 'overture')",
                {"id": ids.lead_id(self.search_id, fresh, datetime.now(UTC)), "place": fresh},
            ),
            "lead_contacts": (
                "INSERT INTO lead_contacts (lead_id, kind, value, source, org_id, search_id, key_scope, fetched_at)"
                " VALUES (:lead, 'email', :value, 'overture', :org, :search, 'platform', now())",
                {"value": f"{fresh}@example.com"},
            ),
            "lead_sources": (
                "INSERT INTO lead_sources (lead_id, source, source_record_id, org_id, search_id, key_scope, fetched_at)"
                " VALUES (:lead, 'overture', :record, :org, :search, 'platform', now())",
                {"record": fresh},
            ),
            "lists": ("INSERT INTO lists (id, org_id, name) VALUES (:id, :org, :id)", {"id": ids.new_id("list")}),
            "list_leads": (
                "INSERT INTO list_leads (list_id, lead_id, org_id) VALUES (:new_list, :lead, :org)",
                {"new_list": self.list_id},
            ),
            "credit_ledger": (
                "INSERT INTO credit_ledger (org_id, delta, kind) VALUES (:org, 5, 'grant')",
                {},
            ),
            "usage_counters": (
                "INSERT INTO usage_counters (org_id, day, metric, source, value)"
                " VALUES (:org, current_date, 'searches', :source, 1)",
                {"source": fresh},
            ),
            "suppression_entries": (
                "INSERT INTO suppression_entries (org_id, kind, value_hash) VALUES (:org, 'email', :hash)",
                {"hash": digest()},
            ),
            "connections": (
                "INSERT INTO connections (id, org_id, provider, label, auth_kind, credentials_enc, credentials_key_id)"
                " VALUES (:id, :org, 'hubspot', 'Portal', 'oauth2', :sealed, 'k1')",
                {"id": ids.new_id("conn"), "sealed": digest()},
            ),
            "field_mappings": (
                "INSERT INTO field_mappings (org_id, connection_id, object_kind, target_field, source_field)"
                " VALUES (:org, :connection, 'company', :target, 'name')",
                {"target": fresh},
            ),
            "sync_runs": (
                "INSERT INTO sync_runs (id, org_id, connection_id, kind, trigger) VALUES (:id, :org, :connection, 'push', 'manual')",
                {"id": ids.new_id("sync")},
            ),
            "sync_items": (
                "INSERT INTO sync_items (run_id, org_id, connection_id, record_key, object_kind)"
                " VALUES (:run, :org, :connection, :record, 'company')",
                {"record": fresh},
            ),
            "share_links": (
                "INSERT INTO share_links (id, org_id, search_id, title, token_hash, expires_at)"
                " VALUES (:id, :org, :search, 'Shared', :hash, now() + interval '7 days')",
                {"id": ids.new_id("shr"), "hash": digest()},
            ),
            "search_source_calls": (
                "INSERT INTO search_source_calls (search_id, source, org_id, calls) VALUES (:search, :calls_source, :org, 1)",
                {"calls_source": f"apollo-{fresh}"},
            ),
            "sync_links": (
                "INSERT INTO sync_links (connection_id, org_id, object_kind, record_key, last_status)"
                " VALUES (:connection, :org, 'company', :record, 'created')",
                {"record": fresh},
            ),
        }
        statement, params = recipes[table]
        return statement, scope | params

    def add(self, table: str) -> None:
        statement, params = self.row(table)
        self.conn.execute(text(statement), params)

    def seed(self) -> "Tenant":
        """The parents under their fixed ids, then one row in every tenant table."""
        statement, params = self.row("searches")
        self.conn.execute(text(statement), params | {"id": self.search_id})
        statement, params = self.row("leads")
        self.conn.execute(text(statement), params | {"id": self.lead_id})
        statement, params = self.row("lists")
        self.conn.execute(text(statement), params | {"id": self.list_id})
        statement, params = self.row("connections")
        self.conn.execute(text(statement), params | {"id": self.connection_id})
        statement, params = self.row("sync_runs")
        self.conn.execute(text(statement), params | {"id": self.run_id})
        for table in TENANT_TABLES:
            self.add(table)
        return self


@pytest.fixture
def conn(pk_migrated_database_url: str) -> Iterator[Connection]:
    """A superuser connection whose transaction is rolled back at the end."""
    engine = create_engine(pk_migrated_database_url, poolclass=NullPool)
    with engine.connect() as connection:
        yield connection
        connection.rollback()
    engine.dispose()


@pytest.fixture
def orgs(conn: Connection) -> tuple[Tenant, Tenant]:
    return Tenant(conn).seed(), Tenant(conn).seed()


@contextmanager
def acting_as(conn: Connection, role: Role, org_id: str | None = None) -> Iterator[None]:
    """Become `role`, scoped to `org_id`, until the block ends; whatever it wrote is undone."""
    savepoint = conn.begin_nested()
    conn.execute(text(f"SET LOCAL ROLE {role}"))
    if org_id:
        conn.execute(SET_ORG, {"org": org_id})
    try:
        yield
    finally:
        savepoint.rollback()


def refused(conn: Connection, statement: str, params: dict[str, Any] | None = None) -> None:
    """The statement is rejected: no privilege, or a row the policy does not let it write."""
    with pytest.raises(ProgrammingError, match="permission denied|row-level security"), conn.begin_nested():
        conn.execute(text(statement), params or {})


def touches_nothing(conn: Connection, statement: str, params: dict[str, Any]) -> None:
    """Refused outright, or allowed and matching no row."""
    try:
        with conn.begin_nested():
            assert conn.execute(text(statement), params).rowcount == 0
    except ProgrammingError as error:
        assert "permission denied" in str(error)


def visible_orgs(conn: Connection, table: str) -> set[str | None] | None:
    """The orgs whose rows the current role reads in `table`; None when it has no grant on it at all."""
    try:
        with conn.begin_nested():
            return set(conn.execute(text(f"SELECT DISTINCT org_id FROM {table}")).scalars())
    except ProgrammingError as error:
        assert "permission denied" in str(error)
        return None


def count(conn: Connection, table: str, org_id: str) -> int:
    return conn.execute(text(f"SELECT count(*) FROM {table} WHERE org_id = :org"), {"org": org_id}).scalar_one()


# The catalog: nothing with an org_id is left without a policy


def test_the_tenant_tables_are_read_from_the_models() -> None:
    """An empty list would let every parametrised test below pass by not running."""
    assert {"searches", "search_tasks", "leads", "lead_contacts", "credit_ledger", "suppression_entries"} <= set(TENANT_TABLES)
    assert len(TENANT_TABLES) >= 14 and not ACCOUNT_TABLES & set(TENANT_TABLES)
    assert ACCOUNT_TABLES <= set(Base.metadata.tables)


def test_every_tenant_table_has_a_recipe_here() -> None:
    tenant = Tenant.__new__(Tenant)
    tenant.org_id = tenant.search_id = tenant.list_id = tenant.lead_id = tenant.connection_id = tenant.run_id = "x"
    for table in TENANT_TABLES:
        tenant.row(table)


def test_every_tenant_table_enforces_row_security_on_its_owner_too(conn: Connection) -> None:
    rows = conn.execute(
        text("""
            SELECT c.relname, c.relrowsecurity AND c.relforcerowsecurity AS enforced,
                   (SELECT count(*) FROM pg_policy p WHERE p.polrelid = c.oid) AS policies
              FROM pg_class c
             WHERE c.relnamespace = 'public'::regnamespace AND c.relname = ANY(:tables)
        """),
        {"tables": TENANT_TABLES},
    ).all()
    assert {row.relname for row in rows} == set(TENANT_TABLES)
    assert [row.relname for row in rows if not row.enforced or row.policies == 0] == []


def test_no_policy_is_permissive_for_everything(conn: Connection) -> None:
    """Each policy's predicate reads `app.org_id`, except the crawl role's queue policy."""
    loose = conn.execute(
        text("""
            SELECT tablename, policyname FROM pg_policies
             WHERE schemaname = 'public'
               AND coalesce(qual, with_check) NOT LIKE '%current_setting(''app.org_id''::text, true)%'
        """)
    ).all()
    assert [tuple(row) for row in loose] == [("search_tasks", "crawl_queue")]


def test_application_roles_hold_no_grant_on_a_partition(conn: Connection) -> None:
    """A partition has no policy of its own; it is reached only through its parent."""
    month = partitions.month_of(datetime.now(UTC))
    names = [partitions.partition_name(table, month) for table in partitions.PARTITIONED_TABLES]
    names += [f"{table}_default" for table in partitions.PARTITIONED_TABLES]
    for role in (*APP_ROLES, Role.CRAWL):
        with acting_as(conn, role):
            for name in names:
                refused(conn, f"SELECT 1 FROM {name}")


# Api and worker: one org's rows only


@pytest.mark.parametrize("table", TENANT_TABLES)
@pytest.mark.parametrize("role", APP_ROLES)
def test_a_role_scoped_to_one_org_cannot_read_or_change_another_orgs_rows(
    conn: Connection, orgs: tuple[Tenant, Tenant], role: Role, table: str
) -> None:
    ours, theirs = orgs
    before = count(conn, table, theirs.org_id)
    assert before >= 1 and count(conn, table, ours.org_id) >= 1
    foreign = {"org": theirs.org_id}

    with acting_as(conn, role, ours.org_id):
        seen = visible_orgs(conn, table)
        assert seen is None or (seen <= {ours.org_id, None} and ours.org_id in seen)
        assert (role, table, seen is None) in {(role, table, False), (Role.WORKER, "idempotency_keys", True)}

        refused(conn, *theirs.row(table))
        refused(conn, f"UPDATE {table} SET org_id = :org WHERE org_id = :mine", foreign | {"mine": ours.org_id})
        touches_nothing(conn, f"UPDATE {table} SET org_id = org_id WHERE org_id = :org", foreign)
        touches_nothing(conn, f"DELETE FROM {table} WHERE org_id = :org", foreign)

    assert count(conn, table, theirs.org_id) == before


@pytest.mark.parametrize("table", TENANT_TABLES)
@pytest.mark.parametrize("role", APP_ROLES)
def test_without_an_org_a_role_sees_and_writes_no_tenant_row(
    conn: Connection, orgs: tuple[Tenant, Tenant], role: Role, table: str
) -> None:
    ours, _ = orgs
    with acting_as(conn, role):
        assert (visible_orgs(conn, table) or set()) <= {None}
        refused(conn, *ours.row(table))
        touches_nothing(conn, f"DELETE FROM {table} WHERE org_id IS NOT NULL", {})


@pytest.mark.parametrize("role", APP_ROLES)
def test_a_role_writes_its_own_orgs_rows(conn: Connection, orgs: tuple[Tenant, Tenant], role: Role) -> None:
    ours, _ = orgs
    # Only `api` makes share links; the worker may read them.
    worker_cannot = {"idempotency_keys", "share_links"}
    with acting_as(conn, role, ours.org_id):
        for table in TENANT_TABLES:
            if role is Role.WORKER and table in worker_cannot:
                refused(conn, *ours.row(table))
            elif table != "list_leads":  # its one (list, lead) pair is seeded already
                ours.add(table)
        conn.execute(text("UPDATE searches SET lead_count = 1 WHERE id = :id"), {"id": ours.search_id})
        assert conn.execute(text("DELETE FROM lead_contacts")).rowcount >= 1


@pytest.mark.parametrize("table", INSERT_ONLY)
@pytest.mark.parametrize("role", APP_ROLES)
def test_the_ledger_the_audit_log_and_events_are_insert_only(
    conn: Connection, orgs: tuple[Tenant, Tenant], role: Role, table: str
) -> None:
    ours, _ = orgs
    with acting_as(conn, role, ours.org_id):
        conn.execute(
            text("INSERT INTO audit_log (org_id, actor_type, action) VALUES (:org, 'system', 'test.insert')"),
            {"org": ours.org_id},
        )
        refused(conn, f"UPDATE {table} SET org_id = org_id")
        refused(conn, f"DELETE FROM {table}")


def test_the_worker_role_reaches_no_user_session_token_or_key(conn: Connection) -> None:
    with acting_as(conn, Role.WORKER):
        for table in ("users", "sessions", "auth_tokens", "memberships", "api_keys"):
            refused(conn, f"SELECT 1 FROM {table}")
        refused(conn, "INSERT INTO orgs (id, name) VALUES ('org_x', 'x')")
        refused(conn, "DELETE FROM orgs")


def test_the_api_role_cannot_delete_an_org_or_a_key(conn: Connection, orgs: tuple[Tenant, Tenant]) -> None:
    with acting_as(conn, Role.API):
        assert conn.execute(text("SELECT count(*) FROM orgs")).scalar_one() >= 2  # no policy: looked up before the org is known
        refused(conn, "DELETE FROM orgs")
        refused(conn, "DELETE FROM api_keys")


def test_admin_crosses_orgs_and_can_add_a_partition(conn: Connection, orgs: tuple[Tenant, Tenant]) -> None:
    ours, theirs = orgs
    with acting_as(conn, Role.ADMIN):
        seen = set(conn.execute(text("SELECT DISTINCT org_id FROM leads")).scalars())
        assert {ours.org_id, theirs.org_id} <= seen
        for statement in partitions.partition_statements(partitions.Month(2031, 1)):
            conn.execute(text(statement))
        assert conn.execute(text("DELETE FROM search_events WHERE org_id = :o"), {"o": theirs.org_id}).rowcount == 1


# Global suppression


def test_a_global_suppression_row_is_written_only_through_the_function(
    conn: Connection, orgs: tuple[Tenant, Tenant]
) -> None:
    ours, theirs = orgs
    value = digest()
    call = text("SELECT add_global_suppression('email', :hash, 'tok_1')")
    direct = "INSERT INTO suppression_entries (org_id, kind, value_hash, source) VALUES (NULL, 'email', :hash, 'removal_request')"

    for role in (*APP_ROLES, Role.CRAWL):
        with acting_as(conn, role, ours.org_id):
            refused(conn, direct, {"hash": value})
    for role in (Role.WORKER, Role.CRAWL):
        with acting_as(conn, role, ours.org_id):
            refused(conn, "SELECT add_global_suppression('email', :hash, 'tok_1')", {"hash": value})

    savepoint = conn.begin_nested()
    conn.execute(text(f"SET LOCAL ROLE {Role.API}"))
    entry_id = conn.execute(call, {"hash": value}).scalar_one()
    assert conn.execute(call, {"hash": value}).scalar_one() == entry_id  # a repeat request, the same row
    with pytest.raises(IntegrityError), conn.begin_nested():
        conn.execute(text("SELECT add_global_suppression('phone', :hash, 'tok_1')"), {"hash": value})
    with pytest.raises(IntegrityError), conn.begin_nested():
        conn.execute(text("SELECT add_global_suppression('email', :hash, 'tok_1')"), {"hash": b"short"})

    for org in (ours, theirs):
        conn.execute(SET_ORG, {"org": org.org_id})
        row = conn.execute(text("SELECT org_id, source, source_ref FROM suppression_entries WHERE id = :id"), {"id": entry_id})
        assert tuple(row.one()) == (None, "removal_request", "tok_1")
        refused(conn, "UPDATE suppression_entries SET source_ref = 'tok_2' WHERE id = :id", {"id": entry_id})
        touches_nothing(conn, "DELETE FROM suppression_entries WHERE id = :id", {"id": entry_id})
    savepoint.rollback()


# The crawl role


def _crawl_task(conn: Connection, tenant: Tenant, state: str = "queued", lead: str | None = None) -> str:
    lead = lead or f"lead_{secrets.token_hex(6)}"
    conn.execute(
        text("""
            INSERT INTO search_tasks (search_id, lead_id, stage, org_id, queue, state, queued_at)
            VALUES (:search, :lead, 'crawl', :org, 'crawl', :state, now())
        """),
        {"search": tenant.search_id, "lead": lead, "org": tenant.org_id, "state": state},
    )
    return lead


def test_the_crawl_role_reaches_only_its_task_rows_and_the_site_cache(conn: Connection, orgs: tuple[Tenant, Tenant]) -> None:
    ours, theirs = orgs
    for tenant in orgs:
        _crawl_task(conn, tenant)
    with acting_as(conn, Role.CRAWL, ours.org_id):
        for table in sorted(set(Base.metadata.tables) - CRAWL_TABLES):
            refused(conn, f"SELECT 1 FROM {table}")
            refused(conn, f"DELETE FROM {table}")

        # Its queues' rows of every org, and nothing of the `search` queue.
        seen = {tuple(row) for row in conn.execute(text("SELECT DISTINCT org_id, queue FROM search_tasks"))}
        assert {(ours.org_id, "crawl"), (theirs.org_id, "crawl")} <= seen
        assert {queue for _, queue in seen} == {"crawl"}
        refused(conn, *ours.row("search_tasks"))
        refused(conn, "DELETE FROM search_tasks")
        refused(conn, "UPDATE search_tasks SET queue = 'search'")
        touches_nothing(conn, "UPDATE search_tasks SET state = 'cancelled' WHERE queue = 'search'", {})

        key = f"example-{secrets.token_hex(4)}.com"
        conn.execute(
            text("""
                INSERT INTO site_cache (url_key, domain, status, extractor_version, fetched_at, expires_at)
                VALUES (:key, :key, 'ok', 1, now(), now())
            """),
            {"key": key},
        )
        assert conn.execute(text("UPDATE site_cache SET pages = 2 WHERE url_key = :key"), {"key": key}).rowcount == 1
        assert conn.execute(text("SELECT pages FROM site_cache WHERE url_key = :key"), {"key": key}).scalar_one() == 2
        refused(conn, "DELETE FROM site_cache")


def test_the_crawl_role_creates_only_the_successor_of_a_crawl_that_finished(
    conn: Connection, orgs: tuple[Tenant, Tenant]
) -> None:
    ours, _ = orgs
    running = _crawl_task(conn, ours, state="running")
    call = text("SELECT * FROM add_crawl_successor(:search, :lead, :stage, '{\"crawl_failed\": false}', 3)")
    scope = {"search": ours.search_id, "lead": running, "stage": "merge"}
    conn.execute(text("UPDATE searches SET status = 'running' WHERE id = :search"), scope)

    for role in APP_ROLES:
        with acting_as(conn, role, ours.org_id):
            refused(conn, "SELECT * FROM add_crawl_successor(:search, :lead, :stage, '{}', 3)", scope)

    with acting_as(conn, Role.CRAWL):
        assert conn.execute(call, scope).all() == []  # its crawl has not finished
        done = conn.execute(
            text("UPDATE search_tasks SET state = 'succeeded' WHERE search_id = :search AND lead_id = :lead"), scope
        )
        assert done.rowcount == 1
        for stage in ("finalize", "enrich", "plan", "merge:other"):
            assert conn.execute(call, scope | {"stage": stage}).all() == []
        assert conn.execute(call, scope | {"lead": ""}).all() == []
        assert conn.execute(call, scope | {"lead": "lead_of_no_crawl"}).all() == []

        created = conn.execute(call, scope).one()
        assert (created.org_id, created.queue, created.state) == (ours.org_id, "search", "pending")
        assert conn.execute(call, scope).all() == []  # once
        assert conn.execute(text("SELECT count(*) FROM search_tasks WHERE queue = 'search'")).scalar_one() == 0

        # The pump releases the row this role cannot see, and reports its key.
        pumped = conn.execute(
            text("SELECT * FROM pump_task_windows(ARRAY[:org], ARRAY['search'], 0, 0, 100, 0)"), {"org": ours.org_id}
        ).all()
        assert (running, "merge") in {(row.lead_id, row.stage) for row in pumped}


def test_a_successor_of_a_search_that_stopped_is_born_cancelled(conn: Connection, orgs: tuple[Tenant, Tenant]) -> None:
    ours, _ = orgs
    lead = _crawl_task(conn, ours, state="failed")
    conn.execute(text("UPDATE searches SET status = 'cancelling' WHERE id = :id"), {"id": ours.search_id})
    with acting_as(conn, Role.CRAWL):
        created = conn.execute(
            text("SELECT * FROM add_crawl_successor(:search, :lead, 'merge', NULL, 3)"),
            {"search": ours.search_id, "lead": lead},
        ).one()
    assert created.state == "cancelled"


# The borrow rule


def test_the_borrow_rule_counts_every_orgs_queued_crawls_under_row_security(
    conn: Connection, orgs: tuple[Tenant, Tenant]
) -> None:
    ours, theirs = orgs
    already = conn.execute(text("SELECT queued_crawl_tasks(100000)")).scalar_one()
    for tenant, tasks in ((ours, 3), (theirs, 2)):
        for _ in range(tasks):
            _crawl_task(conn, tenant)
    own = "SELECT count(*) FROM search_tasks WHERE queue = 'crawl' AND state = 'queued'"

    with acting_as(conn, Role.WORKER, ours.org_id):
        assert conn.execute(text(own)).scalar_one() == 3
        assert conn.execute(text("SELECT queued_crawl_tasks(100000)")).scalar_one() == already + 5
        assert conn.execute(text("SELECT queued_crawl_tasks(4)")).scalar_one() == min(already + 5, 4)
    with acting_as(conn, Role.CRAWL):
        assert conn.execute(text("SELECT queued_crawl_tasks(100000)")).scalar_one() == already + 5
    with acting_as(conn, Role.API, ours.org_id):
        refused(conn, "SELECT queued_crawl_tasks(10)")


# Connecting as a role, the way a service does

Sessions = async_sessionmaker[AsyncSession]
RoleSessions = Callable[[Role | None], Sessions]


@pytest_asyncio.fixture
async def sessions_as(pk_migrated_database_url: str) -> AsyncIterator[RoleSessions]:
    engines = {}

    def factory(role: Role | None) -> Sessions:
        if role not in engines:
            engines[role] = create_async_engine(pk_migrated_database_url, role=role, pool_size=4, max_overflow=0)
        return create_session_factory(engines[role])

    yield factory
    await asyncio.gather(*(engine.dispose() for engine in engines.values()))


async def _running_search(sessions: Sessions, crawls: int) -> tuple[str, str, list[str]]:
    """An org with a running search and `crawls` queued crawl tasks, committed as the superuser."""
    org_id, search_id = ids.new_id("org"), ids.new_id("srch")
    leads = [f"lead_{secrets.token_hex(6)}" for _ in range(crawls)]
    async with sessions() as session, session.begin():
        await session.execute(text("INSERT INTO orgs (id, name) VALUES (:id, 'Roles')"), {"id": org_id})
        await session.execute(
            text("""
                INSERT INTO searches (id, org_id, origin, status, params, category_query, region_query, sources)
                VALUES (:id, :org, 'api', 'running', '{}', 'dentists', 'Leeds', '{overture}')
            """),
            {"id": search_id, "org": org_id},
        )
        await session.execute(
            text("""
                INSERT INTO search_tasks (search_id, lead_id, stage, org_id, queue, state, queued_at)
                SELECT :search, lead, 'crawl', :org, 'crawl', 'queued', now() FROM unnest(CAST(:leads AS text[])) AS lead
            """),
            {"search": search_id, "org": org_id, "leads": leads},
        )
    return org_id, search_id, leads


def test_role_settings_read_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PROSPEKTOR_DATABASE_ROLE", raising=False)
    assert roles.configured_role() is None and roles.connect_args(None) == {}
    monkeypatch.setenv("PROSPEKTOR_DATABASE_ROLE", "prospektor_crawl")
    assert roles.configured_role() is Role.CRAWL
    assert roles.connect_args(Role.CRAWL) == {"options": "-c role=prospektor_crawl"}
    with pytest.raises(ValueError):
        roles.connect_args("postgres; DROP TABLE leads")


@pytest.mark.asyncio
@pytest.mark.parametrize("role", list(Role))
async def test_an_engine_given_a_role_connects_as_it_and_reset_role_returns_to_it(
    sessions_as: RoleSessions, role: Role
) -> None:
    async with sessions_as(role)() as session:
        assert (await session.execute(text("SELECT current_user"))).scalar_one() == role
        await session.execute(text("RESET ROLE"))
        assert (await session.execute(text("SELECT current_user"))).scalar_one() == role


@pytest.mark.asyncio
async def test_org_sessions_scope_every_transaction_and_never_leak_between_concurrent_tasks(
    sessions_as: RoleSessions,
) -> None:
    """Forty tasks over four pooled connections: each transaction reads its own org, and only it."""
    superuser, worker = sessions_as(None), sessions_as(Role.WORKER)
    made = await asyncio.gather(*(_running_search(superuser, 0) for _ in range(4)))
    org_ids = [org_id for org_id, _, _ in made]
    own_search = {org_id: search_id for org_id, search_id, _ in made}
    read = text("SELECT current_setting('app.org_id', true), (SELECT array_agg(id) FROM searches)")

    async def task(org_id: str) -> None:
        sessions = org_sessions(worker, org_id)
        for _ in range(3):
            async with sessions() as session:
                for _ in range(2):  # a second transaction on the same session is scoped again
                    scoped, searches = (await session.execute(read)).one()
                    assert (scoped, searches) == (org_id, [own_search[org_id]])
                    await session.commit()

    await asyncio.gather(*(task(org_ids[number % 4]) for number in range(40)))

    async with worker() as session:  # a pooled connection keeps nothing of the last task's scope
        scoped, searches = (await session.execute(read)).one()
        assert not scoped and searches is None
        await set_org(session, org_ids[0])
        assert (await session.execute(read)).one()[1] == [own_search[org_ids[0]]]


@pytest.mark.asyncio
async def test_the_crawl_role_runs_its_whole_task_protocol(sessions_as: RoleSessions) -> None:
    """Claim, heartbeat, complete with the merge successor, then the pump: all as `prospektor_crawl`."""
    superuser, crawl = sessions_as(None), sessions_as(Role.CRAWL)
    org_id, search_id, (lead_id, retried) = await _running_search(superuser, 2)
    settings = ProtocolSettings(crawl_org_window=5, crawl_org_window_max=5)
    merge = NewTask(search_id=search_id, stage="merge", lead_id=lead_id, input={"crawl_failed": False})

    async with crawl() as session:
        held = await task_store.claim(session, search_id=search_id, stage="crawl", lead_id=lead_id, worker="w1")
        await session.commit()
        assert held is not None and held.key.org_id == org_id
        assert await task_store.heartbeat(session, held)
        done = await task_store.complete(session, held, result={"status": "ok"}, successors=[merge])
        await session.commit()
        assert done.won and [(key.stage, key.queue) for key in done.pending] == [("merge", "search")]

        released = await task_store.pump_windows(session, [(org_id, "crawl"), (org_id, "search")], settings)
        await session.commit()
        assert [(key.lead_id, key.stage) for key in released] == [(lead_id, "merge")]

        # A crawl that fails for good still gets its merge; any other row is refused.
        held = await task_store.claim(session, search_id=search_id, stage="crawl", lead_id=retried, worker="w1")
        await session.commit()
        failed = await task_store.fail(
            session, held, error_code="error", retryable=False, successors=[merge.model_copy(update={"lead_id": retried})]
        )
        await session.commit()
        assert failed.outcome == "failed" and len(failed.pending) == 1
        with pytest.raises(ProgrammingError, match="permission denied"):
            await task_store.insert_tasks(session, [NewTask(search_id=search_id, stage="finalize")])
        await session.rollback()

    async with superuser() as session:
        states = await session.execute(
            text("SELECT stage, state FROM search_tasks WHERE search_id = :s ORDER BY stage, state"), {"s": search_id}
        )
        assert [tuple(row) for row in states] == [
            ("crawl", "failed"), ("crawl", "succeeded"), ("merge", "pending"), ("merge", "queued"),
        ]  # fmt: skip


@pytest.mark.asyncio
async def test_duplicate_completions_racing_create_one_successor(sessions_as: RoleSessions) -> None:
    superuser, crawl = sessions_as(None), sessions_as(Role.CRAWL)
    _, search_id, (lead_id,) = await _running_search(superuser, 1)
    async with superuser() as session, session.begin():
        await session.execute(text("UPDATE search_tasks SET state = 'succeeded' WHERE search_id = :s"), {"s": search_id})
    call = text("SELECT * FROM add_crawl_successor(:search, :lead, 'merge', '{}', 3)")

    async def create() -> int:
        async with crawl() as session, session.begin():
            return len((await session.execute(call, {"search": search_id, "lead": lead_id})).all())

    assert sorted(await asyncio.gather(*(create() for _ in range(4)))) == [0, 0, 0, 1]


@pytest.mark.asyncio
async def test_two_roles_pumping_one_window_at_once_never_overfill_it(sessions_as: RoleSessions) -> None:
    """The worker role and the crawl role pump the same crawl window; the lock is the function's."""
    superuser = sessions_as(None)
    org_id, search_id, _ = await _running_search(superuser, 0)
    async with superuser() as session, session.begin():
        await session.execute(
            text("""
                INSERT INTO search_tasks (search_id, lead_id, stage, org_id, queue, state, release_order)
                SELECT :search, 'lead_' || n, 'crawl', :org, 'crawl', 'pending', n FROM generate_series(1, 30) AS n
            """),
            {"search": search_id, "org": org_id},
        )
    settings = ProtocolSettings(crawl_org_window=7, crawl_org_window_max=7)

    async def pump(role: Role) -> int:
        async with org_sessions(sessions_as(role), org_id)() as session, session.begin():
            return len(await task_store.pump(session, org_id, "crawl", settings))

    released = await asyncio.gather(*(pump(role) for role in (Role.WORKER, Role.CRAWL) * 3))
    assert sum(released) == 7
    async with superuser() as session:
        queued = await session.execute(
            text("SELECT count(*) FROM search_tasks WHERE search_id = :s AND state = 'queued'"), {"s": search_id}
        )
        assert queued.scalar_one() == 7
