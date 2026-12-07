"""The daily poll: ask the target which pushed contacts have unsubscribed.

The scheduler opens one `pull` run a day for every connection that can be polled (`schedule`), and
`sync.pull` on `worker-enrich` asks about one page of contacts per message. A page is sized to the
provider's own rate limit and the next one waits a window, so a poll never takes the whole limit.
All state is the run and the link rows: a page delivered twice suppresses nothing twice.

`prospektor-worker --queues enrich,sync … --module prospektor.integrations.pull`
"""

import math
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import Row
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from prospektor import tasks
from prospektor.db.engine import OrgSessions, org_sessions
from prospektor.integrations import connections, inbound, push, registry
from prospektor.integrations.provider import Capability, InboundEvent, Provider, ProviderError, Pushed
from prospektor.storage import integrations as store
from prospektor.storage import sync_routing
from prospektor.tasks import SyncMessage

QUEUE, PULL = inbound.QUEUE, inbound.PULL
# Contacts written longer ago than this are no longer asked about (an estimate).
WINDOW_DAYS = 180
PAGE = 100
# The share of a vendor's limit a poll may use.
HEADROOM = 0.8
RATE_LIMIT_RETRY_S = 10.0


def pollable(provider: Provider, scopes: Any) -> bool:
    return Capability.PULL in provider.capabilities and set(provider.auth.pull_scopes) <= set(scopes or ())


def pace(provider: Provider) -> tuple[int, float]:
    """Contacts per page and the wait before the next: one request a contact, inside the tightest limit."""
    if not provider.limits:
        return PAGE, 0.0
    tightest = min(provider.limits, key=lambda limit: limit.max_requests / limit.window_seconds)
    return max(1, int(tightest.max_requests * HEADROOM)), float(tightest.window_seconds)


async def schedule(
    sessions: async_sessionmaker[AsyncSession], now: datetime, polled: Mapping[str, tuple[str, ...]] | None = None
) -> dict[str, int]:
    """Open today's run for every connection that can be polled and send the ones still to start.

    Runs across orgs, as `prospektor_admin`. Safe to repeat: a connection has one run a day.
    """
    polled = registry.pull_scopes() if polled is None else polled
    async with sessions() as session:
        found = await sync_routing.active_connections(session, sorted(polled))
    due = [row for row in found if set(polled[row.provider]) <= set(row.scopes)]
    waiting = []
    for row in due:
        async with org_sessions(sessions, row.org_id)() as session, session.begin():
            run, _ = await store.open_pull_run(session, row.org_id, row.id, now.date())
        if run.status == "queued":
            waiting.append(SyncMessage(org_id=row.org_id, run_id=run.id))
    if waiting:
        await tasks.enqueue_many(QUEUE, PULL, waiting)
    return {"connections": len(due), "sent": len(waiting)}


async def _end(sessions: OrgSessions, run_id: str, status: str, now: datetime, **values: Any) -> None:
    async with sessions() as session, session.begin():
        await store.get_run(session, sessions.org_id, run_id, lock=True)
        await store.tally(session, sessions.org_id, run_id, now=now)
        await store.set_run(session, sessions.org_id, run_id, status=status, finished_at=now, **values)


async def _ask(
    sessions: OrgSessions, runtime: push.PushRuntime, provider: Provider, connection: Row, contacts: list[Row]
) -> list[InboundEvent]:
    row, creds = await connections.fresh(sessions, runtime.ring, provider, connection.id, runtime.now())
    ctx = connections.context(provider, row, creds)
    async with ctx.http:
        return await provider.pull_events(ctx, [Pushed(external_id=c.external_id, object_key=c.object_key) for c in contacts])


async def _refused(sessions: OrgSessions, run_id: str, connection: Row, error: ProviderError, now: datetime) -> None:
    """The poll stops for today. Only a dead credential marks the connection: a missing scope leaves pushes working."""
    if error.code == "auth_expired":
        async with sessions() as session, session.begin():
            await store.needs_reauth(session, sessions.org_id, connection.id, error.code)
    await _end(sessions, run_id, "failed", now, error_code=error.code, error_message=error.message[:300])


async def pull(org_id: str, run_id: str, page: int, runtime: push.PushRuntime | None = None) -> None:
    """Ask about one page of the run's contacts, record who has unsubscribed, and send the next page."""
    runtime = runtime or push.get_runtime()
    sessions, now = org_sessions(runtime.sessions, org_id), runtime.now()
    async with sessions() as session, session.begin():
        run = await store.get_run(session, org_id, run_id)
        # The page the run owes next, and no other: a message delivered twice is dropped.
        if run is None or run.kind != "pull" or run.status not in ("queued", "running") or run.batches_done != page:
            return
        connection = await store.get_connection(session, org_id, run.connection_id)
        await store.set_run(session, org_id, run_id, status="running", started_at=run.started_at or now, heartbeat_at=now)
    provider = runtime.providers.get(connection.provider) if connection is not None else None
    if connection is None or provider is None or connection.status != "active":
        code = "not_found" if connection is None or provider is None else connection.status
        await _end(sessions, run_id, "failed", now, error_code=code, error_message="The connection cannot be polled.")
        return
    if not pollable(provider, connection.scopes):
        # A day's run that only holds what webhooks brought.
        await _end(sessions, run_id, "succeeded", now)
        return
    size, wait = pace(provider)
    since = now - timedelta(days=int((connection.settings or {}).get("pull_window_days") or WINDOW_DAYS))
    async with sessions() as session, session.begin():
        total = await store.count_pushed_contacts(session, org_id, connection.id, since=since)
        contacts = await store.pushed_contacts(session, org_id, connection.id, since=since, offset=page * size, limit=size)
    try:
        events = await _ask(sessions, runtime, provider, connection, contacts) if contacts else []
    except connections.NotConnected as error:
        await _end(sessions, run_id, "failed", now, error_code=error.code, error_message="Reconnect this connection.")
        return
    except ProviderError as error:
        if error.code == "rate_limited":
            delay = error.retry_after or wait or RATE_LIMIT_RETRY_S
            await tasks.enqueue(QUEUE, PULL, SyncMessage(org_id=org_id, run_id=run_id, batch_no=page), delay=delay)
        else:
            await _refused(sessions, run_id, connection, error, now)
        return
    async with sessions() as session, session.begin():
        await store.get_run(session, org_id, run_id, lock=True)
        for event in events:
            await inbound.apply(session, org_id, connection, run_id, event, now)
        await store.tally(session, org_id, run_id, batches_done=page + 1, now=now)
        await store.set_run(session, org_id, run_id, batches_total=math.ceil(total / size))
    if (page + 1) * size < total:
        await tasks.enqueue(QUEUE, PULL, SyncMessage(org_id=org_id, run_id=run_id, batch_no=page + 1), delay=wait or None)
    else:
        await _end(sessions, run_id, "succeeded", now)


@tasks.task(PULL, queue=QUEUE, message_type=SyncMessage)
async def pull_page(message: SyncMessage) -> None:
    await pull(message.org_id, message.run_id, message.batch_no)
