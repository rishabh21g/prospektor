"""A push through `sync.plan` and `sync.run_batch` on a real Postgres, as the worker's database role,
against a fake target.

Needs PROSPEKTOR_TEST_DATABASE_URL; skipped without it. Nothing here touches the network.
"""

from datetime import UTC, datetime, timedelta

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select
from test_storage_ports import new_org, new_search, site_lead, token

from prospektor.core.crypto import KeyRing, generate_key
from prospektor.core.models import Contact
from prospektor.db import Role, create_engine, create_session_factory
from prospektor.db.engine import org_sessions
from prospektor.integrations import connections, push
from prospektor.integrations.provider import (
    AccountInfo,
    AuthSpec,
    Capability,
    Credentials,
    ItemResult,
    MappingRule,
    ObjectSpec,
    ProviderError,
)
from prospektor.storage import integrations as store
from prospektor.storage.leads import PgLeads
from prospektor.storage.suppression_store import NewEntry, add_entries, parse

pytestmark = pytest.mark.asyncio
NOW = datetime(2026, 10, 8, 9, 0, tzinfo=UTC)


class FakeCrm:
    """A target with an upsert key: it remembers records by key, as HubSpot does."""

    name = "fakecrm"
    auth = AuthSpec(kind="oauth2")
    capabilities = frozenset({Capability.PUSH})
    limits = ()

    def __init__(self, batch_size: int = 2, upsert: bool = True):
        self.objects = (
            ObjectSpec(kind="company", batch_size=batch_size, supports_upsert=upsert),
            ObjectSpec(kind="contact", batch_size=batch_size, supports_upsert=upsert),
        )
        self.records: dict[tuple[str, str], dict] = {}
        self.calls: list[tuple[str, list[str]]] = []
        self.linked: list[tuple[str, str]] = []
        self.prepared = 0
        self.refreshed = 0
        self.fail: list[Exception] = []  # raised by the next pushes, in order
        self.reject: set[str] = set()  # company names the target refuses

    def client(self, creds: Credentials) -> httpx.AsyncClient:
        return httpx.AsyncClient()

    def authorize_url(self, state: str, redirect_uri: str) -> str:
        return f"https://crm.example/authorize?state={state}&redirect_uri={redirect_uri}"

    async def exchange_code(self, code: str, redirect_uri: str) -> Credentials:
        if code == "bad":
            raise ProviderError("auth_expired", "invalid_grant")
        return Credentials(access_token="at", refresh_token="rt", expires_at=NOW + timedelta(days=3650))

    async def revoke(self, creds: Credentials) -> None:
        self.revoked = True

    fail_validate: Exception | None = None
    revoked = False

    async def validate(self, creds: Credentials) -> AccountInfo:
        if self.fail_validate is not None:
            raise self.fail_validate
        return AccountInfo(id="hub-1", name="acme.example", scopes=("crm",))

    async def refresh(self, creds: Credentials) -> Credentials:
        self.refreshed += 1
        if creds.refresh_token == "revoked":
            raise ProviderError("auth_expired", "invalid_grant")
        return Credentials(access_token=f"at{self.refreshed}", refresh_token=creds.refresh_token, expires_at=NOW + timedelta(minutes=30))

    def default_mapping(self) -> list[MappingRule]:
        own = dict(create_in_target=True)
        return [
            MappingRule(object_kind="company", target_field="prospektor_id", source_field="prospektor_id", **own),
            MappingRule(object_kind="company", target_field="name", source_field="name", write_policy="first_push_only"),
            MappingRule(object_kind="company", target_field="score", source_field="icp_score", **own),
            MappingRule(object_kind="contact", target_field="email", source_field="email"),
            MappingRule(object_kind="contact", target_field="company", source_field="name", write_policy="first_push_only"),
        ]

    async def prepare(self, ctx, mapping) -> None:
        self.prepared += 1

    async def push(self, ctx, kind, records) -> list[ItemResult]:
        self.calls.append((kind, [record.record_key if kind == "company" else record.object_key for record in records]))
        if self.fail:
            raise self.fail.pop(0)
        if len(records) > 1 and any(record.payload.get("name") in self.reject for record in records):
            raise ProviderError("invalid_value", "one of these is bad", bisectable=True)
        results = []
        for record in records:
            if record.payload.get("name") in self.reject:
                raise ProviderError("invalid_value", "bad name")
            key = (kind, record.record_key if kind == "company" else record.object_key)
            status = "updated" if key in self.records else "created"
            self.records[key] = self.records.get(key, {}) | record.payload
            results.append(ItemResult(status=status, external_id=f"{kind}-{key[1]}"))
        return results

    async def link(self, ctx, pairs) -> list[ItemResult]:
        self.linked += [(pair.contact_id, pair.company_id) for pair in pairs]
        return [ItemResult(status="created") for _ in pairs]


class Bench:
    """One org with a connection to the fake target, and the queue as a list the test drains."""

    def __init__(self, sessions, org_id, crm: FakeCrm, sent: list):
        self.org_id, self.crm, self.sent = org_id, crm, sent
        self.scoped = org_sessions(sessions, org_id)
        self.runtime = push.PushRuntime(
            sessions=sessions, ring=KeyRing.parse(f"k1:{generate_key()}"), providers={crm.name: crm},
            public_origin="https://app.example", now=lambda: NOW,
        )  # fmt: skip
        self.connection_id = ""

    async def connect(self, **creds) -> None:
        tokens = Credentials(access_token="at", refresh_token="rt", expires_at=NOW + timedelta(minutes=30), **creds)
        row, _ = await connections.connect(self.scoped, self.runtime.ring, self.crm, tokens, user_id=None)
        self.connection_id = row.id

    async def start(self, selection: dict, key: str | None = None) -> str:
        async with self.scoped() as session, session.begin():
            rules = await store.mappings(session, self.org_id, self.connection_id)
            run, _ = await store.create_run(
                session, self.org_id, self.connection_id, trigger="manual", selection=selection, options={},
                mapping=rules, idempotency_key=key, created_by=None,
            )  # fmt: skip
        return run.id

    async def drain(self, limit: int = 50) -> None:
        """Deliver queued batches until none is left. Delayed ones are delivered at once."""
        while self.sent and limit:
            limit -= 1
            _, message, _ = self.sent.pop(0)
            await push.run_batch(message.org_id, message.run_id, message.batch_no, self.runtime)

    async def push(self, selection: dict) -> str:
        run_id = await self.start(selection)
        await push.plan(self.org_id, run_id, self.runtime)
        await self.drain()
        return run_id

    async def run(self, run_id: str):
        async with self.scoped() as session:
            return await store.get_run(session, self.org_id, run_id)

    async def items(self, run_id: str) -> list:
        async with self.scoped() as session:
            return await store.list_items(session, self.org_id, run_id, statuses=None, after_id=None, limit=500)


@pytest_asyncio.fixture
async def as_worker(pk_migrated_database_url):
    """Sessions under `prospektor_worker`: row-level security and the grants of 0003 apply."""
    engine = create_engine(pk_migrated_database_url, role=Role.WORKER)
    yield create_session_factory(engine)
    await engine.dispose()


@pytest_asyncio.fixture
async def as_owner(pk_migrated_database_url):
    engine = create_engine(pk_migrated_database_url)
    yield create_session_factory(engine)
    await engine.dispose()


@pytest_asyncio.fixture
async def bench(as_worker, as_owner, monkeypatch):
    sent: list = []

    async def enqueue(queue, name, message, delay=None):
        sent.append((name, message, delay))

    monkeypatch.setattr(push.tasks, "enqueue", enqueue)
    made = Bench(as_worker, await new_org(as_owner), FakeCrm(), sent)
    await made.connect()
    return made


async def leads_of(as_owner, org_id: str, count: int, **fields) -> tuple[str, list[str]]:
    """A search with `count` leads, each on its own site with an `info@` address."""
    search = await new_search(as_owner, org_id)
    made = []
    for index in range(count):
        domain = f"{token()}.com.au"
        email = Contact(value=f"info@{domain}", kind="generic", fetched="2026-09-23")
        made.append(site_lead(f"ov-{token()}", name=f"Biz {index}", website=f"http://{domain}/", domain=domain, emails=[email], **fields))
    async with as_owner() as session, session.begin():
        issued = await PgLeads(session, org_id).add(search.id, made)
    return search.id, issued


async def test_a_push_writes_a_company_and_a_role_contact_per_lead_and_links_them(bench, as_owner):
    search_id, _ = await leads_of(as_owner, bench.org_id, 3)

    run_id = await bench.push({"search_id": search_id})

    run, items = await bench.run(run_id), await bench.items(run_id)
    assert (run.status, run.total_items, run.created_count, run.failed_count) == ("succeeded", 6, 6, 0)
    assert (run.batches_total, run.batches_done, bench.crm.prepared) == (2, 2, 1)
    assert sorted(item.object_kind for item in items) == ["company"] * 3 + ["contact"] * 3
    assert all(item.external_id and item.status == "created" for item in items)
    assert len(bench.crm.linked) == 3 and all(company.startswith("company-") for _, company in bench.crm.linked)
    # Companies go before contacts inside a batch, and a role contact carries no invented name.
    assert [kind for kind, _ in bench.crm.calls] == ["company", "contact", "company", "contact"]
    contact = next(value for (kind, _), value in bench.crm.records.items() if kind == "contact")
    assert set(contact) == {"email", "company"}


async def test_pushing_the_same_leads_again_sends_nothing(bench, as_owner):
    search_id, _ = await leads_of(as_owner, bench.org_id, 2)
    await bench.push({"search_id": search_id})
    calls = len(bench.crm.calls)

    again = await bench.push({"search_id": search_id})

    run, items = await bench.run(again), await bench.items(again)
    assert (run.status, run.skipped_count, len(bench.crm.calls)) == ("succeeded", 4, calls)
    assert {item.error_code for item in items} == {"unchanged"}


async def test_a_changed_score_is_sent_and_a_name_corrected_in_the_target_is_left_alone(bench, as_owner):
    search_id, lead_ids = await leads_of(as_owner, bench.org_id, 1)
    await bench.push({"search_id": search_id})
    key = next(key for key in bench.crm.records if key[0] == "company")
    bench.crm.records[key]["name"] = "Corrected by a rep"
    async with as_owner() as session, session.begin():
        await PgLeads(session, bench.org_id).set_score(search_id, lead_ids[0], score=77, reasons=["fits"], signals=None)

    again = await bench.push({"search_id": search_id})

    assert (await bench.run(again)).updated_count == 1
    assert bench.crm.records[key] | {"prospektor_id": None} == {"name": "Corrected by a rep", "score": 77, "prospektor_id": None}


async def test_a_worker_killed_after_marking_items_sending_resumes_without_duplicates(bench, as_owner):
    search_id, _ = await leads_of(as_owner, bench.org_id, 2)
    run_id = await bench.start({"search_id": search_id})
    await push.plan(bench.org_id, run_id, bench.runtime)
    bench.crm.fail = [RuntimeError("worker killed")]
    with pytest.raises(RuntimeError):
        await bench.drain()
    assert {item.status for item in await bench.items(run_id) if item.object_kind == "company"} == {"sending"}

    # The queue redelivers the batch.
    await push.run_batch(bench.org_id, run_id, 0, bench.runtime)
    await bench.drain()

    run = await bench.run(run_id)
    assert (run.status, run.created_count, run.failed_count) == ("succeeded", 4, 0)
    assert len(bench.crm.records) == 4


async def test_without_an_upsert_key_a_half_sent_item_is_unknown_and_never_sent_twice(as_worker, as_owner, monkeypatch):
    sent: list = []

    async def enqueue(queue, name, message, delay=None):
        sent.append((name, message, delay))

    monkeypatch.setattr(push.tasks, "enqueue", enqueue)
    bench = Bench(as_worker, await new_org(as_owner), FakeCrm(upsert=False), sent)
    await bench.connect()
    search_id, _ = await leads_of(as_owner, bench.org_id, 1)
    run_id = await bench.start({"search_id": search_id})
    await push.plan(bench.org_id, run_id, bench.runtime)
    bench.crm.fail = [RuntimeError("worker killed")]
    with pytest.raises(RuntimeError):
        await bench.drain()

    await push.run_batch(bench.org_id, run_id, 0, bench.runtime)

    by_kind = {item.object_kind: item.status for item in await bench.items(run_id)}
    assert by_kind == {"company": "unknown", "contact": "created"}
    assert [kind for kind, _ in bench.crm.calls] == ["company", "contact"]
    assert (await bench.run(run_id)).status == "partial"


async def test_one_record_the_target_refuses_fails_alone(bench, as_owner):
    search_id, _ = await leads_of(as_owner, bench.org_id, 2)
    bench.crm.reject = {"Biz 1"}

    run_id = await bench.push({"search_id": search_id})

    run = await bench.run(run_id)
    failed = [item for item in await bench.items(run_id) if item.status == "failed"]
    assert (run.status, run.failed_count, run.created_count) == ("partial", 1, 3)
    assert (failed[0].object_kind, failed[0].error_code, failed[0].retryable) == ("company", "invalid_value", False)


async def test_a_rate_limit_waits_and_then_the_batch_completes(bench, as_owner):
    search_id, _ = await leads_of(as_owner, bench.org_id, 1)
    run_id = await bench.start({"search_id": search_id})
    await push.plan(bench.org_id, run_id, bench.runtime)
    bench.crm.fail = [ProviderError("rate_limited", "slow down", retry_after=7)]

    await push.run_batch(bench.org_id, run_id, 0, bench.runtime)

    assert [(name, delay) for name, _, delay in bench.sent[1:]] == [(push.RUN_BATCH, 7)]
    bench.sent.pop(0)
    await bench.drain()
    assert (await bench.run(run_id)).status == "succeeded"


async def test_an_outage_is_retried_with_backoff_and_then_the_items_fail_as_retryable(bench, as_owner):
    search_id, _ = await leads_of(as_owner, bench.org_id, 1)
    run_id = await bench.start({"search_id": search_id})
    await push.plan(bench.org_id, run_id, bench.runtime)
    bench.crm.fail = [ProviderError("target_error", "503")] * push.MAX_ATTEMPTS
    delays = []

    while bench.sent:
        _, message, delay = bench.sent.pop(0)
        delays.append(delay)
        await push.run_batch(message.org_id, message.run_id, message.batch_no, bench.runtime)

    run = await bench.run(run_id)
    assert delays == [None, 5, 20, 60, 180]
    assert (run.status, run.failed_count) == ("failed", 2)
    assert all(item.retryable and item.error_code == "target_error" for item in await bench.items(run_id))


async def test_a_revoked_connection_pauses_the_run_and_asks_for_a_reconnect(bench, as_owner):
    search_id, _ = await leads_of(as_owner, bench.org_id, 1)
    run_id = await bench.start({"search_id": search_id})
    await push.plan(bench.org_id, run_id, bench.runtime)
    bench.crm.fail = [ProviderError("auth_expired", "401")]

    await bench.drain()

    run = await bench.run(run_id)
    async with bench.scoped() as session:
        connection = await store.get_connection(session, bench.org_id, bench.connection_id)
    assert (run.status, run.error_code, connection.status) == ("paused", "auth_expired", "needs_reauth")


async def test_a_token_about_to_expire_is_refreshed_and_stored_before_it_is_used(bench, as_owner):
    async with as_owner() as session, session.begin():
        await session.execute(
            store.CONNECTIONS.update().where(store.CONNECTIONS.c.id == bench.connection_id).values(access_expires_at=NOW + timedelta(minutes=2))
        )
    search_id, _ = await leads_of(as_owner, bench.org_id, 1)

    await bench.push({"search_id": search_id})

    async with bench.scoped() as session:
        connection = await store.get_connection(session, bench.org_id, bench.connection_id)
    # Once for `prepare`, and the token it stored served the batch.
    assert (bench.crm.refreshed, connection.credentials_version) == (1, 2)
    assert connections.open_credentials(bench.runtime.ring, connection).access_token == "at1"


async def test_a_suppressed_address_is_not_sent_and_a_suppressed_site_is_skipped(bench, as_owner):
    search_id, lead_ids = await leads_of(as_owner, bench.org_id, 2)
    async with as_owner() as session:
        leads = await PgLeads(session, bench.org_id).list(search_id)
    async with bench.scoped() as session, session.begin():
        entries = [NewEntry(*parse(value)) for value in (leads[0].emails[0].value, leads[1].domain)]
        await add_entries(session, bench.org_id, entries, source="manual", user_id=None)

    run_id = await bench.push({"search_id": search_id})

    items = await bench.items(run_id)
    assert sorted((item.object_kind, item.status, item.error_code) for item in items) == [
        ("company", "created", None),
        ("company", "skipped", "suppressed"),
    ]
    assert not any(kind == "contact" for kind, _ in bench.crm.records)


async def test_a_repeated_idempotency_key_returns_the_first_run(bench, as_owner):
    search_id, _ = await leads_of(as_owner, bench.org_id, 1)

    first = await bench.start({"search_id": search_id}, key="abc")
    second = await bench.start({"search_id": search_id}, key="abc")

    assert first == second


async def test_disconnecting_deletes_the_credentials_and_every_vendor_id_and_keeps_the_history(bench, as_owner):
    search_id, _ = await leads_of(as_owner, bench.org_id, 1)
    run_id = await bench.push({"search_id": search_id})

    async with bench.scoped() as session, session.begin():
        assert await store.disconnect(session, bench.org_id, bench.connection_id)

    async with bench.scoped() as session:
        connection = await store.get_connection(session, bench.org_id, bench.connection_id)
        linked = (await session.execute(select(store.LINKS).where(store.LINKS.c.org_id == bench.org_id))).all()
        rules = await store.mappings(session, bench.org_id, bench.connection_id)
    items = await bench.items(run_id)
    assert (connection.status, connection.credentials_enc, linked, rules) == ("disconnected", None, [], [])
    assert len(items) == 2 and all(item.external_id is None and item.status == "created" for item in items)


async def test_another_org_sees_none_of_it(bench, as_worker, as_owner):
    search_id, _ = await leads_of(as_owner, bench.org_id, 1)
    run_id = await bench.push({"search_id": search_id})
    other = await new_org(as_owner)

    async with org_sessions(as_worker, other)() as session:
        assert await store.get_run(session, bench.org_id, run_id) is None
        assert await store.get_connection(session, bench.org_id, bench.connection_id) is None
        assert await store.list_items(session, bench.org_id, run_id, statuses=None, after_id=None, limit=10) == []
        assert (await session.execute(select(store.LINKS))).all() == []
