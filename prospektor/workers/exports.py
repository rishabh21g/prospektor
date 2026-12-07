"""`export.build` on the `sync` queue, hosted by `worker-enrich`.

`prospektor-worker --queues enrich,sync --module prospektor.workers.enrich --module prospektor.workers.exports`

The task's state is its `exports` row, not a `search_tasks` row. A message may arrive twice, or on
two workers at once: one of them builds the file, the others find the build taken and stop.
"""

import logging
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from pydantic import ValidationError
from sqlalchemy import Row
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from prospektor import tasks
from prospektor.core import export_file
from prospektor.db import get_session_factory
from prospektor.db.engine import org_sessions
from prospektor.storage import exports as store
from prospektor.storage.lead_selection import Selection
from prospektor.storage.objects import ObjectStore, export_key, export_prefix, get_object_store
from prospektor.storage.suppression_store import visible_leads
from prospektor.tasks import ExportMessage

logger = logging.getLogger(__name__)

TASK, QUEUE = "export.build", "sync"
BATCH_ROWS = 1000
RESEND_AFTER = timedelta(minutes=10)
FAIL_AFTER = timedelta(hours=1)
EXPIRE_BATCH = 500

Sessions = async_sessionmaker[AsyncSession]


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass
class ExportRuntime:
    sessions: Sessions
    objects: ObjectStore
    now: Callable[[], datetime] = _utc_now
    batch_rows: int = BATCH_ROWS


_runtime: ExportRuntime | None = None


def configure(runtime: ExportRuntime | None) -> None:
    """Set what the handler uses. Tests pass their own sessions and store; None forgets it."""
    global _runtime
    _runtime = runtime


def get_runtime() -> ExportRuntime:
    global _runtime
    if _runtime is None:
        _runtime = ExportRuntime(sessions=get_session_factory(), objects=get_object_store())
    return _runtime


async def _file(session: AsyncSession, export: Row, runtime: ExportRuntime, written: list[int]) -> AsyncIterator[bytes]:
    """The file in pieces: the header, then each batch of leads after source exclusion and suppression.

    `written` collects the number of leads in each piece.
    """
    selection = Selection.model_validate(export.selection)
    excluded = frozenset(export.exclude_sources or ())
    yield export_file.header(export.format, export.columns)
    after = None
    while True:
        leads, after = await store.read_leads(session, export.org_id, selection, after=after, limit=runtime.batch_rows)
        if not leads:
            return
        allowed = [kept for lead in leads if (kept := export_file.without_sources(lead, excluded)) is not None]
        # Suppression as it stands when the file is written, also for values stored before the opt-out.
        visible = await visible_leads(session, export.org_id, allowed)
        written.append(len(visible))
        yield export_file.encode(visible, export.format, export.columns)


async def build(org_id: str, export_id: str, runtime: ExportRuntime | None = None) -> bool:
    """Build the export's file once. True when this call wrote it."""
    runtime = runtime or get_runtime()
    sessions = org_sessions(runtime.sessions, org_id)
    async with sessions() as session, session.begin():
        export = await store.claim(session, org_id, export_id)
    if export is None:
        logger.info("export %s is not waiting to be built; skipped", export_id)
        return False
    key = export_key(org_id, export_id, export.format)
    try:
        async with sessions() as session, session.begin():
            if not await store.lock_build(session, org_id, export_id):
                logger.info("export %s is being built by another worker; skipped", export_id)
                return False
            written: list[int] = []
            size = await runtime.objects.put(key, _file(session, export, runtime, written))
            kept = await store.finish(
                session, org_id, export_id, row_count=sum(written), size_bytes=size, object_key=key, now=runtime.now()
            )
        if not kept:
            # Deleted while it was being written: no row may point at the file, so it goes too.
            await runtime.objects.delete_prefix(export_prefix(org_id, export_id))
        return kept
    except ValidationError as refused:
        # The stored selection cannot be read by this build: no retry would change that.
        async with sessions() as session, session.begin():
            await store.fail(session, org_id, export_id, f"The stored selection cannot be read ({refused.error_count()} problems).", runtime.now())
        return False


@tasks.task(TASK, queue=QUEUE, message_type=ExportMessage)
async def build_export(message: ExportMessage) -> None:
    """Any other failure leaves the row `running`; the scheduler re-sends it, and fails it after an hour."""
    await build(message.org_id, message.export_id)


async def resend_stalled(sessions: Sessions, now: datetime) -> dict[str, int]:
    """Scheduler job `resend_exports`. Runs across orgs, as `prospektor_admin`."""
    async with sessions() as session, session.begin():
        stalled = await store.sweep_open(session, now, resend_after=RESEND_AFTER, fail_after=FAIL_AFTER)
    by_org = [ExportMessage(org_id=org_id, export_id=export_id) for org_id, export_id in stalled.resend]
    if by_org:
        await tasks.enqueue_many(QUEUE, TASK, by_org)
    return {"resent": len(by_org), "failed": stalled.failed}


async def expire_files(sessions: Sessions, objects: ObjectStore, now: datetime) -> dict[str, int]:
    """Scheduler job `expire_exports`: delete the object, then set the row `expired`."""
    async with sessions() as session:
        due = await store.due_for_expiry(session, now, EXPIRE_BATCH)
    for row in due:
        await objects.delete_prefix(export_prefix(row.org_id, row.id))
    async with sessions() as session, session.begin():
        expired = await store.mark_expired(session, [row.id for row in due], now)
    return {"expired": expired}
