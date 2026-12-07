"""The inbound direction: the daily poll, webhooks, and what each changes.

The poll and the webhook task run on a real Postgres as the worker's database role, against a fake
target: those tests need PROSPEKTOR_TEST_DATABASE_URL and skip without it. The webhook endpoint and
the pure parts run anywhere. Nothing here touches the network.
"""

import base64
import hashlib
import hmac
import json
import time
from datetime import timedelta

import pytest
import pytest_asyncio
from api_v2_fixtures import ORIGIN, error_code, wired
from sqlalchemy import text
from test_integration_push import NOW, Bench, FakeCrm, as_owner, as_worker, leads_of  # noqa: F401  (fixtures)
from test_storage_ports import new_org, token

from prospektor.integrations import inbound, pull, push
from prospektor.integrations.provider import AccountInfo, AuthSpec, Capability, InboundEvent, ProviderError, RateLimit
from prospektor.integrations.providers.hubspot import HubSpot
from prospektor.integrations.webhook_events import MemoryEventStore
from prospektor.storage import integrations as store
from prospektor.storage.suppression_store import parse

pytestmark = pytest.mark.asyncio
V2 = "/api/v2"
SECRET = "shh"
OPT_OUT = "optout.read"
POLLED = {"fakecrm": (OPT_OUT,)}


class PolledCrm(FakeCrm):
    """A target that can be asked who has unsubscribed, four contacts at a time."""

    auth = AuthSpec(kind="oauth2", pull_scopes=(OPT_OUT,))
    capabilities = frozenset({Capability.PUSH, Capability.INBOUND_WEBHOOK, Capability.PULL})
    limits = (RateLimit(bucket="api", max_requests=5, window_seconds=10, rolling=True),)

    def __init__(self, scopes: tuple[str, ...] = ("crm", OPT_OUT)):
        super().__init__(batch_size=100)
        self.account = f"hub-{token()}"
        self.scopes = scopes
        self.unsubscribed: set[str] = set()
        self.asked: list[list[str]] = []
        self.fail_pull: list[Exception] = []

    async def validate(self, creds) -> AccountInfo:
        return AccountInfo(id=self.account, name="acme.example", scopes=self.scopes)

    async def pull_events(self, ctx, contacts) -> list[InboundEvent]:
        self.asked.append([contact.object_key for contact in contacts])
        if self.fail_pull:
            raise self.fail_pull.pop(0)
        return [event(self, "unsubscribe", contact.external_id) for contact in contacts if contact.object_key in self.unsubscribed]


def event(crm: PolledCrm, kind: str, external_id: str, object_kind: str = "contact", merged_into: str | None = None) -> InboundEvent:
    return InboundEvent(
        event_id=token(), account_id=crm.account, kind=kind, object_kind=object_kind, external_id=external_id, merged_into=merged_into
    )


class World:
    """Orgs connected to fake targets, one queue between them, and the webhook task's runtime."""

    def __init__(self, as_worker, as_owner, sent: list):
        self.as_worker, self.as_owner, self.sent = as_worker, as_owner, sent
        self.benches: dict[str, Bench] = {}
        self.events = MemoryEventStore()
        self.now = NOW
        self.runtime = inbound.InboundRuntime(sessions=as_worker, events=self.events, now=lambda: self.now)

    async def bench(self, crm: PolledCrm | None = None, leads: int = 0) -> Bench:
        made = Bench(self.as_worker, await new_org(self.as_owner), crm or PolledCrm(), self.sent)
        made.runtime.now = lambda: self.now
        await made.connect()
        self.benches[made.org_id] = made
        if leads:
            search_id, _ = await leads_of(self.as_owner, made.org_id, leads)
            await made.push({"search_id": search_id})
        return made

    async def deliver(self) -> list[tuple[int, float | None]]:
        """What `worker-enrich` does with the queued polls of these orgs. Returns each page and its delay."""
        pages = []
        while self.sent:
            name, message, delay = self.sent.pop(0)
            bench = self.benches.get(message.org_id)
            if name != pull.PULL or bench is None:
                continue  # another test's connection, opened by the same scheduler run
            pages.append((message.batch_no, delay))
            await pull.pull(message.org_id, message.run_id, message.batch_no, bench.runtime)
        return pages

    async def poll(self) -> list[tuple[int, float | None]]:
        await pull.schedule(self.as_owner, self.now, POLLED)
        return await self.deliver()

    async def webhook(self, sent: InboundEvent) -> int:
        await self.events.keep("fakecrm", sent)
        return await inbound.handle("fakecrm", sent.event_id, self.runtime)

    async def rows(self, sql: str, **parameters) -> list:
        async with self.as_owner() as session:
            return list((await session.execute(text(sql), parameters)).all())

    async def contacts(self, bench: Bench) -> list:
        """The bench's contact links: `(object_key, external_id, deleted_in_target_at)`, by email."""
        return await self.rows(
            "SELECT object_key, external_id, deleted_in_target_at FROM sync_links"
            " WHERE connection_id = :id AND object_kind = 'contact' ORDER BY object_key",
            id=bench.connection_id,
        )

    async def suppressed(self, bench: Bench) -> list:
        return await self.rows(
            "SELECT kind, value_hash, source, source_ref, reason FROM suppression_entries WHERE org_id = :org ORDER BY id", org=bench.org_id
        )

    async def pull_runs(self, bench: Bench) -> list:
        return await self.rows("SELECT * FROM sync_runs WHERE connection_id = :id AND kind = 'pull' ORDER BY id", id=bench.connection_id)


@pytest_asyncio.fixture
async def world(as_worker, as_owner, monkeypatch):  # noqa: F811
    sent: list = []

    async def enqueue(queue, name, message, delay=None):
        sent.append((name, message, delay))

    async def enqueue_many(queue, name, messages, delay=None):
        sent.extend((name, message, delay) for message in messages)

    monkeypatch.setattr(push.tasks, "enqueue", enqueue)
    monkeypatch.setattr(push.tasks, "enqueue_many", enqueue_many)
    return World(as_worker, as_owner, sent)


# The daily poll (Postgres)


async def test_a_contact_unsubscribed_in_the_target_joins_the_orgs_suppression_list(world: World):
    bench = await world.bench(leads=3)
    email = (await world.contacts(bench))[1].object_key
    bench.crm.unsubscribed = {email}

    await world.poll()

    assert [(row.kind, bytes(row.value_hash), row.source, row.source_ref, row.reason) for row in await world.suppressed(bench)] == [
        ("email", parse(email)[1], "integration:fakecrm", bench.connection_id, "unsubscribe")
    ]
    (run,) = await world.pull_runs(bench)
    assert (run.kind, run.trigger, run.status, run.created_count, run.total_items) == ("pull", "scheduled", "succeeded", 1, 1)
    assert (run.batches_total, run.batches_done, run.finished_at) == (1, 1, NOW)
    assert [(item.object_kind, item.object_key, item.status, item.external_id) for item in await bench.items(run.id)] == [
        ("suppression", email, "created", None)
    ]
    assert sorted(bench.crm.asked[0]) == [row.object_key for row in await world.contacts(bench)]


async def test_the_poll_runs_once_a_day_and_a_repeat_suppresses_nothing_twice(world: World):
    bench = await world.bench(leads=2)
    bench.crm.unsubscribed = {(await world.contacts(bench))[0].object_key}
    await pull.schedule(world.as_owner, world.now, POLLED)
    first = [entry for entry in world.sent if entry[1].org_id == bench.org_id]
    world.sent.extend(first)  # the queue delivers the message twice

    await world.deliver()
    await world.poll()  # the scheduler's next tick, the same day
    world.now = NOW + timedelta(days=1)
    await world.poll()

    today, tomorrow = await world.pull_runs(bench)
    assert len(first) == 1 and len(bench.crm.asked) == 2
    assert (today.status, today.created_count) == ("succeeded", 1)
    assert (tomorrow.status, tomorrow.created_count, tomorrow.unchanged_count) == ("succeeded", 0, 1)
    assert len(await world.suppressed(bench)) == 1


async def test_an_unsubscribe_reaches_only_the_org_whose_connection_was_polled(world: World):
    theirs = await world.bench(leads=1)
    ours = await world.bench(leads=1)
    their_email, our_email = (await world.contacts(theirs))[0].object_key, (await world.contacts(ours))[0].object_key
    # Each target is asked about its own org's contacts, and says both addresses have opted out.
    theirs.crm.unsubscribed = ours.crm.unsubscribed = {their_email, our_email}

    await world.poll()

    assert theirs.crm.asked == [[their_email]] and ours.crm.asked == [[our_email]]
    assert [bytes(row.value_hash) for row in await world.suppressed(theirs)] == [parse(their_email)[1]]
    assert [(bytes(row.value_hash), row.source_ref) for row in await world.suppressed(ours)] == [(parse(our_email)[1], ours.connection_id)]


async def test_a_poll_asks_a_page_at_a_time_and_waits_out_the_targets_limit(world: World):
    bench = await world.bench(leads=6)
    emails = [row.object_key for row in await world.contacts(bench)]
    bench.crm.unsubscribed = set(emails)
    bench.crm.fail_pull = [ProviderError("rate_limited", "slow down", retry_after=7)]

    pages = await world.poll()

    # Four of five requests per ten seconds; the refused page is asked again, then the rest after a window.
    assert pages == [(0, None), (0, 7), (1, 10.0)]
    assert [len(asked) for asked in bench.crm.asked] == [4, 4, 2]
    (run,) = await world.pull_runs(bench)
    assert (run.status, run.batches_total, run.batches_done, run.created_count) == ("succeeded", 2, 2, 6)
    assert len(await world.suppressed(bench)) == 6


async def test_a_contact_deleted_in_the_target_or_written_long_ago_is_not_asked_about(world: World):
    bench = await world.bench(leads=3)
    gone, old, kept = await world.contacts(bench)
    await world.webhook(event(bench.crm, "deletion", gone.external_id))
    async with world.as_owner() as session, session.begin():
        # Measured from the poll's clock, not the database's, or the test ages with the calendar.
        stale = text("UPDATE sync_links SET synced_at = :at WHERE connection_id = :id AND object_key = :email")
        await session.execute(stale, {"at": NOW - timedelta(days=200), "id": bench.connection_id, "email": old.object_key})

    await world.deliver()

    assert bench.crm.asked == [[kept.object_key]]


async def test_a_connection_without_the_scope_is_not_polled_and_its_pushes_go_on(world: World):
    bench = await world.bench(PolledCrm(scopes=("crm",)), leads=1)

    assert await world.poll() == [] and await world.pull_runs(bench) == []
    # A run opened by hand, or by a webhook, ends at once with nothing asked.
    async with bench.scoped() as session, session.begin():
        run, _ = await store.open_pull_run(session, bench.org_id, bench.connection_id, NOW.date())
    await pull.pull(bench.org_id, run.id, 0, bench.runtime)

    assert (await bench.run(run.id)).status == "succeeded" and bench.crm.asked == []


@pytest.mark.parametrize(("code", "status"), [("auth_expired", "needs_reauth"), ("missing_scope", "active"), ("target_error", "active")])
async def test_a_refused_poll_fails_for_the_day_and_only_a_dead_credential_marks_the_connection(world: World, code: str, status: str):
    bench = await world.bench(leads=1)
    bench.crm.fail_pull = [ProviderError(code, "refused by the target")]

    await world.poll()

    (run,) = await world.pull_runs(bench)
    assert (run.status, run.error_code, run.error_message) == ("failed", code, "refused by the target")
    assert await world.rows("SELECT status FROM connections WHERE id = :id", id=bench.connection_id) == [(status,)]
    assert await world.suppressed(bench) == []


# Webhooks (Postgres)


async def test_a_privacy_deletion_suppresses_the_address_and_forgets_the_targets_id(world: World):
    bench = await world.bench(leads=2)
    erased, kept = await world.contacts(bench)
    sent = event(bench.crm, "privacy_deletion", erased.external_id)

    reached = await world.webhook(sent)
    again = await inbound.handle("fakecrm", sent.event_id, world.runtime)  # a retry that slipped past the replay guard

    assert (reached, again) == (1, 1)
    assert [(bytes(row.value_hash), row.source, row.source_ref, row.reason) for row in await world.suppressed(bench)] == [
        (parse(erased.object_key)[1], "integration:fakecrm", bench.connection_id, "privacy_deletion")
    ]
    assert [(row.object_key, row.external_id) for row in await world.contacts(bench)] == [
        (erased.object_key, None),
        (kept.object_key, kept.external_id),
    ]
    (run,) = await world.pull_runs(bench)
    assert [(item.object_kind, item.object_key, item.status) for item in await bench.items(run.id)] == [("suppression", erased.object_key, "created")]
    assert run.created_count == 1
    # The run is new, so it owes the day's poll: the webhook task sent it.
    assert await world.deliver() == [(0, None)] and (await bench.run(run.id)).status == "succeeded"


async def test_a_deletion_stops_later_pushes_and_is_an_opt_out_only_where_the_connection_says_so(world: World):
    plain = await world.bench(leads=1)
    strict = await world.bench(leads=1)
    async with strict.scoped() as session, session.begin():
        await store.update_connection(session, strict.org_id, strict.connection_id, label=None, settings={"deletion_is_suppression": True})
    (plain_contact,), (strict_contact,) = await world.contacts(plain), await world.contacts(strict)

    await world.webhook(event(plain.crm, "deletion", plain_contact.external_id))
    await world.webhook(event(strict.crm, "deletion", strict_contact.external_id))
    world.sent.clear()

    assert await world.suppressed(plain) == [] and len(await world.suppressed(strict)) == 1
    assert (await world.contacts(plain))[0].deleted_in_target_at == NOW
    search_id = (await world.rows("SELECT search_id FROM sync_runs WHERE connection_id = :id AND kind = 'push'", id=plain.connection_id))[0][0]
    again = await plain.push({"search_id": search_id})
    skipped = {(item.object_kind, item.error_code) for item in await plain.items(again)}
    assert ("contact", "deleted_in_target") in skipped


async def test_a_merge_points_the_link_at_the_surviving_record(world: World):
    bench = await world.bench(leads=1)
    (company,) = await world.rows(
        "SELECT external_id FROM sync_links WHERE connection_id = :id AND object_kind = 'company'", id=bench.connection_id
    )

    await world.webhook(event(bench.crm, "merge", company.external_id, object_kind="company", merged_into="company-survivor"))

    assert await world.rows("SELECT external_id FROM sync_links WHERE connection_id = :id AND object_kind = 'company'", id=bench.connection_id) == [
        ("company-survivor",)
    ]
    assert await world.suppressed(bench) == []


async def test_an_event_reaches_every_org_connected_to_the_account_and_each_only_for_its_own_records(world: World):
    crm = PolledCrm()
    first = await world.bench(crm, leads=1)
    second = await world.bench(crm, leads=1)
    (pushed,) = await world.contacts(first)

    reached = await world.webhook(event(crm, "privacy_deletion", pushed.external_id))
    nobody = await world.webhook(event(PolledCrm(), "privacy_deletion", pushed.external_id))
    never_pushed = await world.webhook(event(crm, "privacy_deletion", "contact-nobody@example.com"))

    assert (reached, nobody, never_pushed) == (2, 0, 2)
    assert len(await world.suppressed(first)) == 1 and await world.suppressed(second) == []
    assert (await world.contacts(second))[0].external_id is not None


async def test_a_disconnected_connection_takes_no_events(world: World):
    bench = await world.bench(leads=1)
    (pushed,) = await world.contacts(bench)
    async with bench.scoped() as session, session.begin():
        await store.disconnect(session, bench.org_id, bench.connection_id)

    assert await world.webhook(event(bench.crm, "privacy_deletion", pushed.external_id)) == 0
    assert await world.suppressed(bench) == [] and await world.pull_runs(bench) == []


# The endpoint, the event store and the pace (no database)


def hubspot_body(now_ms: int, *event_ids: int) -> bytes:
    sent = [{"eventId": n, "portalId": 42, "subscriptionType": "contact.privacyDeletion", "objectId": 7, "occurredAt": now_ms} for n in event_ids]
    return json.dumps(sent).encode()


def signed(body: bytes, stamp: int, secret: str = SECRET) -> dict[str, str]:
    url = f"{ORIGIN}{V2}/webhooks/hubspot"
    signature = base64.b64encode(hmac.new(secret.encode(), b"POST" + url.encode() + body + str(stamp).encode(), hashlib.sha256).digest())
    return {"X-HubSpot-Signature-v3": signature.decode(), "X-HubSpot-Request-Timestamp": str(stamp), "Content-Type": "application/json"}


@pytest.fixture
def hooked(tmp_path):
    made = wired(tmp_path)
    made.app.state.providers = {"hubspot": HubSpot("cid", SECRET), "fakecrm": FakeCrm()}
    return made


async def test_a_signed_webhook_is_answered_empty_and_each_new_event_is_queued_once(hooked):
    now = int(time.time() * 1000)
    body, later = hubspot_body(now, 1, 2), hubspot_body(now, 2, 3)
    async with hooked.client() as client:
        first = await client.post(f"{V2}/webhooks/hubspot", content=body, headers=signed(body, now))
        replay = await client.post(f"{V2}/webhooks/hubspot", content=body, headers=signed(body, now))
        overlap = await client.post(f"{V2}/webhooks/hubspot", content=later, headers=signed(later, now))

    assert [(answer.status_code, answer.content) for answer in (first, replay, overlap)] == [(200, b"")] * 3
    assert [(queue, name, message.provider, message.event_id, message.org_id) for queue, name, message in hooked.sent.messages] == [
        ("sync", "sync.webhook", "hubspot", event_id, "") for event_id in ("1", "2", "3")
    ]
    kept = await hooked.app.state.webhook_events.get("hubspot", "3")
    assert (kept.kind, kept.account_id, kept.external_id) == ("privacy_deletion", "42", "7")


async def test_a_webhook_that_is_forged_stale_oversized_or_for_no_provider_queues_nothing(hooked):
    now = int(time.time() * 1000)
    body = hubspot_body(now, 1)
    big = b"[" + b" " * 1_100_000 + b"]"
    async with hooked.client() as client:
        forged = await client.post(f"{V2}/webhooks/hubspot", content=body, headers=signed(body, now, "other"))
        tampered = await client.post(f"{V2}/webhooks/hubspot", content=body + b" ", headers=signed(body, now))
        stale = await client.post(f"{V2}/webhooks/hubspot", content=body, headers=signed(body, now - 6 * 60_000))
        unsigned = await client.post(f"{V2}/webhooks/hubspot", content=body, headers={"Content-Type": "application/json"})
        oversized = await client.post(f"{V2}/webhooks/hubspot", content=big, headers=signed(big, now))
        unknown = await client.post(f"{V2}/webhooks/nope", content=body, headers=signed(body, now))
        no_webhooks = await client.post(f"{V2}/webhooks/fakecrm", content=body, headers=signed(body, now))

    assert [error_code(answer) for answer in (forged, tampered, stale, unsigned)] == [(401, "unauthenticated")] * 4
    assert error_code(oversized) == (413, "payload_too_large")
    assert error_code(unknown) == (404, "not_found") and error_code(no_webhooks) == (404, "not_found")
    assert hooked.sent.messages == []


async def test_the_event_store_takes_an_event_in_once_and_gives_it_back():
    events = MemoryEventStore()
    sent = InboundEvent(event_id="e1", account_id="42", kind="deletion", object_kind="company", external_id="9")

    assert [await events.keep("hubspot", sent), await events.keep("hubspot", sent), await events.keep("other", sent)] == [True, False, True]
    assert await events.get("hubspot", "e1") == sent and await events.get("hubspot", "e2") is None


async def test_a_page_is_sized_to_the_providers_tightest_limit_and_a_scope_decides_who_is_polled():
    hubspot = HubSpot("cid", SECRET)

    # 110 requests per 10 s with a fifth held back for pushes: 88 contacts, then a window's wait.
    assert pull.pace(hubspot) == (88, 10.0) and pull.pace(FakeCrm()) == (100, 0.0)
    assert pull.pollable(hubspot, ["crm.objects.contacts.read", "communication_preferences.read"])
    assert not pull.pollable(hubspot, ["crm.objects.contacts.read"]) and not pull.pollable(FakeCrm(), ["crm"])
