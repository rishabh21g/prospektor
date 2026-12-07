"""The scheduler's `org.purge` job: what a soft-deleted organisation holds goes after 30 days.

The first part needs nothing: the job, the batches, and what the statements and the schema let the
purge reach. The second needs `PROSPEKTOR_TEST_DATABASE_URL`: what is removed, what is kept, that a
repeat and two runs at once change nothing more, and that no other organisation loses a row.
"""

import asyncio
from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from api_v2_fixtures import Stack, lead, stack  # noqa: F401  (`stack` is a fixture)
from sqlalchemy import text
from sqlalchemy.sql.elements import TextClause

from prospektor.core import credits, ids
from prospektor.core.identity import api_keys
from prospektor.core.identity.orgs import PURGE_AFTER
from prospektor.db import Base, models
from prospektor.db.engine import create_engine, create_session_factory
from prospektor.pipeline.models import Search
from prospektor.storage import lists, org_purge
from prospektor.storage.objects import LocalObjectStore, export_key
from prospektor.storage.org_purge import DELETED_FIRST, KEPT, Purged
from prospektor.storage.redis import MemoryCoordination
from prospektor.workers.scheduler_jobs import ORG_PURGE, JobContext, build_jobs, last_run_key, purge_orgs, run_job
from prospektor.workers.submit import OrgDeleted, submit_search

pytestmark = pytest.mark.asyncio

SHARED_CACHES = ("site_cache", "verification_cache", "email_finder_cache", "geocode_cache", "source_snapshots")


# The job and the batches, over fakes


class _Transaction:
    def __init__(self, outcomes: list[str]):
        self.outcomes = outcomes

    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, kind: Any, error: Any, trace: Any) -> None:
        self.outcomes.append("rollback" if error else "commit")


class Batches:
    """A session factory that answers each statement of the purge from a script, one list per statement."""

    def __init__(self, script: dict[Any, list[Any]]):
        self.script = {statement: list(answers) for statement, answers in script.items()}
        self.log: list[tuple[Any, dict[str, Any]]] = []
        self.transactions: list[str] = []

    def __call__(self) -> "Batches":
        return self

    async def __aenter__(self) -> "Batches":
        return self

    async def __aexit__(self, kind: Any, error: Any, trace: Any) -> None:
        return None

    def begin(self) -> "_Transaction":
        return _Transaction(self.transactions)

    async def execute(self, statement: Any, params: Any = None) -> Any:
        self.log.append((statement, dict(params or {})))
        answers = self.script.get(statement)
        answer = answers.pop(0) if answers else 0
        return SimpleNamespace(rowcount=answer, first=lambda: answer or None, scalars=lambda: answer)

    def ran(self, statement: Any) -> list[dict[str, Any]]:
        return [params for run, params in self.log if run is statement]

    def audits(self) -> list[dict[str, Any]]:
        found = (statement for statement, _ in self.log if getattr(getattr(statement, "table", None), "name", None) == "audit_log")
        return [statement.compile().params for statement in found]


async def test_an_org_is_purged_batch_by_batch_and_audited_once_with_the_totals() -> None:
    sessions = Batches({
        org_purge._CLAIM: [1, 1, 1, 1],
        org_purge._DELETE_LEADS: [3, 3, 1],
        org_purge._DELETE_SEARCHES: [2, 1],
        org_purge._DELETE_LISTS: [4],
        org_purge._DELETE_SUPPRESSION: [5],
    })  # fmt: skip

    purged = await org_purge.purge(sessions, "org_a", lead_batch=3, search_batch=2, pause_s=0)  # type: ignore[arg-type]

    assert purged == Purged(done=True, leads=7, searches=3, lists=4, suppression_entries=5)
    # Two full batches of leads, a full batch of searches, then the rest: four short transactions.
    assert sessions.transactions == ["commit"] * 4
    assert len(sessions.ran(org_purge._DELETE_LEADS)) == 4 and len(sessions.ran(org_purge._DELETE_SEARCHES)) == 2
    assert sessions.ran(org_purge._DELETE_ORG) == [{"org_id": "org_a"}]
    [audited] = sessions.audits()
    assert (audited["action"], audited["org_id"], audited["actor_type"], audited["target_id"]) == ("org.purged", "org_a", "system", "org_a")
    assert audited["meta"] == {"leads": 7, "searches": 3, "lists": 4, "suppression_entries": 5}
    # The org row goes last, and every statement was about this org alone.
    assert sessions.log[-1][0] is org_purge._DELETE_ORG
    assert all(params.get("org_id") == "org_a" for statement, params in sessions.log if isinstance(statement, TextClause))


async def test_an_org_that_is_not_due_or_that_another_run_holds_is_left_alone() -> None:
    sessions = Batches({org_purge._CLAIM: [0]})

    purged = await org_purge.purge(sessions, "org_a", pause_s=0)  # type: ignore[arg-type]

    assert purged == Purged() and [statement for statement, _ in sessions.log] == [org_purge._CLAIM]
    assert sessions.ran(org_purge._CLAIM) == [{"org_id": "org_a", "after": PURGE_AFTER}] and PURGE_AFTER == timedelta(days=30)

    # Taken over half-way: this run stops at once, deletes nothing more and audits nothing.
    sessions = Batches({org_purge._CLAIM: [1, 0], org_purge._DELETE_LEADS: [2]})
    purged = await org_purge.purge(sessions, "org_a", lead_batch=2, pause_s=0)  # type: ignore[arg-type]
    assert purged == Purged(leads=2) and sessions.audits() == [] and sessions.ran(org_purge._DELETE_ORG) == []


def _statements() -> dict[str, str]:
    found = {name: value for name, value in vars(org_purge).items() if isinstance(value, TextClause)}
    return {name: " ".join(str(statement).split()) for name, statement in found.items()}


async def test_every_statement_names_the_one_org_and_none_names_a_shared_cache_or_a_kept_table() -> None:
    statements = _statements()
    assert len(statements) == 7
    for name, sql in statements.items():
        assert not any(table in sql for table in (*SHARED_CACHES, *KEPT)), name
        if name == "_DUE":
            # The one read across orgs: ids of orgs deleted long enough ago, and nothing else.
            assert sql.startswith("SELECT o.id FROM orgs o WHERE o.deleted_at <= now() - CAST(:after AS interval)")
            continue
        assert ("org_id = :org_id" in sql) or ("o.id = :org_id" in sql) or ("WHERE id = :org_id" in sql), name
        # A delete is never wider than the org: no statement deletes by anything but the org's id.
        if sql.startswith("DELETE"):
            assert sql.split(" WHERE ", 1)[1].startswith(("org_id = :org_id", "id = :org_id")), name
    # Only an org that was soft-deleted can lose its row, and only once its searches have ended.
    assert "deleted_at IS NOT NULL" in statements["_DELETE_ORG"]
    for name in ("_DUE", "_CLAIM"):
        assert "NOT EXISTS (SELECT 1 FROM searches s WHERE s.org_id = o.id AND s.status IN ('queued','running','cancelling'))" in statements[name]
    assert statements["_CLAIM"].endswith("FOR UPDATE OF o SKIP LOCKED")


async def test_every_table_that_names_an_org_is_deleted_cascades_or_is_kept_on_purpose() -> None:
    """A new table with an `org_id` must say what the purge does with it, or this fails."""
    statements = " ".join(_statements().values())
    for name, table in Base.metadata.tables.items():
        to_org = [key for key in table.foreign_keys if key.column.table.name == "orgs"]
        if name in KEPT:
            assert "org_id" in table.c and not to_org, f"{name} must not hold the org row in place"
        elif name in DELETED_FIRST:
            parents = {key.column.table.name for key in table.foreign_keys if key.ondelete == "CASCADE"}
            assert f"DELETE FROM {name} " in statements or parents & {"leads", "searches", "lists"}, name
        elif "org_id" in table.c or to_org:
            assert to_org and all(key.ondelete in ("CASCADE", "SET NULL") for key in to_org), f"{name}: the purge does not reach it"


class NoSessions:
    def __call__(self) -> "NoSessions":
        return self

    async def __aenter__(self) -> "NoSessions":
        return self

    async def __aexit__(self, kind: Any, error: Any, trace: Any) -> None:
        return None


async def test_the_job_removes_each_due_orgs_export_files_then_its_rows(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    objects = LocalObjectStore(tmp_path)

    async def one(chunk: bytes) -> AsyncIterator[bytes]:
        yield chunk

    for org_id in ("org_a", "org_b", "org_live"):
        await objects.put(export_key(org_id, "exp_1", "csv"), one(b"name\n"))
    seen: list[tuple[str, bool]] = []

    async def due(session: Any, *, limit: int) -> list[str]:
        return ["org_a", "org_b"]

    async def purge(sessions: Any, org_id: str) -> Purged:
        seen.append((org_id, await objects.exists(export_key(org_id, "exp_1", "csv"))))
        return Purged(done=org_id == "org_a", leads=3, searches=1)

    monkeypatch.setattr(org_purge, "due", due)
    monkeypatch.setattr(org_purge, "purge", purge)
    ctx = JobContext(sessions=NoSessions(), store=MemoryCoordination(), objects=objects)  # type: ignore[arg-type]
    job = build_jobs()[ORG_PURGE]

    counts = await run_job(ctx, job)

    assert (job.interval_s, job.run) == (24 * 60 * 60, purge_orgs)
    # The files had gone before the rows that named them did; a live org's files are not looked at.
    assert seen == [("org_a", False), ("org_b", False)]
    assert await objects.exists(export_key("org_live", "exp_1", "csv"))
    assert counts == {"due": 2, "purged": 1, "leads": 6, "searches": 2}
    assert await ctx.store.get(last_run_key(ORG_PURGE)) is not None


# On Postgres

ORG_TABLES = sorted(name for name, table in Base.metadata.tables.items() if "org_id" in table.c)


@pytest_asyncio.fixture
async def admin(pk_migrated_database_url: str) -> AsyncIterator[Any]:
    # As the scheduler's own role: it crosses orgs, so row-level security is not what keeps it in.
    engine = create_engine(pk_migrated_database_url, role="prospektor_admin", pool_size=4, max_overflow=0)
    yield create_session_factory(engine)
    await engine.dispose()


async def _holding(stack: Stack, org_id: str, *, deleted_days_ago: int | None) -> str:
    """Give `org_id` a row in every kind of table an org fills, and a file. Returns its search."""
    user_id = ids.new_id("usr")
    found = [lead(f"{org_id}-{n}", f"Dental {n}", website=f"https://d{n}.example.com", emails=(f"info@d{n}.example.com",)) for n in range(5)]
    search_id, lead_ids = await stack.seed_search(org_id, found)
    async with stack.owner() as session, session.begin():
        session.add(models.User(id=user_id, email=f"{user_id}@purge.test", password_hash="x"))
        await session.flush()
        await session.execute(text("INSERT INTO memberships (org_id, user_id, role) VALUES (:o, :u, 'owner')"), {"o": org_id, "u": user_id})
        await api_keys.create(session, org_id, created_by=user_id)
        await credits.grant(session, org_id, 100, reason="test")
        await credits.record_usage(session, org_id, {"searches": 1})
        made = await lists.create(session, org_id, name="Keep", description="", user_id=user_id)
        await session.execute(
            text("INSERT INTO list_leads (list_id, lead_id, org_id) VALUES (:list, :lead, :o)"),
            {"list": made.id, "lead": lead_ids[0], "o": org_id},
        )
        await session.execute(
            text("INSERT INTO suppression_entries (org_id, kind, value_hash) VALUES (:o, 'email', :hash)"),
            {"o": org_id, "hash": bytes(32)},
        )
        session.add(models.Export(id=ids.new_id("exp"), org_id=org_id, selection={"search_id": search_id}, actor_type="user"))
        if deleted_days_ago is not None:
            await session.execute(
                text("UPDATE orgs SET deleted_at = now() - make_interval(days => :days) WHERE id = :o"),
                {"days": deleted_days_ago, "o": org_id},
            )

    async def one() -> AsyncIterator[bytes]:
        yield b"name\n"

    await stack.objects.put(export_key(org_id, "exp_1", "csv"), one())
    return search_id


async def _rows(stack: Stack, org_id: str) -> dict[str, int]:
    return {table: await stack.scalar(f"SELECT count(*) FROM {table} WHERE org_id = :o", o=org_id) for table in ORG_TABLES}


async def _caches(stack: Stack) -> dict[str, int]:
    return {table: await stack.scalar(f"SELECT count(*) FROM {table}") for table in SHARED_CACHES}


async def _new_org(stack: Stack) -> str:
    org_id = ids.new_id("org")
    async with stack.owner() as session, session.begin():
        session.add(models.Org(id=org_id, name="Recent"))
    return org_id


async def test_pg_a_due_org_loses_everything_but_its_ledger_and_audit_rows_and_no_other_org_loses_a_row(stack: Stack, admin: Any) -> None:
    recent = await _new_org(stack)
    await _holding(stack, stack.org_a, deleted_days_ago=31)
    await _holding(stack, recent, deleted_days_ago=29)
    await _holding(stack, stack.org_b, deleted_days_ago=None)
    before = {org_id: await _rows(stack, org_id) for org_id in (stack.org_a, recent, stack.org_b)}
    caches = await _caches(stack)
    assert all(before[stack.org_a][table] for table in ("leads", "lead_contacts", "lead_sources", "lists", "list_leads", "searches"))

    async with admin() as session:
        due = await org_purge.due(session, limit=1_000)
    assert stack.org_a in due and recent not in due and stack.org_b not in due

    # Small batches, so the purge takes several transactions.
    purged = await org_purge.purge(admin, stack.org_a, lead_batch=2, search_batch=1, pause_s=0)

    assert purged == Purged(done=True, leads=5, searches=1, lists=1, suppression_entries=1)
    after = await _rows(stack, stack.org_a)
    assert {table for table, count in after.items() if count} == set(KEPT)
    assert after["credit_ledger"] == before[stack.org_a]["credit_ledger"] == 1
    assert after["audit_log"] == before[stack.org_a]["audit_log"] + 1
    assert await stack.scalar("SELECT count(*) FROM orgs WHERE id = :o", o=stack.org_a) == 0
    meta = await stack.scalar("SELECT meta FROM audit_log WHERE org_id = :o AND action = 'org.purged'", o=stack.org_a)
    assert meta == {"leads": 5, "searches": 1, "lists": 1, "suppression_entries": 1}
    # An org deleted 29 days ago, a live org and the shared caches are exactly as they were.
    assert await _rows(stack, recent) == before[recent] and await _rows(stack, stack.org_b) == before[stack.org_b]
    assert await _caches(stack) == caches
    assert await stack.scalar("SELECT count(*) FROM orgs WHERE id IN (:a, :b)", a=recent, b=stack.org_b) == 2

    # Asked by name, neither can be purged: one is not due, the other was never deleted.
    for org_id in (recent, stack.org_b):
        assert await org_purge.purge(admin, org_id, pause_s=0) == Purged()
        assert await _rows(stack, org_id) == before[org_id]

    # A repeat finds nothing and writes nothing.
    assert await org_purge.purge(admin, stack.org_a, pause_s=0) == Purged()
    assert await stack.scalar("SELECT count(*) FROM audit_log WHERE org_id = :o AND action = 'org.purged'", o=stack.org_a) == 1
    # Nothing can be submitted for an org that is gone.
    async with stack.owner() as session, session.begin():
        with pytest.raises((OrgDeleted, credits.UnknownOrg)):
            await submit_search(session, stack.org_a, Search(category="dentist", region="Leeds", limit=10))


async def test_pg_runs_at_once_purge_an_org_once(stack: Stack, admin: Any) -> None:
    await _holding(stack, stack.org_a, deleted_days_ago=40)
    await _holding(stack, stack.org_b, deleted_days_ago=None)
    theirs = await _rows(stack, stack.org_b)

    runs = [org_purge.purge(admin, stack.org_a, lead_batch=1, search_batch=1, pause_s=0) for _ in range(4)]
    results = await asyncio.gather(*runs)

    # Whichever run held the row for the last batch finished it; the batches add up to the org's rows.
    assert sum(result.done for result in results) == 1
    assert sum(result.leads for result in results) == 5 and sum(result.searches for result in results) == 1
    assert {table for table, count in (await _rows(stack, stack.org_a)).items() if count} == set(KEPT)
    assert await stack.scalar("SELECT count(*) FROM audit_log WHERE org_id = :o AND action = 'org.purged'", o=stack.org_a) == 1
    assert await _rows(stack, stack.org_b) == theirs


async def test_pg_an_org_with_a_search_still_open_waits_for_the_reaper(stack: Stack, admin: Any) -> None:
    search_id = await _holding(stack, stack.org_a, deleted_days_ago=31)
    async with stack.owner() as session, session.begin():
        await session.execute(text("UPDATE searches SET status = 'cancelling' WHERE id = :s"), {"s": search_id})
    before = await _rows(stack, stack.org_a)

    async with admin() as session:
        assert stack.org_a not in await org_purge.due(session, limit=1_000)
    assert await org_purge.purge(admin, stack.org_a, pause_s=0) == Purged()
    assert await _rows(stack, stack.org_a) == before

    async with stack.owner() as session, session.begin():
        await session.execute(text("UPDATE searches SET status = 'cancelled' WHERE id = :s"), {"s": search_id})
    assert (await org_purge.purge(admin, stack.org_a, pause_s=0)).done


async def test_pg_the_job_purges_due_orgs_and_their_files_and_is_safe_to_run_again(stack: Stack, admin: Any) -> None:
    await _holding(stack, stack.org_a, deleted_days_ago=31)
    await _holding(stack, stack.org_b, deleted_days_ago=None)
    theirs = await _rows(stack, stack.org_b)
    ctx = JobContext(sessions=admin, store=MemoryCoordination(), objects=stack.objects)
    job = build_jobs()[ORG_PURGE]

    first, again = await run_job(ctx, job), await run_job(ctx, job)

    # The database is shared with other tests, whose own due orgs a run may also purge.
    assert first is not None and first["purged"] >= 1 and first["leads"] >= 5
    assert again is not None and again["purged"] == 0
    assert await stack.scalar("SELECT count(*) FROM orgs WHERE id = :o", o=stack.org_a) == 0
    assert not await stack.objects.exists(export_key(stack.org_a, "exp_1", "csv"))
    assert await stack.objects.exists(export_key(stack.org_b, "exp_1", "csv"))
    assert await _rows(stack, stack.org_b) == theirs
