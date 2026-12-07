"""Replay and follow for `GET /searches/{id}/events`.

Subscribe first, then replay `search_events`, then follow the channel, dropping sequence numbers
already sent: an event cannot fall between the replay and the subscription. Postgres is re-read on a
timer, so the channel is an accelerator and a gap in it is filled from the table. No database
connection is held while waiting.
"""

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager, AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from typing import Any, Protocol

from redis.asyncio import Redis
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.responses import StreamingResponse

from prospektor.db import models
from prospektor.db.engine import set_org
from prospektor.interfaces.api_v2.errors import ApiError
from prospektor.storage.searches import TERMINAL

logger = logging.getLogger(__name__)

FINISHED_EVENT = "search.finished"
RETRY_HINT = "retry: 1000\n\n"
KEEP_ALIVE = ": keep-alive\n\n"


def events_channel(search_id: str) -> str:
    """The channel the workers publish on (`prospektor/workers/runtime.py`); a test holds the two together."""
    return f"pk:evt:{search_id}"


@dataclass(frozen=True)
class StreamTimings:
    keepalive_s: float = 15
    repoll_s: float = 5  # with a live subscription
    fallback_poll_s: float = 2  # without one
    recheck_s: float = 60  # the principal and the search's org
    max_s: float = 30 * 60  # then the client reconnects with Last-Event-ID
    progress_min_s: float = 1
    buffer: int = 100


class StreamOverflow(Exception):
    """The client is slower than the search: the stream closes and the client resumes."""


class Subscription(Protocol):
    async def get(self, timeout: float) -> dict[str, Any] | None:
        """The next channel payload, or None after `timeout` seconds."""
        ...


Subscribe = Callable[[str], AbstractAsyncContextManager[Subscription]]


class SearchFeed(Protocol):
    """One search as one caller may see it. Every method opens and closes its own short session."""

    async def events_after(self, seq: int) -> Sequence[dict[str, Any]]:
        """Stored events past `seq`, in order, in the shape of the `status` event."""
        ...

    async def progress(self) -> dict[str, Any] | None:
        """The `progress` snapshot, or None when there is nothing to show yet."""
        ...

    async def final(self) -> dict[str, Any] | None:
        """The final `Search` once the search has ended, else None."""
        ...

    async def allowed(self) -> bool:
        """Whether the caller may still follow: the session or key is live and the search is in its org."""
        ...


def frame(event: str, data: Any, event_id: int | None = None) -> str:
    lines = [f"id: {event_id}"] if event_id is not None else []
    lines += [f"event: {event}", f"data: {json.dumps(data, separators=(',', ':'), default=str)}"]
    return "\n".join(lines) + "\n\n"


def _status(payload: dict[str, Any]) -> str:
    return frame("status", payload, payload["seq"])


async def search_events(
    feed: SearchFeed,
    subscribe: Subscribe,
    search_id: str,
    after: int = 0,
    timings: StreamTimings = StreamTimings(),
) -> AsyncIterator[str]:
    """The stream's frames: `status` (stored), `progress` (live), then `end`."""
    now = asyncio.get_running_loop().time
    opened = now()
    sent = after

    async def catch_up() -> list[str]:
        nonlocal sent
        frames = []
        for payload in await feed.events_after(sent):
            if payload["seq"] > sent:
                frames.append(_status(payload))
                sent = payload["seq"]
        return frames

    async def ending() -> list[str] | None:
        final = await feed.final()
        if final is None:
            return None
        # Events committed between the last read and the end are not lost.
        return [*await catch_up(), frame("end", final)]

    async with AsyncExitStack() as stack:
        subscription: Subscription | None = None
        try:
            subscription = await stack.enter_async_context(subscribe(search_id))
        except Exception:
            logger.warning("No live channel for %s; polling instead", search_id, exc_info=True)

        for line in await catch_up():
            yield line
        snapshot = await feed.progress()
        if snapshot is not None:
            yield frame("progress", snapshot)
        last_progress = last_frame = now()
        progress_due = False
        next_poll = now()  # the first pass checks whether the search has already ended
        next_check = now() + timings.recheck_s

        while True:
            out: list[str] = []
            if now() - opened >= timings.max_s:
                yield RETRY_HINT
                return
            if now() >= next_check:
                if not await feed.allowed():
                    yield frame("error", {"code": "unauthenticated"})
                    return
                next_check = now() + timings.recheck_s
            if now() >= next_poll:
                out += await catch_up()
                # A stored event may have moved the stage: the snapshot follows it.
                progress_due = progress_due or bool(out)
                end = await ending()
                if end is not None:
                    for line in [*out, *end]:
                        yield line
                    return
                next_poll = now() + (timings.repoll_s if subscription else timings.fallback_poll_s)
            if progress_due and now() - last_progress >= timings.progress_min_s:
                snapshot = await feed.progress()
                if snapshot is not None:
                    out.append(frame("progress", snapshot))
                last_progress, progress_due = now(), False
            if not out and now() - last_frame >= timings.keepalive_s:
                out.append(KEEP_ALIVE)
            for line in out:
                yield line
                last_frame = now()

            wake = min(next_poll, next_check, last_frame + timings.keepalive_s, opened + timings.max_s)
            if progress_due:
                wake = min(wake, last_progress + timings.progress_min_s)
            wait = max(0.0, wake - now())
            if subscription is None:
                await asyncio.sleep(wait)
                continue
            try:
                message = await subscription.get(wait)
            except StreamOverflow:
                yield RETRY_HINT
                return
            except Exception:
                logger.warning("Live channel for %s lost; polling instead", search_id, exc_info=True)
                subscription, next_poll = None, now()
                continue
            if message is None:
                continue
            seq = message.get("seq")
            if seq is None:
                progress_due = True  # a tick: never stored, safe to drop
                continue
            if seq <= sent:
                continue
            # The next event in order is sent as it came; anything else means a gap, filled from Postgres.
            if seq == sent + 1:
                lines, sent = [_status(message)], seq
            else:
                lines = await catch_up()
            for line in lines:
                yield line
                last_frame = now()
            if message.get("type") == FINISHED_EVENT:
                next_poll = now()
            else:
                progress_due = True  # the stage in the snapshot follows the event just sent


def sse_response(frames: AsyncIterator[str]) -> StreamingResponse:
    # `no-transform` keeps a proxy that compresses (the Next server in development) from holding frames back.
    headers = {"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"}
    return StreamingResponse(frames, media_type="text/event-stream", headers=headers)


def last_event_id(header: str | None, after: int | None) -> int:
    """`after`, else `Last-Event-ID`, else the beginning."""
    if after is not None:
        return max(0, after)
    return int(header) if header and header.isdigit() else 0


class StreamSlots:
    """`PROSPEKTOR_SSE_MAX_STREAMS` per process. Single event loop, so the count needs no lock."""

    def __init__(self, maximum: int):
        self._maximum = maximum
        self.open = 0

    @asynccontextmanager
    async def hold(self) -> AsyncIterator[None]:
        if self.open >= self._maximum:
            raise ApiError(429, "rate_limited", "Too many open event streams. Poll the search instead.")
        self.open += 1
        try:
            yield
        finally:
            self.open -= 1


class RedisChannel:
    """One pub/sub connection per open stream on `pk:evt:{id}`."""

    def __init__(self, redis: Redis):
        self._redis = redis

    @asynccontextmanager
    async def __call__(self, search_id: str) -> AsyncIterator[Subscription]:
        pubsub = self._redis.pubsub()
        await pubsub.subscribe(events_channel(search_id))
        try:
            yield _RedisSubscription(pubsub)
        finally:
            await pubsub.aclose()


class _RedisSubscription:
    def __init__(self, pubsub: Any):
        self._pubsub = pubsub

    async def get(self, timeout: float) -> dict[str, Any] | None:
        message = await self._pubsub.get_message(ignore_subscribe_messages=True, timeout=timeout)
        if message is None:
            return None
        try:
            payload = json.loads(message["data"])
        except (TypeError, ValueError):
            return None
        return payload if isinstance(payload, dict) else None


class MemoryChannel:
    """The channel in one process, with the workers' `Progress.publish` signature. For tests."""

    def __init__(self, buffer: int = StreamTimings.buffer):
        self._buffer = buffer
        self._subscribers: dict[str, list[_MemorySubscription]] = {}

    async def publish(self, search_id: str, payload: dict[str, Any]) -> None:
        for subscriber in self._subscribers.get(search_id, []):
            subscriber.offer(payload)

    def listeners(self, search_id: str) -> int:
        return len(self._subscribers.get(search_id, []))

    @asynccontextmanager
    async def __call__(self, search_id: str) -> AsyncIterator[Subscription]:
        subscription = _MemorySubscription(self._buffer)
        self._subscribers.setdefault(search_id, []).append(subscription)
        try:
            yield subscription
        finally:
            self._subscribers[search_id].remove(subscription)


class _MemorySubscription:
    def __init__(self, buffer: int):
        self._queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=buffer)
        self._overflowed = False

    def offer(self, payload: dict[str, Any]) -> None:
        try:
            self._queue.put_nowait(payload)
        except asyncio.QueueFull:
            self._overflowed = True

    async def get(self, timeout: float) -> dict[str, Any] | None:
        if self._overflowed:
            raise StreamOverflow
        try:
            return await asyncio.wait_for(self._queue.get(), timeout)
        except TimeoutError:
            return None


Sessions = async_sessionmaker[AsyncSession]
Load = Callable[[], Awaitable[dict[str, Any] | None]]
_EVENTS = models.SearchEvent.__table__
_STATUS = text("SELECT status FROM searches WHERE id = :search_id AND org_id = :org_id")


async def _nothing() -> None:
    return None


async def _always() -> bool:
    return True


class PgSearchFeed:
    """`search_events` and the search's status for one org. The searches router supplies the shapes it owns.

    `final` returns the full `Search` body once the search has ended; `progress` the progress object;
    `allowed` re-validates the principal. Without them the feed ends with `{id, status}`.
    """

    def __init__(
        self,
        sessions: Sessions,
        org_id: str,
        search_id: str,
        *,
        final: Load | None = None,
        progress: Load = _nothing,
        allowed: Callable[[], Awaitable[bool]] = _always,
    ):
        self._sessions = sessions
        self._org_id = org_id
        self._search_id = search_id
        self._final = final
        self._progress = progress
        self._allowed = allowed

    async def events_after(self, seq: int) -> list[dict[str, Any]]:
        query = (
            select(_EVENTS)
            .where(_EVENTS.c.search_id == self._search_id, _EVENTS.c.org_id == self._org_id, _EVENTS.c.seq > seq)
            .order_by(_EVENTS.c.seq)
        )
        async with self._sessions() as session, session.begin():
            await set_org(session, self._org_id)
            rows = (await session.execute(query)).all()
        return [
            {
                "seq": row.seq,
                "type": row.type,
                "stage": row.stage,
                "at": row.at.isoformat(),
                "data": row.data,
                "message": row.message,
            }
            for row in rows
        ]

    async def status(self) -> str | None:
        """None when the search is not in this org (or was deleted)."""
        async with self._sessions() as session, session.begin():
            await set_org(session, self._org_id)
            return (
                await session.execute(_STATUS, {"search_id": self._search_id, "org_id": self._org_id})
            ).scalar_one_or_none()

    async def progress(self) -> dict[str, Any] | None:
        return await self._progress()

    async def final(self) -> dict[str, Any] | None:
        status = await self.status()
        if status is not None and status not in TERMINAL:
            return None
        if self._final is not None and status is not None:
            return await self._final()
        return {"id": self._search_id, "status": status or "deleted"}

    async def allowed(self) -> bool:
        return await self._allowed() and await self.status() is not None
