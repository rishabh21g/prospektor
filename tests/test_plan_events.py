"""plan's events reach the stream as they happen, not when the task ends (a region's first download takes a minute)."""

from types import SimpleNamespace

import pytest

from prospektor.pipeline.events import SearchStarted, StageStarted
from prospektor.workers.runtime import MemoryProgress
from prospektor.workers.search import _PromptEvents
from prospektor.workers.stage import EventBuffer

pytestmark = pytest.mark.asyncio


class _Session:
    def __init__(self, log: list[str]):
        self._log = log

    async def commit(self) -> None:
        self._log.append("commit")


class _Stored:
    """Stands in for PgEvents: stores, then hands the event to the task's buffer."""

    def __init__(self, log: list[str], buffer: EventBuffer):
        self._log, self._buffer, self._seq = log, buffer, 0

    async def emit(self, search_id: str, event) -> None:
        self._seq += 1
        self._log.append(f"store {event.type}")
        await self._buffer.add(search_id, self._seq, event)


def _context(log: list[str], progress) -> SimpleNamespace:
    return SimpleNamespace(session=_Session(log), events=EventBuffer(), runtime=SimpleNamespace(progress=progress))


async def test_each_plan_event_is_committed_then_announced_before_the_next() -> None:
    log: list[str] = []
    progress = MemoryProgress()
    ctx = _context(log, progress)
    events = _PromptEvents(ctx, _Stored(log, ctx.events))

    await events.emit("srch_1", SearchStarted())
    assert log == ["store search.started", "commit"]
    assert [(target, payload["seq"], payload["type"]) for target, payload in progress.published] == [("srch_1", 1, "search.started")]

    await events.emit("srch_1", StageStarted(stage="download"))
    assert [payload["stage"] for _, payload in progress.published] == [None, "download"]
    # Nothing is left for the task's own announcement to repeat.
    assert ctx.events.drain() == []


async def test_an_announcement_that_fails_does_not_fail_the_plan() -> None:
    class Down:
        async def publish(self, search_id: str, payload: dict) -> None:
            raise ConnectionError("redis is down")

    log: list[str] = []
    ctx = _context(log, Down())
    await _PromptEvents(ctx, _Stored(log, ctx.events)).emit("srch_1", SearchStarted())
    assert log == ["store search.started", "commit"]
