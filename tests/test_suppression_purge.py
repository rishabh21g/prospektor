"""The scheduler's `suppression.purge` job.

The first part needs nothing: the job the API enqueues is one the scheduler runs, and how runs are
locked. The second needs `PROSPEKTOR_TEST_DATABASE_URL`: what is removed, from whom, and that runs
at once remove each row once.
"""

import asyncio
from collections.abc import Iterator
from typing import Any

import pytest
from api_v2_fixtures import Stack, lead, stack  # noqa: F401  (`stack` is a fixture)
from sqlalchemy import text

from prospektor import tasks
from prospektor.core.suppression import _hash
from prospektor.interfaces.api_v2.routers.suppression import PurgeJob
from prospektor.storage import suppression_purge
from prospektor.storage.redis import MemoryCoordination
from prospektor.storage.suppression_purge import Purged
from prospektor.tasks import registry
from prospektor.workers import scheduler
from prospektor.workers.scheduler_jobs import (
    JOB_QUEUE,
    JOB_TASK,
    SUPPRESSION_PURGE,
    JobContext,
    JobMessage,
    build_jobs,
    job_lock_key,
    last_run_key,
    purge_suppressed,
    run_job,
)

pytestmark = pytest.mark.asyncio


class NoSessions:
    """A session factory for a purge that is stubbed: the job opens one transaction around it."""

    def __init__(self) -> None:
        self.outcomes: list[str] = []

    def __call__(self) -> "NoSessions":
        return self

    async def __aenter__(self) -> "NoSessions":
        return self

    async def __aexit__(self, kind: Any, error: Any, trace: Any) -> None:
        self.outcomes.append("rollback" if error else "commit")

    def begin(self) -> "NoSessions":
        return self


@pytest.fixture
def in_memory_queue() -> Iterator[None]:
    registry.clear()
    tasks.use_in_memory()
    tasks.task(JOB_TASK, queue=JOB_QUEUE, message_type=JobMessage)(scheduler.run_scheduled_job)
    yield
    scheduler.use_context(None)
    registry.clear()
    tasks.use_redis()


def stub_purge(monkeypatch: pytest.MonkeyPatch, gate: asyncio.Event | None = None) -> list[int | None]:
    asked: list[int | None] = []

    async def purge(session: Any, entry_id: int | None = None) -> Purged:
        asked.append(entry_id)
        if gate is not None:
            await gate.wait()
        return Purged(contacts={"org_a": 2, "org_b": 1}, leads=2, verifications=1, sites=0)

    monkeypatch.setattr(suppression_purge, "purge", purge)
    return asked


async def test_the_job_the_api_enqueues_is_one_the_scheduler_runs(monkeypatch: pytest.MonkeyPatch, in_memory_queue) -> None:
    asked = stub_purge(monkeypatch)
    sessions = NoSessions()
    scheduler.use_context(JobContext(sessions=sessions, store=MemoryCoordination()))  # type: ignore[arg-type]
    sent = PurgeJob(args={"entry_id": 77})

    assert sent.job == SUPPRESSION_PURGE and SUPPRESSION_PURGE in build_jobs()
    # The API's message, as the scheduler's handler reads it off the queue.
    await scheduler.run_scheduled_job(JobMessage.model_validate(sent.model_dump()))

    assert asked == [77] and set(sessions.outcomes) == {"commit"}


async def test_the_periodic_run_covers_every_global_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    asked = stub_purge(monkeypatch)
    ctx = JobContext(sessions=NoSessions(), store=MemoryCoordination())  # type: ignore[arg-type]

    counts = await run_job(ctx, build_jobs()[SUPPRESSION_PURGE])

    assert asked == [None]
    assert counts == {"contacts": 3, "orgs": 2, "leads": 2, "verification_cache": 1, "site_cache": 0}
    assert await ctx.store.get(last_run_key(SUPPRESSION_PURGE)) is not None


async def test_two_entries_are_purged_side_by_side_and_one_entry_once(monkeypatch: pytest.MonkeyPatch) -> None:
    gate = asyncio.Event()
    asked = stub_purge(monkeypatch, gate)
    store = MemoryCoordination()
    ctx = JobContext(sessions=NoSessions(), store=store)  # type: ignore[arg-type]
    job = build_jobs()[SUPPRESSION_PURGE]

    runs = [asyncio.create_task(run_job(ctx, job, {"entry_id": entry})) for entry in (1, 2, 1, 2, 1)]
    periodic = asyncio.create_task(run_job(ctx, job))
    await asyncio.sleep(0.01)
    # One run per distinct entry, and the periodic one beside them: a second confirmation is not
    # dropped because another entry's purge holds the job's lock.
    assert sorted(asked, key=str) == [1, 2, None]
    gate.set()
    results = await asyncio.gather(*runs, periodic)

    assert [result is None for result in results] == [False, False, True, True, True, False]
    assert await store.get(job_lock_key(SUPPRESSION_PURGE, {"entry_id": 1})) is None
    assert await store.get(job_lock_key(SUPPRESSION_PURGE)) is None


async def test_a_run_for_one_entry_does_not_postpone_the_periodic_run(monkeypatch: pytest.MonkeyPatch) -> None:
    stub_purge(monkeypatch)
    ctx = JobContext(sessions=NoSessions(), store=MemoryCoordination())  # type: ignore[arg-type]
    job = build_jobs()[SUPPRESSION_PURGE]

    await run_job(ctx, job, {"entry_id": 5})
    assert await ctx.store.get(last_run_key(SUPPRESSION_PURGE)) is None
    assert job_lock_key("x", {"b": 1, "a": 2}) == job_lock_key("x", {"a": 2, "b": 1}) != job_lock_key("x")


async def test_an_orgs_entry_never_reaches_another_org_and_never_a_shared_cache() -> None:
    contacts = " ".join(str(suppression_purge._DELETE_CONTACTS).split())
    assert "(e.org_id IS NULL OR e.org_id = c.org_id)" in contacts and "c.kind = 'email'" in contacts
    for statement in (suppression_purge._DELETE_VERIFICATIONS, suppression_purge._DELETE_SITES):
        assert "e.org_id IS NULL AND" in " ".join(str(statement).split())
    # With no entry named, only the global list is applied: an org's own entry is purged when asked for.
    assert "CAST(:entry_id AS bigint) IS NULL AND e.org_id IS NULL" in contacts


# On Postgres


async def _entry(stack: Stack, org_id: str | None, kind: str, value: str) -> int:
    source = "manual" if org_id else "removal_request"
    async with stack.owner() as session, session.begin():
        inserted = await session.execute(
            text(
                "INSERT INTO suppression_entries (org_id, kind, value_hash, source, source_ref) "
                "VALUES (:org, :kind, :hash, :source, :ref) RETURNING id"
            ),
            {"org": org_id, "kind": kind, "hash": bytes.fromhex(_hash(value)), "source": source, "ref": None if org_id else "tok_test"},
        )
        return inserted.scalar_one()


async def _emails(stack: Stack, org_id: str) -> list[str]:
    async with stack.owner() as session:
        found = await session.execute(
            text("SELECT value FROM lead_contacts WHERE org_id = :org AND kind = 'email' ORDER BY value"), {"org": org_id}
        )
        return [row.value for row in found]


def _context(stack: Stack) -> JobContext:
    return JobContext(sessions=stack.owner, store=MemoryCoordination())


def _leads(tag: str) -> list[Any]:
    return [
        lead(f"{tag}-1", "Gone Dental", website=f"https://gone-{tag}.com", emails=(f"info@gone-{tag}.com", f"jo@mail.gone-{tag}.com")),
        lead(f"{tag}-2", "Kept Dental", website=f"https://kept-{tag}.com", emails=(f"info@kept-{tag}.com", f"one@kept-{tag}.com")),
    ]


async def test_pg_a_global_domain_entry_removes_matching_emails_in_every_org_once(stack: Stack) -> None:
    tag = stack.org_a[-6:].lower()
    _, ids_a = await stack.seed_search(stack.org_a, _leads(tag))
    await stack.seed_search(stack.org_b, _leads(tag))
    entry = await _entry(stack, None, "domain", f"gone-{tag}.com")
    kept = [f"info@kept-{tag}.com", f"one@kept-{tag}.com"]

    # Eight runs at once, on eight connections: every row is removed by exactly one of them.
    runs = await asyncio.gather(*(purge_suppressed(_context(stack), entry) for _ in range(8)))

    assert sum(run["contacts"] for run in runs) == 4 and sum(run["leads"] for run in runs) >= 2
    assert await _emails(stack, stack.org_a) == kept and await _emails(stack, stack.org_b) == kept
    flags = await stack.scalar("SELECT has_email FROM leads WHERE id = :id", id=ids_a[0])
    phones = await stack.scalar("SELECT count(*) FROM lead_contacts WHERE lead_id = :id AND kind = 'phone'", id=ids_a[0])
    assert flags is False and phones == 1
    assert await stack.scalar("SELECT has_email FROM leads WHERE id = :id", id=ids_a[1]) is True
    # Each org is told once per run that removed something of its own, with a count and no value.
    told = await stack.scalar(
        "SELECT sum((meta ->> 'contacts')::int) FROM audit_log WHERE action = 'suppression.purged' AND org_id = :org",
        org=stack.org_a,
    )
    assert told == 2
    # Again: nothing left, and nothing more is written.
    assert (await purge_suppressed(_context(stack), entry))["contacts"] == 0


async def test_pg_an_email_entry_removes_that_address_and_its_cached_verification(stack: Stack) -> None:
    tag = stack.org_a[-6:].lower()
    await stack.seed_search(stack.org_a, _leads(tag))
    address = f"one@kept-{tag}.com"
    async with stack.owner() as session, session.begin():
        await session.execute(
            text(
                "INSERT INTO verification_cache (email_hash, provider, status, checked_at, expires_at) "
                "VALUES (:hash, 'millionverifier', 'ok', now(), now() + interval '30 days')"
            ),
            {"hash": bytes.fromhex(_hash(address))},
        )
    entry = await _entry(stack, None, "email", address)

    counts = await purge_suppressed(_context(stack), entry)

    assert (counts["contacts"], counts["verification_cache"]) == (1, 1)
    assert address not in await _emails(stack, stack.org_a) and f"info@kept-{tag}.com" in await _emails(stack, stack.org_a)


async def test_pg_an_orgs_own_entry_reaches_only_that_org_and_the_periodic_run_only_the_global_list(stack: Stack) -> None:
    tag = stack.org_a[-6:].lower()
    await stack.seed_search(stack.org_a, _leads(tag))
    await stack.seed_search(stack.org_b, _leads(tag))
    own = await _entry(stack, stack.org_a, "domain", f"kept-{tag}.com")
    await _entry(stack, None, "domain", f"gone-{tag}.com")  # confirmed before any purge ran

    # The periodic run applies the global list, in every org, and leaves an org's own entries alone.
    await purge_suppressed(_context(stack))
    assert await _emails(stack, stack.org_a) == await _emails(stack, stack.org_b) == [f"info@kept-{tag}.com", f"one@kept-{tag}.com"]

    counts = await purge_suppressed(_context(stack), own)
    assert counts["contacts"] == 2 and counts["orgs"] == 1
    assert await _emails(stack, stack.org_a) == []
    assert await _emails(stack, stack.org_b) == [f"info@kept-{tag}.com", f"one@kept-{tag}.com"]
