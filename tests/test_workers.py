"""A search through the worker handlers, on a real Postgres with an in-memory queue and fake Redis.

Needs PROSPEKTOR_TEST_DATABASE_URL; skipped without it. Nothing here touches the network.
"""

import asyncio
import os
import re
import secrets
import time
from datetime import UTC, datetime, timedelta

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import event, text
from test_pipeline import home  # noqa: F401  (fixture: a home with a local Overture cache)
from test_stages import FakePlaces, dataset_lead, mx_is_fine

from prospektor import tasks
from prospektor.core import credits, ids
from prospektor.core.models import Contact, Found, SiteResult
from prospektor.crawl.fetch import Fetcher
from prospektor.crawl.politeness import DomainGate, UrlLock
from prospektor.db import Role, create_engine, create_session_factory, models
from prospektor.pipeline.local import Parts, run_local
from prospektor.pipeline.local_ports import OvertureExtract
from prospektor.pipeline.models import Search
from prospektor.storage import sweeps, task_store
from prospektor.storage.leads import PgLeads
from prospektor.storage.protocol import ProtocolSettings, TaskKey
from prospektor.storage.redis import MemoryCoordination, cancel_key
from prospektor.storage.scratch import MemoryKeyValue
from prospektor.tasks import brokers, registry
from prospektor.workers import crawl as crawl_worker
from prospektor.workers import dispatch, enrich, graph, runtime, scheduler_jobs, search
from prospektor.workers.runtime import MemoryProgress, Runtime
from prospektor.workers.submit import announce_cancel, request_cancel, submit_search

pytestmark = pytest.mark.asyncio

HANDLERS = {
    "search.run": search.run_search,
    "search.stage": search.run_search_stage,
    "search.cancel": search.cancel_search,
    "lead.merge": search.merge_lead,
    "crawl.lead": crawl_worker.crawl_lead,
    "lead.enrich": enrich.enrich_lead,
    "lead.score": enrich.score_lead,
    "lead.opener": enrich.draft_opener,
}
SYDNEY = dict(category="dentist", region="-33.8688,151.2093", radius_km=5)
GRANTED = 100_000
CRAWL_WINDOW = 20
TENANT_WRITE = re.compile(
    r"\b(leads|lead_contacts|lead_sources|search_events|suppression_entries|verification_cache|geocode_cache)\b"
    r"|\b(UPDATE|INSERT\s+INTO|DELETE\s+FROM)\s+searches\b",
    re.IGNORECASE,
)


class Killed(BaseException):
    """Stands in for a process that dies: nothing after it runs, not even the failure path."""


async def site_with_an_email(url, fetcher, robots, delay):
    """Every site publishes one address of its own; baydental's answer cannot be read."""
    if "baydental" in url:
        raise ValueError("odd response")
    host = httpx.URL(url).host.removeprefix("www.")
    today = datetime.now(UTC).date().isoformat()
    return SiteResult(
        url=url, status="ok", fetched=today, text="We do implants.",
        emails=[Found(value=f"hello@{host}", page=url, method="mailto")],
    )  # fmt: skip


class Harness:
    """The three workers in one process: handlers run as tasks of their own, as separate workers would."""

    def __init__(self, sessions, crawl_sessions, places, runtime_sessions=None, **overrides):
        self.sessions = sessions
        self.keys = MemoryCoordination()
        self.progress = MemoryProgress()
        self.duplicate = False
        self.sent: list[TaskKey] = []
        self._running: set[asyncio.Task] = set()
        fields = dict(
            sessions=runtime_sessions or sessions,  # the handlers' pool; `self.sessions` is the tests' own
            crawl_sessions=crawl_sessions,
            keys=self.keys,
            progress=self.progress,
            scratch_store=MemoryKeyValue(),
            places=places,
            check_mx=mx_is_fine,
            make_fetcher=lambda gate: None,
            crawl_site=site_with_an_email,
            gate=DomainGate(self.keys, delay_ms=20),
            url_lock=UrlLock(self.keys),
            send=self.send,
            protocol=ProtocolSettings(crawl_org_window=CRAWL_WINDOW, crawl_org_window_max=CRAWL_WINDOW),
            retry_delay=timedelta(milliseconds=10),
            url_lock_wait_s=0.01,
            finalize_defer=timedelta(milliseconds=20),
        )
        self.runtime = Runtime(**fields | overrides)

    async def send(self, keys) -> None:
        keys = list(keys)
        self.sent += keys
        for _ in range(2 if self.duplicate else 1):
            sending = asyncio.create_task(dispatch.send_keys(keys))
            self._running.add(sending)
            sending.add_done_callback(self._running.discard)

    async def drain(self) -> None:
        """Wait until no handler runs and no delayed message is held."""
        while True:
            while self._running:
                await asyncio.wait(set(self._running))
            if not any(brokers.held_in_memory.values()):
                return
            await asyncio.sleep(0.03)
            for queue in list(brokers.held_in_memory):
                await tasks.promote_due(queue, now=time.time() + 3600)

    async def submit(self, org_id: str, asked: Search) -> str:
        async with self.sessions() as session:
            plan = await submit_search(session, org_id, asked)
            await session.commit()
        await self.send([plan])
        return plan.search_id

    async def run(self, org_id: str, asked: Search) -> str:
        search_id = await self.submit(org_id, asked)
        await self.drain()
        return search_id

    async def sql(self, statement: str, **params):
        async with self.sessions() as session, session.begin():
            result = await session.execute(text(statement), params)
            return list(result.all()) if result.returns_rows else []

    async def search_row(self, search_id: str):
        return (await self.sql("SELECT * FROM searches WHERE id = :s", s=search_id))[0]

    async def states(self, search_id: str) -> dict[tuple[str, str], str]:
        rows = await self.sql("SELECT lead_id, stage, state FROM search_tasks WHERE search_id = :s", s=search_id)
        return {(row.lead_id, row.stage): row.state for row in rows}

    async def stage_states(self, search_id: str, stage: str) -> list[str]:
        return sorted(state for (_, name), state in (await self.states(search_id)).items() if name == stage)

    async def leads(self, org_id: str, search_id: str):
        async with self.sessions() as session:
            return await PgLeads(session, org_id).list(search_id)

    async def credits(self, org_id: str) -> tuple[int, int]:
        """The org's balance and what its open searches hold, checked against the ledger first."""
        async with self.sessions() as session:
            assert await credits.verify_balances(session, org_id) == []
            held = await credits.balance(session, org_id)
        return held.balance, held.reserved

    async def ledger(self, search_id: str) -> list[tuple[str, str | None, int]]:
        rows = await self.sql("SELECT kind, metric, delta FROM credit_ledger WHERE search_id = :s ORDER BY id", s=search_id)
        return [(row.kind, row.metric, row.delta) for row in rows]


# Set to run the handlers as the restricted database roles instead of the superuser.
AS_ROLES = bool(os.environ.get("PROSPEKTOR_TEST_DB_ROLES"))
_worker_sessions = None


@pytest_asyncio.fixture
async def engines(pk_migrated_database_url):
    """Two pools: the second is the crawl role's, whose statements the tests read.

    With PROSPEKTOR_TEST_DB_ROLES set, the handlers connect as `prospektor_worker` and
    `prospektor_crawl`; the first pool stays the superuser's, for the tests' own reads and the sweeps.
    """
    global _worker_sessions
    url = pk_migrated_database_url
    main = create_engine(url, pool_size=10 if AS_ROLES else 20, max_overflow=10 if AS_ROLES else 40)
    crawl = create_engine(url, role=Role.CRAWL if AS_ROLES else None, pool_size=10, max_overflow=20)
    worker = create_engine(url, role=Role.WORKER, pool_size=20, max_overflow=20) if AS_ROLES else None
    _worker_sessions = create_session_factory(worker) if worker else None
    statements: list[str] = []
    event.listen(crawl.sync_engine, "before_cursor_execute", lambda c, cur, sql, *rest: statements.append(sql))
    yield create_session_factory(main), create_session_factory(crawl), statements
    _worker_sessions = None
    await asyncio.gather(*(engine.dispose() for engine in (main, crawl, worker) if engine))


@pytest.fixture(autouse=True)
def in_memory_queue():
    registry.clear()
    tasks.use_in_memory()
    for name, handler in HANDLERS.items():
        tasks.task(name)(handler)
    yield
    runtime.configure(None)
    registry.clear()
    tasks.use_redis()


@pytest_asyncio.fixture
async def org_id(engines) -> str:
    sessions, _, _ = engines
    new = ids.new_id("org")
    async with sessions() as session, session.begin():
        session.add(models.Org(id=new, name="Workers"))
        await session.flush()
        await credits.grant(session, new, GRANTED, reason="test")
    return new


def harness(engines, places, **overrides) -> Harness:
    sessions, crawl_sessions, _ = engines
    made = Harness(sessions, crawl_sessions, places, _worker_sessions, **overrides)
    runtime.configure(made.runtime)
    return made


def business(number: int, tag: str, **fields):
    """A dataset lead on a domain of its own, far enough from the others not to be a duplicate."""
    domain = f"biz{number}{tag}.com.au"
    defaults = dict(
        name=f"{secrets.token_hex(4)} Dental {number}", lat=-33.0 - number * 0.02, lng=151.0,
        website=f"http://{domain}/", domain=domain, phones=[],
        emails=[Contact(value=f"info@{domain}", kind="generic", fetched="2026-09-23")],
    )  # fmt: skip
    return dataset_lead(str(number), **defaults | fields)


def businesses(count: int) -> list:
    tag = secrets.token_hex(3)
    return [business(number, tag) for number in range(count)]


EVERYWHERE = dict(category="dentist", region="-33.8688,151.2093", radius_km=2000)


def contacts_of(leads) -> list:
    return [(lead.name, lead.crawl_status, [e.model_dump() for e in lead.emails], [p.model_dump() for p in lead.phones]) for lead in leads]


# The whole search


async def test_a_search_through_the_handlers_gives_what_the_local_runner_gives(engines, org_id, home):  # noqa: F811
    asked = Search(**SYDNEY)
    parts = Parts(crawl_site=site_with_an_email, check_mx=mx_is_fine, crawl_delay=0)
    expected = await asyncio.to_thread(run_local, asked, home, parts=parts)

    h = harness(engines, OvertureExtract(home))
    # The database is shared with other test files, which cache this site too.
    await h.sql("DELETE FROM site_cache WHERE domain = 'smile.com.au'")
    search_id = await h.run(org_id, asked)

    row = await h.search_row(search_id)
    assert (row.status, row.stage, row.lead_count, row.found_count) == ("done", "done", 3, expected.found)
    assert row.summary["crawl_statuses"] == expected.crawl_statuses == {"ok": 1, "error": 1}
    assert row.summary["leads"] == 3 and row.summary["with_email"] == 2
    stored = await h.leads(org_id, search_id)
    assert [lead.name for lead in stored] == [lead.name for lead in expected.leads]
    for mine, local in zip(stored, expected.leads):
        assert mine == local.model_copy(update={"id": mine.id, "confidence": mine.confidence})
    assert set((await h.states(search_id)).values()) == {"succeeded"}
    assert h.progress.counters[search_id]["crawl_done"] == 2
    types = [payload["type"] for target, payload in h.progress.published if target == search_id]
    assert types[0] == "search.started" and types[-1] == "search.finished" and "tick" in types
    # The whole balance was held until resolve knew there were three leads; they are what it cost.
    assert (row.credits_reserved, row.credits_claimed, row.credits_spent) == (3, 3, 3)
    assert await h.ledger(search_id) == [
        ("reserve", None, -GRANTED), ("adjust", None, GRANTED - 3), ("release", None, 3), ("settle", "lead", -3),
    ]  # fmt: skip
    assert await h.credits(org_id) == (GRANTED - 3, 0)


async def test_duplicate_messages_change_nothing(engines, org_id, home):  # noqa: F811
    h = harness(engines, OvertureExtract(home))
    plain = await h.run(org_id, Search(**SYDNEY))

    h.duplicate = True
    doubled = await h.run(org_id, Search(**SYDNEY))
    before = await h.sql("SELECT lead_id, stage, state, attempts FROM search_tasks WHERE search_id = :s ORDER BY 1, 2", s=doubled)
    assert all(row.attempts == 1 and row.state == "succeeded" for row in before)
    assert contacts_of(await h.leads(org_id, doubled)) == contacts_of(await h.leads(org_id, plain))

    # Every message once more, after the search ended: each claim finds nothing to do.
    events = await h.sql("SELECT count(*) FROM search_events WHERE search_id = :s", s=doubled)
    await h.send([key for key in h.sent if key.search_id == doubled])
    await h.drain()
    after = await h.sql("SELECT lead_id, stage, state, attempts FROM search_tasks WHERE search_id = :s ORDER BY 1, 2", s=doubled)
    assert after == before
    assert await h.sql("SELECT count(*) FROM search_events WHERE search_id = :s", s=doubled) == events
    assert contacts_of(await h.leads(org_id, doubled)) == contacts_of(await h.leads(org_id, plain))


async def test_an_unknown_category_fails_the_search_with_the_message_the_user_sees(engines, org_id, home):  # noqa: F811
    h = harness(engines, OvertureExtract(home))
    search_id = await h.run(org_id, Search(**SYDNEY | {"category": "zeppelin hangar"}))
    row = await h.search_row(search_id)
    assert (row.status, row.error_code) == ("failed", "unknown_category")
    assert "zeppelin" in row.error_message
    assert await h.states(search_id) == {("", "plan"): "failed", ("", "finalize"): "succeeded"}
    assert row.credits_spent == 0 and await h.credits(org_id) == (GRANTED, 0)
    assert await h.ledger(search_id) == [("reserve", None, -GRANTED), ("release", None, GRANTED)]


# Crashes and retries


async def test_a_crawl_killed_before_its_completion_is_run_again_without_duplicates(engines, org_id, home, monkeypatch):  # noqa: F811
    h = harness(engines, OvertureExtract(home))
    clean = await h.run(org_id, Search(**SYDNEY))
    await h.sql("DELETE FROM site_cache WHERE domain = 'smile.com.au'")

    complete, killed = task_store.complete, []

    async def die_once(session, held, **rest):
        if held.key.stage == "crawl" and "smile" in held.input["url"] and not killed:
            killed.append(held.key)
            # The site_cache row is written and unflushed work is on the session: none of it commits.
            raise Killed
        return await complete(session, held, **rest)

    monkeypatch.setattr(task_store, "complete", die_once)
    search_id = await h.submit(org_id, Search(**SYDNEY))
    await h.drain()
    [dead] = killed
    assert (await h.states(search_id))[dead.lead_id, "crawl"] == "running"
    assert await h.sql("SELECT 1 FROM site_cache WHERE domain = 'smile.com.au'") == []

    # The lease runs out and the reconciler sends the task again.
    await h.sql("UPDATE search_tasks SET lease_expires_at = now() - interval '1 second' WHERE search_id = :s AND state = 'running'", s=search_id)
    async with h.sessions() as session:
        expired = await sweeps.requeue_expired_leases(session, failure_successors=graph.failure_successors)
        await session.commit()
    assert dead in expired.requeued
    # The dead task's URL lock is still held; it is not this task's to release, so it waits it out.
    h.keys._values.clear()
    await h.send(expired.requeued)
    await h.drain()

    assert (await h.search_row(search_id)).status == "done"
    task = (await h.sql("SELECT attempts, state FROM search_tasks WHERE search_id = :s AND stage = 'crawl' AND lead_id = :l", s=search_id, l=dead.lead_id))[0]
    assert (task.attempts, task.state) == (2, "succeeded")
    assert contacts_of(await h.leads(org_id, search_id)) == contacts_of(await h.leads(org_id, clean))
    assert len(await h.sql("SELECT 1 FROM site_cache WHERE domain = 'smile.com.au'")) == 1


async def test_a_handler_cancelled_mid_work_releases_its_lease_and_the_reconciler_resends_it(engines, org_id, home):  # noqa: F811
    started, crawling = asyncio.Event(), []

    async def slow_site(url, fetcher, robots, delay):
        if "smile" in url and not crawling:
            crawling.append(asyncio.current_task())
            started.set()
            await asyncio.sleep(3600)
        return await site_with_an_email(url, fetcher, robots, delay)

    h = harness(engines, OvertureExtract(home), crawl_site=slow_site)
    await h.sql("DELETE FROM site_cache WHERE domain = 'smile.com.au'")
    search_id = await h.submit(org_id, Search(**SYDNEY))
    await asyncio.wait_for(started.wait(), 20)
    # What the worker does to a handler still running when the stop grace period ends.
    crawling[0].cancel()
    await h.drain()

    held = await h.sql("SELECT state, attempts, lease_expires_at <= now() AS expired FROM search_tasks WHERE search_id = :s AND state = 'running'", s=search_id)
    assert [(row.state, row.attempts, row.expired) for row in held] == [("running", 1, True)]
    assert (await h.search_row(search_id)).status == "running"

    async with h.sessions() as session:
        expired = await sweeps.requeue_expired_leases(session, failure_successors=graph.failure_successors)
        await session.commit()
    await h.send(expired.requeued)
    await h.drain()
    assert (await h.search_row(search_id)).status == "done"
    assert await h.stage_states(search_id, "crawl") == ["succeeded", "succeeded"]


async def test_a_crawl_that_fails_three_times_still_merges_as_an_error_and_the_search_finishes(engines, org_id, home, monkeypatch):  # noqa: F811
    h = harness(engines, OvertureExtract(home))
    await h.sql("DELETE FROM site_cache WHERE domain = 'smile.com.au'")
    put = crawl_worker._ShortReads.put

    async def broken_put(self, result, *, browser=False):
        if "smile" in result.url:
            raise RuntimeError("the cache cannot be written")
        await put(self, result, browser=browser)

    monkeypatch.setattr(crawl_worker._ShortReads, "put", broken_put)
    search_id = await h.run(org_id, Search(**SYDNEY))

    failed = await h.sql("SELECT lead_id, attempts, error_code FROM search_tasks WHERE search_id = :s AND state = 'failed'", s=search_id)
    assert [(row.attempts, row.error_code) for row in failed] == [(3, "error")]
    row = await h.search_row(search_id)
    assert (row.status, row.summary["crawl_statuses"]) == ("done", {"error": 2})
    smile = next(lead for lead in await h.leads(org_id, search_id) if lead.name == "Smile Dental")
    assert smile.crawl_status == "error" and [email.value for email in smile.emails] == ["info@smile.com.au"]
    merge = await h.sql("SELECT input, state FROM search_tasks WHERE search_id = :s AND lead_id = :l AND stage = 'merge'", s=search_id, l=failed[0].lead_id)
    assert (merge[0].input, merge[0].state) == ({"crawl_failed": True}, "succeeded")
    # baydental's unreadable site and the task that ran out of attempts.
    assert h.progress.counters[search_id]["crawl_failed"] == 2


async def test_the_reconciler_gives_a_crawl_that_ran_out_of_leases_its_merge(engines, org_id, home):  # noqa: F811
    h = harness(engines, OvertureExtract(home))
    async with h.sessions() as session:
        plan = await submit_search(session, org_id, Search(**SYDNEY))
        crawl = task_store.NewTask(search_id=plan.search_id, stage="crawl", lead_id="lead_gone", input={"url": "http://gone.example/"})
        await task_store.insert_tasks(session, [crawl])
        await session.commit()
    await h.sql(
        "UPDATE search_tasks SET state = 'running', attempts = 3, lease_owner = 'dead', lease_expires_at = now() - interval '1 second' "
        "WHERE search_id = :s AND stage = 'crawl'", s=plan.search_id,
    )  # fmt: skip

    counts = await scheduler_jobs.reconcile(scheduler_jobs.JobContext(sessions=h.sessions, store=h.keys))
    await h.drain()

    assert counts["expired_failed"] >= 1
    states = await h.states(plan.search_id)
    assert states["lead_gone", "crawl"] == "failed" and ("lead_gone", "merge") in states
    merge = await h.sql("SELECT input FROM search_tasks WHERE search_id = :s AND stage = 'merge'", s=plan.search_id)
    assert merge[0].input == {"crawl_failed": True}


# Cancellation


async def cancel_while_crawling(h: Harness, org_id: str, keep_results: bool) -> str:
    gate, waiting = asyncio.Event(), asyncio.Event()

    async def held_site(url, fetcher, robots, delay):
        waiting.set()
        await gate.wait()
        return await site_with_an_email(url, fetcher, robots, delay)

    h.runtime.crawl_site = held_site
    search_id = await h.submit(org_id, Search(**EVERYWHERE))
    await asyncio.wait_for(waiting.wait(), 20)
    async with h.sessions() as session:
        request = await request_cancel(session, org_id, search_id, keep_results=keep_results)
        await session.commit()
    assert request.was == "running"
    await announce_cancel(h.keys, org_id, search_id, request)
    # finalize is waiting on the crawls that were already running.
    await asyncio.sleep(0.1)
    assert (await h.search_row(search_id)).status == "cancelling"
    gate.set()
    await h.drain()
    return search_id


async def test_cancel_during_processing_keeps_the_leads_and_ends_partial(engines, org_id):
    h = harness(engines, FakePlaces(businesses(60)))
    search_id = await cancel_while_crawling(h, org_id, keep_results=True)

    row = await h.search_row(search_id)
    assert (row.status, row.error_code, row.lead_count) == ("partial", "cancelled", 60)
    assert await h.keys.get(cancel_key(search_id)) == "keep"
    states = await h.states(search_id)
    assert not {"pending", "queued", "running"} & set(states.values())
    crawls = await h.stage_states(search_id, "crawl")
    # The window's crawls were running and finished; the rest never started, and nothing followed.
    assert crawls.count("succeeded") == CRAWL_WINDOW and crawls.count("cancelled") == 60 - CRAWL_WINDOW
    assert set(await h.stage_states(search_id, "merge")) == {"cancelled"}
    assert len(await h.leads(org_id, search_id)) == 60
    types = [row.type for row in await h.sql("SELECT type FROM search_events WHERE search_id = :s ORDER BY seq", s=search_id)]
    assert "search.cancelling" in types and types[-1] == "search.finished"
    # Every kept lead is paid for; the rest of the reservation went back.
    assert (row.credits_reserved, row.credits_spent) == (60, 60)
    assert await h.credits(org_id) == (GRANTED - 60, 0)


async def test_cancel_that_discards_deletes_the_leads(engines, org_id):
    h = harness(engines, FakePlaces(businesses(30)))
    search_id = await cancel_while_crawling(h, org_id, keep_results=False)
    row = await h.search_row(search_id)
    assert (row.status, row.lead_count) == ("cancelled", 0)
    assert await h.leads(org_id, search_id) == []
    # Nothing was verified or scored before the cancel, and discarded leads are not charged.
    assert row.credits_spent == 0 and await h.credits(org_id) == (GRANTED, 0)
    assert await h.ledger(search_id) == [("reserve", None, -GRANTED), ("adjust", None, GRANTED - 30), ("release", None, 30)]


class HeldVerifier:
    """Accepts every address, once the test lets it answer."""

    name = "millionverifier"

    def __init__(self, gate: asyncio.Event | None = None):
        self.asked: list[str] = []
        self.waiting, self.gate = asyncio.Event(), gate

    async def verify(self, email: str) -> str:
        self.asked.append(email)
        self.waiting.set()
        if self.gate:
            await self.gate.wait()
        return "ok"

    async def aclose(self) -> None:
        pass


async def cancel_while_verifying(h: Harness, org_id: str, verifier: HeldVerifier, keep_results: bool) -> str:
    """60 leads with one address each and no crawl: the cancel arrives while the first enrich tasks hold the verifier."""
    search_id = await h.submit(org_id, Search(**EVERYWHERE, crawl=False, verify=True))
    await asyncio.wait_for(verifier.waiting.wait(), 20)
    row = await h.search_row(search_id)
    # Halfway: resolve trimmed the reservation to 60 leads at 2 credits, and the org has the rest back.
    assert (row.status, row.stage, row.credits_reserved) == ("running", "processing", 120)
    assert await h.credits(org_id) == (GRANTED - 120, 120)
    async with h.sessions() as session:
        request = await request_cancel(session, org_id, search_id, keep_results=keep_results)
        await session.commit()
    await announce_cancel(h.keys, org_id, search_id, request)
    await asyncio.sleep(0.1)
    assert (await h.search_row(search_id)).credits_spent is None
    verifier.gate.set()
    await h.drain()
    return search_id


@pytest.mark.parametrize("keep_results", [True, False])
async def test_a_search_cancelled_halfway_is_charged_for_what_it_delivered_and_the_rest_is_released(engines, org_id, keep_results):
    verifier = HeldVerifier(asyncio.Event())
    h = harness(engines, FakePlaces(businesses(60)), verifier=lambda: verifier)
    search_id = await cancel_while_verifying(h, org_id, verifier, keep_results)

    row = await h.search_row(search_id)
    enriched = (await h.stage_states(search_id, "enrich")).count("succeeded")
    verified = len(set(verifier.asked))
    # Some leads were verified before the cancel took hold, the others never started.
    assert 0 < verified == enriched < 60
    assert row.credits_claimed == 60 + verified
    if keep_results:
        assert (row.status, row.lead_count) == ("partial", 60)
        spent = 60 + verified
        lines = [("settle", "lead", -60), ("settle", "verified_email", -verified)]
    else:
        assert (row.status, row.lead_count) == ("cancelled", 0)
        spent = verified
        lines = [("settle", "verified_email", -verified)]
    assert row.credits_spent == spent
    assert await h.ledger(search_id) == [
        ("reserve", None, -GRANTED), ("adjust", None, GRANTED - 120), ("release", None, 120), *lines,
    ]  # fmt: skip
    # Nothing is held any more, and the org paid exactly for what was delivered.
    assert await h.credits(org_id) == (GRANTED - spent, 0)

    # Every message again, and the reaper: the settlement stands as it is.
    await h.send([key for key in h.sent if key.search_id == search_id])
    await h.drain()
    await scheduler_jobs.settle_unsettled(scheduler_jobs.JobContext(sessions=h.sessions, store=h.keys))
    assert await h.credits(org_id) == (GRANTED - spent, 0)
    assert len(await h.ledger(search_id)) == 3 + len(lines)


async def test_addresses_beyond_the_credit_pool_are_left_unverified_and_not_charged(engines, org_id):
    verifier = HeldVerifier()
    h = harness(engines, FakePlaces(businesses(10)), verifier=lambda: verifier)
    # Each lead ends with two addresses, its own and the one its site publishes; the pool pays for one per lead.
    search_id = await h.run(org_id, Search(**EVERYWHERE, verify=True))

    row = await h.search_row(search_id)
    assert (row.status, row.credits_reserved, row.credits_claimed, row.credits_spent) == ("done", 20, 20, 20)
    assert row.summary["verify_skipped_budget"] == 10 and len(verifier.asked) == 10
    leads = await h.leads(org_id, search_id)
    answered = [[email.verification for email in lead.emails] for lead in leads]
    assert answered.count(["ok", "ok"]) == 5 and answered.count([None, None]) == 5
    assert await h.ledger(search_id) == [
        ("reserve", None, -GRANTED), ("adjust", None, GRANTED - 20), ("release", None, 20),
        ("settle", "lead", -10), ("settle", "verified_email", -10),
    ]  # fmt: skip
    assert await h.credits(org_id) == (GRANTED - 20, 0)


async def test_cancel_before_the_search_starts_cancels_it_at_once(engines, org_id):
    h = harness(engines, FakePlaces(businesses(3)))
    async with h.sessions() as session:
        plan = await submit_search(session, org_id, Search(**EVERYWHERE))
        request = await request_cancel(session, org_id, plan.search_id)
        await session.commit()
    assert (request.was, request.notify) == ("queued", False)
    await h.send([plan])
    await h.drain()
    assert (await h.search_row(plan.search_id)).status == "cancelled"
    assert await h.states(plan.search_id) == {("", "plan"): "cancelled"}
    assert await h.ledger(plan.search_id) == [("reserve", None, -GRANTED), ("release", None, GRANTED)]
    assert await h.credits(org_id) == (GRANTED, 0)


# Fan-out, politeness, the crawl role


async def test_500_leads_complete_inside_the_crawl_window_and_the_crawl_role_writes_no_tenant_table(engines, org_id):
    sessions, _, crawl_statements = engines
    in_flight = peak = 0
    sampled: list[int] = []

    async def counted_site(url, fetcher, robots, delay):
        nonlocal in_flight, peak
        in_flight += 1
        peak = max(peak, in_flight)
        try:
            await asyncio.sleep(0.005)
            return await site_with_an_email(url, fetcher, robots, delay)
        finally:
            in_flight -= 1

    h = harness(engines, FakePlaces(businesses(500)), crawl_site=counted_site)

    async def sample_window() -> None:
        while True:
            rows = await h.sql("SELECT count(*) AS n FROM search_tasks WHERE org_id = :o AND queue = 'crawl' AND state IN ('queued','running')", o=org_id)
            sampled.append(rows[0].n)
            await asyncio.sleep(0.02)

    sampler = asyncio.create_task(sample_window())
    crawl_statements.clear()
    try:
        search_id = await h.run(org_id, Search(**EVERYWHERE))
    finally:
        sampler.cancel()

    row = await h.search_row(search_id)
    assert (row.status, row.lead_count) == ("done", 500)
    for stage in ("crawl", "merge", "enrich"):
        assert await h.stage_states(search_id, stage) == ["succeeded"] * 500
    leads = await h.leads(org_id, search_id)
    assert len(leads) == 500 and all(lead.crawl_status == "ok" and len(lead.emails) == 2 for lead in leads)
    assert all(email.mx for lead in leads for email in lead.emails)
    assert 0 < peak <= CRAWL_WINDOW and max(sampled) <= CRAWL_WINDOW
    assert row.summary["crawl_statuses"] == {"ok": 500}

    # Ruling 8: the crawl role's pool touched its task rows and site_cache, and no tenant table.
    assert crawl_statements and not [sql for sql in crawl_statements if TENANT_WRITE.search(sql)]
    assert any("site_cache" in sql for sql in crawl_statements)


async def test_two_crawls_of_one_domain_never_send_requests_inside_the_delay(engines, org_id):
    delay_ms, tag, sent = 60, secrets.token_hex(3), []
    domain = f"chain{tag}.com.au"

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append((time.monotonic(), request.url.path))
        return httpx.Response(200, text="<p>Call us</p>", headers={"content-type": "text/html"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(answer))

    def make_fetcher(gate):
        return Fetcher(client=client, impersonate=False, retry_delay=0, before_request=gate.wait)

    branches = [business(n, tag, website=f"http://{domain}/store-{n}", domain=domain) for n in range(3)]
    h = harness(engines, FakePlaces(branches), make_fetcher=make_fetcher)
    h.runtime.gate = DomainGate(h.keys, delay_ms=delay_ms)
    h.runtime.crawl_site = runtime.crawl_site
    search_id = await h.run(org_id, Search(**EVERYWHERE))
    await client.aclose()

    assert (await h.search_row(search_id)).status == "done"
    # Three tasks ran at once, each asking for robots.txt and its page: six requests, one at a time.
    assert sorted(path for _, path in sent) == ["/robots.txt"] * 3 + [f"/store-{n}" for n in range(3)]
    times = sorted(at for at, _ in sent)
    gaps = [later - earlier for earlier, later in zip(times, times[1:])]
    assert min(gaps) >= delay_ms / 1000 * 0.9


async def test_a_site_shared_by_leads_and_by_searches_is_fetched_once(engines, org_id):
    tag, crawled = secrets.token_hex(3), []
    domain = f"shared{tag}.com.au"

    async def counted_site(url, fetcher, robots, delay):
        crawled.append(url)
        await asyncio.sleep(0.05)
        return await site_with_an_email(url, fetcher, robots, delay)

    twins = [business(n, tag, website=f"http://{domain}/", domain=domain) for n in range(2)]
    h = harness(engines, FakePlaces(twins), crawl_site=counted_site)
    # Two searches at the same moment, each with two leads on the one URL.
    # A limit each: a search with none holds the whole balance until its resolve, and would refuse the other.
    asked = Search(**EVERYWHERE, limit=2)
    first, second = await asyncio.gather(h.submit(org_id, asked), h.submit(org_id, asked))
    await h.drain()

    assert crawled == [f"http://{domain}/"]
    for search_id in (first, second):
        assert (await h.search_row(search_id)).status == "done"
        assert await h.stage_states(search_id, "crawl") == ["succeeded"]
        assert await h.stage_states(search_id, "merge") == ["succeeded", "succeeded"]
        leads = await h.leads(org_id, search_id)
        assert [lead.crawl_status for lead in leads] == ["ok", "ok"]
        assert all(f"hello@{domain}" in [email.value for email in lead.emails] for lead in leads)
