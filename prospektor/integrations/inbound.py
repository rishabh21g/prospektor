"""What the target tells us: an unsubscribe, a privacy deletion, a deletion, a merge.

`api` verifies a webhook and keeps its events (`accept`); `sync.webhook` on `worker-enrich` finds the
connections of the account an event names and applies it to each, in a session scoped to that org.
The daily poll (`pull.py`) applies its events through the same `apply`. Every step can be repeated:
a suppression entry and an item are inserted once, and a link row is set to what it already holds.

`prospektor-worker --queues enrich,sync … --module prospektor.integrations.inbound`
"""

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Row
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from prospektor import tasks
from prospektor.db import get_session_factory
from prospektor.db.engine import org_sessions
from prospektor.integrations.provider import Capability, InboundEvent, Provider
from prospektor.integrations.webhook_events import EventStore, RedisEventStore
from prospektor.storage import integrations as store
from prospektor.storage import suppression_store, sync_routing
from prospektor.storage.redis import get_redis
from prospektor.tasks import Message, SyncMessage

logger = logging.getLogger(__name__)

QUEUE, WEBHOOK, PULL = "sync", "sync.webhook", "sync.pull"
_OPT_OUTS = ("unsubscribe", "privacy_deletion")

Send = Callable[[str, str, Message], Any]


class WebhookMessage(Message):
    """`sync.webhook`: the event is in Redis. It names a vendor account, so no org is known yet."""

    org_id: str = ""
    provider: str
    event_id: str


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass
class InboundRuntime:
    sessions: async_sessionmaker[AsyncSession]
    events: EventStore
    now: Callable[[], datetime] = _utc_now


_runtime: InboundRuntime | None = None


def configure(runtime: InboundRuntime | None) -> None:
    """Set what the handler uses. Tests pass their own; None forgets it."""
    global _runtime
    _runtime = runtime


def get_runtime() -> InboundRuntime:
    global _runtime
    if _runtime is None:
        _runtime = InboundRuntime(sessions=get_session_factory(), events=RedisEventStore(get_redis()))
    return _runtime


async def accept(
    provider: Provider, headers: Mapping[str, str], body: bytes, url: str, events: EventStore, send: Send
) -> int:
    """Verify a webhook and queue each event not seen before. Raises WebhookRejected. Returns how many were new."""
    fresh = 0
    for event in provider.verify_webhook(headers, body, url):
        if await events.keep(provider.name, event):
            send(QUEUE, WEBHOOK, WebhookMessage(provider=provider.name, event_id=event.event_id))
            fresh += 1
    return fresh


def source_of(provider: str) -> str:
    """`suppression_entries.source` of an entry a connection made."""
    return f"integration:{provider}"


async def _suppress(session: AsyncSession, org_id: str, connection: Row, run_id: str, link: Row, reason: str) -> bool:
    """Put a contact's address on the org's list and record it under the run. False for a value that is no address."""
    try:
        kind, hashed = suppression_store.parse(link.object_key)
    except ValueError:
        return False
    entry = suppression_store.NewEntry(kind=kind, value_hash=hashed, reason=reason, source_ref=connection.id)
    added = await suppression_store.add_entries(session, org_id, [entry], source=source_of(connection.provider))
    item = {
        "run_id": run_id, "connection_id": connection.id, "lead_id": None, "record_key": link.record_key,
        "object_kind": "suppression", "object_key": link.object_key, "batch_no": 0, "payload_hash": None,
        "status": "created" if added else "unchanged", "error_code": None,
    }  # fmt: skip
    await store.add_items(session, org_id, [item])
    return True


async def apply(session: AsyncSession, org_id: str, connection: Row, run_id: str, event: InboundEvent, now: datetime) -> str | None:
    """Do what the event asks, inside the caller's transaction. None for a record we never wrote."""
    of_record = (session, org_id, connection.id, event.object_kind, event.external_id)
    links = await store.links_of_external(*of_record)
    if not links:
        return None
    if event.kind == "merge":
        if event.merged_into and event.merged_into != event.external_id:
            await store.change_links_of_external(*of_record, {"external_id": event.merged_into, "external_url": None})
        return "merged"
    opt_out = event.kind in _OPT_OUTS
    if event.kind == "deletion":
        await store.change_links_of_external(*of_record, {"deleted_in_target_at": now})
        # Deleting a CRM record is housekeeping unless the connection says otherwise.
        opt_out = bool((connection.settings or {}).get("deletion_is_suppression"))
    elif event.kind == "privacy_deletion":
        await store.change_links_of_external(*of_record, {"external_id": None, "external_url": None})
    if not opt_out or event.object_kind != "contact":
        return "deleted"
    suppressed = await _suppress(session, org_id, connection, run_id, links[0], event.kind)
    return "suppressed" if suppressed else None


async def _deliver(runtime: InboundRuntime, org_id: str, connection_id: str, event: InboundEvent) -> bool:
    """Apply one event to one connection, under that day's pull run. True when the run is new and owes its poll."""
    sessions = org_sessions(runtime.sessions, org_id)
    now = runtime.now()
    async with sessions() as session, session.begin():
        connection = await store.get_connection(session, org_id, connection_id)
        if connection is None or connection.status != "active":
            return False
        run, created = await store.open_pull_run(session, org_id, connection_id, now.date())
        # Locked: the poll's own page tallies the same run.
        await store.get_run(session, org_id, run.id, lock=True)
        if await apply(session, org_id, connection, run.id, event, now) is not None:
            await store.tally(session, org_id, run.id, now=now)
    if created:
        await tasks.enqueue(QUEUE, PULL, SyncMessage(org_id=org_id, run_id=run.id))
    return created


async def handle(provider: str, event_id: str, runtime: InboundRuntime | None = None) -> int:
    """Route a kept event to every active connection of its account. Returns how many it reached."""
    runtime = runtime or get_runtime()
    event = await runtime.events.get(provider, event_id)
    if event is None:
        return 0
    async with runtime.sessions() as session:
        routes = await sync_routing.inbound_connections(session, provider, event.account_id)
    if not routes:
        logger.info("webhook event of %s for an account nobody has connected; dropped", provider)
    for org_id, connection_id in routes:
        await _deliver(runtime, org_id, connection_id, event)
    return len(routes)


def takes_webhooks(provider: Provider) -> bool:
    return Capability.INBOUND_WEBHOOK in provider.capabilities


@tasks.task(WEBHOOK, queue=QUEUE, message_type=WebhookMessage)
async def handle_webhook(message: WebhookMessage) -> None:
    await handle(message.provider, message.event_id)
