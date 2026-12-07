"""`source.purge` on the `sync` queue, hosted by `worker-enrich`: delete what an org holds from one source.

`prospektor-worker --queues enrich,sync … --module prospektor.workers.source_purge`

The task's state is `org_sources.last_purge`. A message may arrive twice: the second finds the purge
no longer queued and stops. The rows go in one transaction; the export files after it commits.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from prospektor import tasks
from prospektor.core.audit import Actor, audit
from prospektor.db import get_session_factory
from prospektor.db.engine import org_sessions
from prospektor.storage import org_sources, source_purge
from prospektor.storage.objects import ObjectStore, export_prefix, get_object_store
from prospektor.tasks.messages import Message

logger = logging.getLogger(__name__)

TASK, QUEUE = "source.purge", "sync"
PURGED = "source.purged"


class PurgeMessage(Message):
    """`source.purge`: its state is the org's `org_sources` row for the source."""

    source: str
    purge_id: str


@dataclass
class PurgeRuntime:
    sessions: async_sessionmaker[AsyncSession]
    objects: ObjectStore
    now: Callable[[], datetime] = lambda: datetime.now(UTC)


_runtime: PurgeRuntime | None = None


def configure(runtime: PurgeRuntime | None) -> None:
    """Set what the handler uses. Tests pass their own sessions and store; None forgets it."""
    global _runtime
    _runtime = runtime


def get_runtime() -> PurgeRuntime:
    global _runtime
    if _runtime is None:
        _runtime = PurgeRuntime(sessions=get_session_factory(), objects=get_object_store())
    return _runtime


async def run(org_id: str, source: str, purge_id: str, runtime: PurgeRuntime | None = None) -> bool:
    """Purge once. True when this call did it."""
    runtime = runtime or get_runtime()
    sessions = org_sessions(runtime.sessions, org_id)
    try:
        async with sessions() as session, session.begin():
            # The row lock taken here keeps a second delivery waiting, and it then finds the purge done.
            if not await org_sources.claim_purge(session, org_id, source, purge_id):
                logger.info("purge %s of %s is not waiting to run; skipped", purge_id, source)
                return False
            purged = await source_purge.purge(session, org_id, source)
            done = {
                "status": "done",
                "finished_at": runtime.now().isoformat(),
                "deleted_values": purged.values,
                "deleted_leads": purged.leads,
            }
            await org_sources.set_purge(session, org_id, source, purge_id, done)
            counts = {"purge_id": purge_id, "values": purged.values, "leads": purged.leads, "files": len(purged.export_ids)}
            await audit(session, Actor("system", org_id=org_id), PURGED, target_type="source", target_id=source, meta=counts)
    except Exception:
        async with sessions() as session, session.begin():
            failed = {"status": "failed", "finished_at": runtime.now().isoformat()}
            await org_sources.set_purge(session, org_id, source, purge_id, failed)
        raise
    for export_id in purged.export_ids:
        await runtime.objects.delete_prefix(export_prefix(org_id, export_id))
    return True


@tasks.task(TASK, queue=QUEUE, message_type=PurgeMessage)
async def purge_source(message: PurgeMessage) -> None:
    await run(message.org_id, message.source, message.purge_id)
