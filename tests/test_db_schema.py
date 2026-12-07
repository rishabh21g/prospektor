"""The v2 Postgres schema: pure checks always run; the rest need PROSPEKTOR_TEST_DATABASE_URL."""

import hashlib
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import Connection, create_engine, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.pool import NullPool

from prospektor.core import ids
from prospektor.db import Base, create_session_factory, migrate, partitions, set_org
from prospektor.db import create_engine as create_async_engine
from prospektor.db.engine import normalise_url
from prospektor.db.models import Org
from prospektor.db.partitions import Month

M1_TABLES = {
    "orgs",
    "api_keys",
    "credit_ledger",
    "searches",
    "search_events",
    "search_tasks",
    "leads",
    "lead_contacts",
    "lead_sources",
    "suppression_entries",
    "site_cache",
    "verification_cache",
    "email_finder_cache",
    "geocode_cache",
    "source_snapshots",
}
M2_TABLES = {
    "users",
    "memberships",
    "sessions",
    "auth_tokens",
    "audit_log",
    "usage_counters",
    "exports",
    "idempotency_keys",
    "lists",
    "list_leads",
    "org_sources",
}
M8_TABLES = {"connections", "sync_runs", "sync_items", "sync_links", "field_mappings"}
# Migration 0009.
SHARE_TABLES = {"share_links"}
# Migration 0014.
SOURCE_CALL_TABLES = {"search_source_calls"}
USER_REFERENCES = {
    ("searches", "created_by_user_id"),
    ("suppression_entries", "created_by_user_id"),
    ("api_keys", "created_by"),
    ("api_keys", "revoked_by"),
}
ROLES = {"prospektor_api", "prospektor_worker", "prospektor_crawl", "prospektor_admin"}
CUSTOMER_SOURCES = ("google_places", "foursquare_api", "apollo", "prospeo")

# The task claim, with named parameters.
CLAIM = text("""
UPDATE search_tasks
   SET state = 'running', attempts = attempts + 1, lease_owner = :worker,
       lease_expires_at = now() + :lease, started_at = coalesce(started_at, now())
 WHERE search_id = :search_id AND lead_id = :lead_id AND stage = :stage
   AND (state = 'queued' OR (state = 'running' AND lease_expires_at < now()))
   AND (not_before IS NULL OR not_before <= now())
RETURNING attempts, input
""")

# The per-org pump: pending tasks queued up to the window.
PUMP_LOCK = text("SELECT pg_advisory_xact_lock(hashtext(:org || ':' || :queue))")
PUMP = text("""
WITH room AS (
    SELECT :window - count(*) AS n FROM search_tasks
     WHERE org_id = :org AND queue = :queue AND state IN ('queued','running')),
picked AS (
    SELECT search_id, lead_id, stage FROM search_tasks
     WHERE org_id = :org AND queue = :queue AND state = 'pending'
     ORDER BY release_order, search_id
     LIMIT greatest((SELECT n FROM room), 0)
     FOR UPDATE SKIP LOCKED)
UPDATE search_tasks t SET state = 'queued', queued_at = now()
  FROM picked p
 WHERE (t.search_id, t.lead_id, t.stage) = (p.search_id, p.lead_id, p.stage)
RETURNING t.search_id, t.lead_id, t.stage
""")

INSERT_TASK = text("""
INSERT INTO search_tasks (search_id, lead_id, stage, org_id, queue, state, release_order)
VALUES (:search_id, :lead_id, :stage, :org_id, :queue, :state, :release_order)
ON CONFLICT DO NOTHING
""")


def test_models_cover_the_tables_of_both_migrations() -> None:
    assert set(Base.metadata.tables) == M1_TABLES | M2_TABLES | M8_TABLES | SHARE_TABLES | SOURCE_CALL_TABLES


def test_partition_bounds_and_names() -> None:
    november = Month(2026, 11)
    assert partitions.bounds(november) == ("lead_01M6A6FT00", "lead_01M8QEDC00")
    assert partitions.partition_name("lead_contacts", november) == "lead_contacts_2026_11"
    assert list(partitions.months_from(november, 3)) == [november, Month(2026, 12), Month(2027, 1)]
    assert partitions.month_of(datetime(2026, 11, 30, 23, 59, tzinfo=UTC)) == november


def test_is_partition_recognises_only_partition_names() -> None:
    assert partitions.is_partition("leads_default")
    assert partitions.is_partition("lead_sources_2026_11")
    assert not partitions.is_partition("leads")
    assert not partitions.is_partition("lead_contacts")


def test_normalise_url_names_the_psycopg_driver() -> None:
    assert normalise_url("postgresql://u:p@h/db") == "postgresql+psycopg://u:p@h/db"
    assert normalise_url("postgres://u:p@h/db") == "postgresql+psycopg://u:p@h/db"
    assert normalise_url("postgresql+psycopg://u:p@h/db") == "postgresql+psycopg://u:p@h/db"


def _tables(url: str) -> set[str]:
    engine = create_engine(url, poolclass=NullPool)
    with engine.connect() as connection:
        return set(inspect(connection).get_table_names())


def test_upgrade_downgrade_upgrade(pk_empty_database_url: str) -> None:
    migrate.upgrade(pk_empty_database_url)
    first = _tables(pk_empty_database_url)
    assert M1_TABLES | M2_TABLES <= first
    assert "leads_default" in first
    assert partitions.partition_name("leads", partitions.month_of(datetime.now(UTC))) in first

    migrate.downgrade("base", pk_empty_database_url)
    assert _tables(pk_empty_database_url) == {"alembic_version"}

    migrate.upgrade(pk_empty_database_url)
    assert _tables(pk_empty_database_url) == first


@pytest.fixture
def connection(pk_migrated_database_url: str) -> Iterator[Connection]:
    """A connection whose work is rolled back, so tests leave no rows behind."""
    engine = create_engine(pk_migrated_database_url, poolclass=NullPool)
    with engine.connect() as conn:
        yield conn
        conn.rollback()
    engine.dispose()


def test_models_match_the_migrated_schema(connection: Connection) -> None:
    context = MigrationContext.configure(connection, opts=migrate.COMPARE_OPTIONS)
    assert compare_metadata(context, Base.metadata) == []


def _user_references(url: str) -> set[tuple[str, str]]:
    engine = create_engine(url, poolclass=NullPool)
    with engine.connect() as conn:
        inspector = inspect(conn)
        return {
            (table, key["constrained_columns"][0])
            for table, _ in USER_REFERENCES
            for key in inspector.get_foreign_keys(table)
            if key["referred_table"] == "users"
        }


def _policies(url: str) -> set[str]:
    engine = create_engine(url, poolclass=NullPool)
    with engine.connect() as conn:
        return set(conn.execute(text("SELECT tablename || '.' || policyname FROM pg_policies")).scalars())


def test_0002_can_be_taken_back_alone_and_applied_again(pk_empty_database_url: str) -> None:
    url = pk_empty_database_url
    migrate.upgrade(url)
    tables, policies = _tables(url), _policies(url)
    assert _user_references(url) == USER_REFERENCES
    assert "leads.tenant_isolation" in policies and "search_tasks.crawl_queue" in policies

    migrate.downgrade("0001", url)
    assert _tables(url) == tables - M2_TABLES - M8_TABLES - SHARE_TABLES - SOURCE_CALL_TABLES
    assert _user_references(url) == set() and _policies(url) == set()

    migrate.upgrade(url)
    assert (_tables(url), _policies(url), _user_references(url)) == (tables, policies, USER_REFERENCES)


def test_the_four_roles_exist_and_only_admin_bypasses_row_security(connection: Connection) -> None:
    rows = connection.execute(
        text("SELECT rolname, rolbypassrls, rolsuper FROM pg_roles WHERE rolname LIKE 'prospektor\\_%'")
    ).all()
    assert {row.rolname for row in rows} == ROLES
    assert {row.rolname for row in rows if row.rolbypassrls} == {"prospektor_admin"}
    assert not any(row.rolsuper for row in rows)


def test_admin_owns_every_table_and_function_including_partitions(connection: Connection) -> None:
    strays = connection.execute(
        text("""
            SELECT c.relname FROM pg_class c
             WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r','p')
               AND c.relowner <> 'prospektor_admin'::regrole
        """)
    ).scalars()
    assert list(strays) == []
    definers = connection.execute(
        text("""
            SELECT p.proname, p.proowner::regrole::text AS owner, p.proconfig
              FROM pg_proc p WHERE p.pronamespace = 'public'::regnamespace AND p.prosecdef
        """)
    ).all()
    assert {row.proname for row in definers} == {
        "add_global_suppression",
        "queued_crawl_tasks",
        "pump_task_windows",
        "add_crawl_successor",
        "inbound_connections",
        "share_link_by_token",
    }
    # A definer function without a pinned search_path can be hijacked through a caller's schema.
    assert all(row.owner == "prospektor_admin" and row.proconfig == ["search_path=pg_catalog, public"] for row in definers)


def test_email_is_one_account_whatever_its_case(connection: Connection) -> None:
    tag = ids.new_id("usr")
    insert = text("INSERT INTO users (id, email, password_hash) VALUES (:id, :email, 'x')")
    connection.execute(insert, {"id": tag, "email": f"{tag}@Example.com"})
    with pytest.raises(IntegrityError), connection.begin_nested():
        connection.execute(insert, {"id": ids.new_id("usr"), "email": f"{tag.upper()}@example.COM"})
    found = connection.execute(text("SELECT id FROM users WHERE email = :email"), {"email": f"{tag}@EXAMPLE.com".upper()})
    assert found.scalar_one() == tag


def test_live_list_names_are_unique_per_org_whatever_their_case(connection: Connection) -> None:
    org_id = _org(connection)
    insert = text("INSERT INTO lists (id, org_id, name, archived_at) VALUES (:id, :org_id, :name, :archived_at)")
    row = {"org_id": org_id, "archived_at": None}
    connection.execute(insert, {**row, "id": ids.new_id("list"), "name": "Dentists"})
    with pytest.raises(IntegrityError), connection.begin_nested():
        connection.execute(insert, {**row, "id": ids.new_id("list"), "name": "dentists"})
    connection.execute(insert, {"org_id": org_id, "id": ids.new_id("list"), "name": "dentists", "archived_at": datetime.now(UTC)})
    connection.execute(insert, {**row, "org_id": _org(connection), "id": ids.new_id("list"), "name": "dentists"})


def test_usage_counter_upsert_adds_to_the_day(connection: Connection) -> None:
    org_id = _org(connection)
    upsert = text("""
        INSERT INTO usage_counters (org_id, day, metric, value) VALUES (:org_id, current_date, 'searches', :n)
        ON CONFLICT (org_id, day, metric, source, key_owner, api_key_id)
        DO UPDATE SET value = usage_counters.value + EXCLUDED.value, updated_at = now()
        RETURNING value
    """)
    assert connection.execute(upsert, {"org_id": org_id, "n": 1}).scalar_one() == 1
    assert connection.execute(upsert, {"org_id": org_id, "n": 4}).scalar_one() == 5


def test_deleting_a_user_keeps_what_they_created(connection: Connection) -> None:
    org_id, user_id = _org(connection), ids.new_id("usr")
    connection.execute(
        text("INSERT INTO users (id, email, password_hash) VALUES (:id, :email, 'x')"),
        {"id": user_id, "email": f"{user_id}@example.com"},
    )
    search_id = _search(connection, org_id)
    connection.execute(text("UPDATE searches SET created_by_user_id = :u WHERE id = :s"), {"u": user_id, "s": search_id})
    connection.execute(
        text("INSERT INTO memberships (org_id, user_id, role) VALUES (:o, :u, 'owner')"), {"o": org_id, "u": user_id}
    )
    connection.execute(text("DELETE FROM users WHERE id = :u"), {"u": user_id})
    kept = connection.execute(text("SELECT created_by_user_id FROM searches WHERE id = :s"), {"s": search_id})
    assert kept.one().created_by_user_id is None
    members = connection.execute(text("SELECT count(*) FROM memberships WHERE org_id = :o"), {"o": org_id})
    assert members.scalar_one() == 0


def _org(connection: Connection) -> str:
    org_id = ids.new_id("org")
    connection.execute(text("INSERT INTO orgs (id, name) VALUES (:id, 'Test org')"), {"id": org_id})
    return org_id


def _search(connection: Connection, org_id: str, created_at: datetime | None = None) -> str:
    search_id = ids.new_id("srch")
    connection.execute(
        text("""
            INSERT INTO searches (id, org_id, origin, params, category_query, region_query, sources, created_at)
            VALUES (:id, :org_id, 'api', '{}', 'dentists', 'Leeds', '{overture}', coalesce(:created_at, now()))
        """),
        {"id": search_id, "org_id": org_id, "created_at": created_at},
    )
    return search_id


def _task(connection: Connection, search_id: str, org_id: str, **values: object) -> int:
    row = {"lead_id": "", "stage": "crawl", "queue": "crawl", "state": "pending", "release_order": 0}
    return connection.execute(INSERT_TASK, {"search_id": search_id, "org_id": org_id, **row, **values}).rowcount


def _lead(connection: Connection, search_id: str, org_id: str, created_at: datetime, place_key: str = "p1") -> str:
    lead_id = ids.lead_id(search_id, place_key, created_at)
    connection.execute(
        text("""
            INSERT INTO leads (id, org_id, search_id, place_key, name, lat, lng, core_source)
            VALUES (:id, :org_id, :search_id, :place_key, 'Smile Dental', 53.8, -1.55, 'overture')
            ON CONFLICT (id) DO NOTHING
        """),
        {"id": lead_id, "org_id": org_id, "search_id": search_id, "place_key": place_key},
    )
    return lead_id


def test_task_key_rejects_duplicates_with_on_conflict_do_nothing(connection: Connection) -> None:
    org_id = _org(connection)
    search_id = _search(connection, org_id)
    assert _task(connection, search_id, org_id, lead_id="lead_x", stage="crawl") == 1
    assert _task(connection, search_id, org_id, lead_id="lead_x", stage="crawl") == 0
    assert _task(connection, search_id, org_id, lead_id="lead_x", stage="merge", queue="search") == 1
    assert _task(connection, search_id, org_id, stage="finalize", queue="search", state="queued") == 1
    assert _task(connection, search_id, org_id, stage="finalize", queue="search", state="queued") == 0
    count = connection.execute(
        text("SELECT count(*) FROM search_tasks WHERE search_id = :s"), {"s": search_id}
    ).scalar_one()
    assert count == 3


def test_claim_takes_a_queued_task_once_and_reclaims_an_expired_lease(connection: Connection) -> None:
    org_id = _org(connection)
    search_id = _search(connection, org_id)
    _task(connection, search_id, org_id, stage="plan", queue="search", state="queued")
    key = {"search_id": search_id, "lead_id": "", "stage": "plan"}
    lease = timedelta(seconds=120)

    claimed = connection.execute(CLAIM, {**key, "worker": "w1", "lease": lease}).one()
    assert claimed.attempts == 1
    assert claimed.input == {}
    assert connection.execute(CLAIM, {**key, "worker": "w2", "lease": lease}).first() is None

    connection.execute(
        text("UPDATE search_tasks SET lease_expires_at = now() - interval '1 second' WHERE search_id = :s"),
        {"s": search_id},
    )
    assert connection.execute(CLAIM, {**key, "worker": "w2", "lease": lease}).one().attempts == 2

    # The fencing token: the first worker's completion no longer matches.
    stale = connection.execute(
        text("""
            UPDATE search_tasks SET state = 'succeeded', finished_at = now()
             WHERE search_id = :search_id AND lead_id = :lead_id AND stage = :stage
               AND state = 'running' AND lease_owner = :worker AND attempts = :attempts
        """),
        {**key, "worker": "w1", "attempts": 1},
    )
    assert stale.rowcount == 0


def test_claim_skips_a_task_that_is_not_due(connection: Connection) -> None:
    org_id = _org(connection)
    search_id = _search(connection, org_id)
    _task(connection, search_id, org_id, stage="plan", queue="search", state="queued")
    connection.execute(
        text("UPDATE search_tasks SET not_before = now() + interval '15 seconds' WHERE search_id = :s"),
        {"s": search_id},
    )
    key = {"search_id": search_id, "lead_id": "", "stage": "plan", "worker": "w1", "lease": timedelta(seconds=60)}
    assert connection.execute(CLAIM, key).first() is None


def test_pump_fills_the_window_in_release_order(connection: Connection) -> None:
    org_id = _org(connection)
    search_id = _search(connection, org_id)
    for order in range(5):
        _task(connection, search_id, org_id, lead_id=f"lead_{order}", release_order=order)
    _task(connection, search_id, org_id, lead_id="lead_busy", state="running")
    scope = {"org": org_id, "queue": "crawl"}

    connection.execute(PUMP_LOCK, scope)
    released = connection.execute(PUMP, {**scope, "window": 3}).all()
    assert sorted(row.lead_id for row in released) == ["lead_0", "lead_1"]

    connection.execute(PUMP_LOCK, scope)
    assert connection.execute(PUMP, {**scope, "window": 3}).all() == []

    connection.execute(PUMP_LOCK, scope)
    assert len(connection.execute(PUMP, {**scope, "window": 20}).all()) == 3


def test_lead_lands_in_its_month_partition_and_is_idempotent(connection: Connection) -> None:
    created_at = datetime.now(UTC)
    org_id = _org(connection)
    search_id = _search(connection, org_id, created_at)
    lead_id = _lead(connection, search_id, org_id, created_at)
    assert _lead(connection, search_id, org_id, created_at) == lead_id

    month = partitions.partition_name("leads", partitions.month_of(created_at))
    assert connection.execute(text(f"SELECT count(*) FROM {month} WHERE id = :id"), {"id": lead_id}).scalar_one() == 1
    assert connection.execute(text("SELECT count(*) FROM leads_default")).scalar_one() == 0


def test_deleting_a_search_removes_its_leads_contacts_sources_and_tasks(connection: Connection) -> None:
    created_at = datetime.now(UTC)
    org_id = _org(connection)
    search_id = _search(connection, org_id, created_at)
    lead_id = _lead(connection, search_id, org_id, created_at)
    row = {"lead_id": lead_id, "org_id": org_id, "search_id": search_id}
    connection.execute(
        text("""
            INSERT INTO lead_contacts (lead_id, kind, value, source, org_id, search_id, key_scope, fetched_at)
            VALUES (:lead_id, 'email', 'info@smile.example', 'overture', :org_id, :search_id, 'platform', now()),
                   (:lead_id, 'email', 'info@smile.example', 'site_crawl', :org_id, :search_id, 'platform', now())
        """),
        row,
    )
    connection.execute(
        text("""
            INSERT INTO lead_sources (lead_id, source, source_record_id, org_id, search_id, key_scope, fetched_at)
            VALUES (:lead_id, 'overture', 'ovt-1', :org_id, :search_id, 'platform', now())
        """),
        row,
    )
    _task(connection, search_id, org_id, lead_id=lead_id)

    connection.execute(text("DELETE FROM searches WHERE id = :id"), {"id": search_id})
    for table in ("leads", "lead_contacts", "lead_sources", "search_tasks"):
        left = connection.execute(text(f"SELECT count(*) FROM {table} WHERE search_id = :s"), {"s": search_id})
        assert left.scalar_one() == 0


@pytest.mark.parametrize("source", CUSTOMER_SOURCES)
def test_customer_key_value_must_be_customer_scope_and_name_its_connection(
    connection: Connection, source: str
) -> None:
    created_at = datetime.now(UTC)
    org_id = _org(connection)
    search_id = _search(connection, org_id, created_at)
    lead_id = _lead(connection, search_id, org_id, created_at)
    insert = text("""
        INSERT INTO lead_contacts (lead_id, kind, value, source, org_id, search_id, key_scope, connection_id, fetched_at)
        VALUES (:lead_id, 'phone', '+441130000000', :source, :org_id, :search_id, :scope, :connection, now())
    """)
    row = {"lead_id": lead_id, "source": source, "org_id": org_id, "search_id": search_id}

    for scope, connection_id in (("platform", None), ("customer", None)):
        with pytest.raises(IntegrityError), connection.begin_nested():
            connection.execute(insert, {**row, "scope": scope, "connection": connection_id})
    connection.execute(insert, {**row, "scope": "customer", "connection": "conn_1"})


@pytest.mark.parametrize("source", CUSTOMER_SOURCES)
def test_shared_caches_cannot_hold_a_customer_key_source(connection: Connection, source: str) -> None:
    digest = hashlib.sha256(b"someone@example.com").digest()
    inserts = [
        "INSERT INTO site_cache (url_key, domain, source, status, extractor_version, fetched_at, expires_at)"
        " VALUES ('example.com', 'example.com', :source, 'ok', 1, now(), now())",
        "INSERT INTO verification_cache (email_hash, provider, status, checked_at, expires_at)"
        " VALUES (:digest, :source, 'ok', now(), now())",
        "INSERT INTO email_finder_cache (domain, provider, found, checked_at, expires_at)"
        " VALUES ('example.com', :source, true, now(), now())",
        "INSERT INTO geocode_cache (query_key, provider, found, fetched_at, expires_at)"
        " VALUES ('leeds', :source, true, now(), now())",
        "INSERT INTO source_snapshots (source, release, status, storage_prefix, schema_version)"
        " VALUES (:source, '2026-10-01', 'ready', 'places/', 1)",
    ]
    for statement in inserts:
        params = {"source": source, "digest": digest} if ":digest" in statement else {"source": source}
        with pytest.raises(IntegrityError), connection.begin_nested():
            connection.execute(text(statement), params)


def test_global_suppression_is_unique_per_hash_and_takes_only_its_sources(connection: Connection) -> None:
    digest = hashlib.sha256(ids.new_id("tok").encode()).digest()
    insert = text("""
        INSERT INTO suppression_entries (org_id, kind, value_hash, source)
        VALUES (NULL, 'email', :digest, :source)
        ON CONFLICT (org_id, kind, value_hash) DO NOTHING
    """)
    assert connection.execute(insert, {"digest": digest, "source": "v1_migration"}).rowcount == 1
    assert connection.execute(insert, {"digest": digest, "source": "v1_migration"}).rowcount == 0
    with pytest.raises(IntegrityError), connection.begin_nested():
        connection.execute(insert, {"digest": hashlib.sha256(b"other").digest(), "source": "manual"})


@pytest.mark.asyncio
async def test_async_session_writes_and_reads_a_model(pk_migrated_database_url: str) -> None:
    engine = create_async_engine(pk_migrated_database_url, poolclass=NullPool)
    sessions = create_session_factory(engine)
    org_id = ids.new_id("org")
    try:
        async with sessions() as session, session.begin():
            await set_org(session, org_id)
            session.add(Org(id=org_id, name="Async org"))
        async with sessions() as session:
            org = (await session.execute(select(Org).where(Org.id == org_id))).scalar_one()
            assert (org.name, org.credit_balance, org.settings) == ("Async org", 0, {})
            assert org.created_at.tzinfo is not None
            await session.delete(org)
            await session.commit()
    finally:
        await engine.dispose()
