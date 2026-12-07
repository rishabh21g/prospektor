"""Events on `search_events`."""

from collections.abc import Awaitable, Callable

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from prospektor.db import models
from prospektor.pipeline.events import Event, StageProgress, message
from prospektor.storage.lane import Lane

EVENTS = models.SearchEvent.__table__

# seq is None for an event that is not stored (`tick`).
Publish = Callable[[str, int | None, Event], Awaitable[None]]
# (search_id, stage) -> whether a `stage.progress` may be stored now. The workers pass the 2 s Redis throttle.
ProgressGate = Callable[[str, str], Awaitable[bool]]

_NEXT_SEQ = text("""
UPDATE searches SET event_seq = event_seq + 1, last_progress_at = now()
WHERE id = :search_id AND org_id = :org_id
RETURNING event_seq
""")


async def always(search_id: str, stage: str) -> bool:
    return True


class PgEvents:
    """`seq` is issued under the search's row lock, which the emitter holds until its transaction ends.

    So two emitters of one search run one after the other, and sequence numbers are gapless and in
    commit order. Emit late in a transaction: every other emitter of the search waits meanwhile.

    publish is called once the row is written, inside the caller's transaction; a publisher that
    must not announce a rolled-back event holds what it is given until the commit.
    """

    def __init__(
        self,
        db: AsyncSession | Lane,
        org_id: str | None = None,
        publish: Publish | None = None,
        allow_progress: ProgressGate = always,
    ):
        self._db = Lane.of(db, org_id)
        if self._db.org_id is None:
            raise ValueError("Events are tenant rows: an org id is required.")
        self._publish = publish
        self._allow_progress = allow_progress

    async def emit(self, search_id: str, event: Event) -> None:
        if isinstance(event, StageProgress) and not await self._allow_progress(search_id, event.stage):
            return
        seq = await self._store(search_id, event) if event.persisted else None
        if self._publish:
            await self._publish(search_id, seq, event)

    async def _store(self, search_id: str, event: Event) -> int:
        owner = {"search_id": search_id, "org_id": self._db.org_id}
        seq = (await self._db.execute(_NEXT_SEQ, owner)).scalar_one_or_none()
        if seq is None:
            raise LookupError(f"No search {search_id} in this org.")
        row = owner | {
            "seq": seq,
            "type": event.type,
            "stage": getattr(event, "stage", None),
            "data": event.data,
            "message": message(event),
        }
        await self._db.execute(EVENTS.insert().values(row))
        return seq
