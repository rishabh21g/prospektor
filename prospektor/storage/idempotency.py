"""`idempotency_keys`: one row per `(org_id, route, key)`, kept for 24 hours.

`begin` is the only racy step and it is one statement: of N requests with the same key, exactly one
starts. An `in_progress` row older than 5 minutes is an abandoned request and is taken over.
"""

import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from prospektor.db.engine import set_org

ABANDONED_AFTER_S = 5 * 60
KEPT_FOR_S = 24 * 3600


@dataclass(frozen=True)
class Begun:
    """What a request with an idempotency key should do next."""

    outcome: Literal["started", "replay", "mismatch", "in_progress"]
    response_code: int | None = None
    response_body: Any = None


STARTED = Begun("started")
MISMATCH = Begun("mismatch")
IN_PROGRESS = Begun("in_progress")


class IdempotencyStore(Protocol):
    async def begin(self, org_id: str, route: str, key: str, request_hash: bytes) -> Begun: ...

    async def finish(
        self, org_id: str, route: str, key: str, code: int, body: Any, session: AsyncSession | None = None
    ) -> None:
        """Store the response. With `session`, inside the caller's transaction (the search submit)."""
        ...

    async def abandon(self, org_id: str, route: str, key: str) -> None:
        """Forget a request that did not produce a storable response, so a retry runs again."""
        ...


def _decide(status: str, stored_hash: bytes, request_hash: bytes, code: int | None, body: Any) -> Begun:
    if bytes(stored_hash) != request_hash:
        return MISMATCH
    if status != "done" or code is None:
        return IN_PROGRESS
    return Begun("replay", code, body)


_BEGIN = text(f"""
INSERT INTO idempotency_keys (org_id, route, key, request_hash)
VALUES (:org_id, :route, :key, :request_hash)
ON CONFLICT (org_id, route, key) DO UPDATE
SET request_hash = EXCLUDED.request_hash, status = 'in_progress',
    response_code = NULL, response_body = NULL, created_at = now()
WHERE (idempotency_keys.status = 'in_progress'
       AND idempotency_keys.created_at < now() - interval '{ABANDONED_AFTER_S} seconds')
   OR idempotency_keys.created_at < now() - interval '{KEPT_FOR_S} seconds'
RETURNING 1
""")

_READ = text("""
SELECT status, request_hash, response_code, response_body FROM idempotency_keys
WHERE org_id = :org_id AND route = :route AND key = :key
""")

_FINISH = text("""
UPDATE idempotency_keys
SET status = 'done', response_code = :code, response_body = CAST(:body AS jsonb)
WHERE org_id = :org_id AND route = :route AND key = :key
""")

_ABANDON = text("""
DELETE FROM idempotency_keys
WHERE org_id = :org_id AND route = :route AND key = :key AND status = 'in_progress'
""")


class PgIdempotencyStore:
    """Each call is its own short transaction on its own session, scoped to the org for row-level security."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession], dumps: Callable[[Any], str] = json.dumps):
        self._sessions = sessions
        self._dumps = dumps

    async def begin(self, org_id: str, route: str, key: str, request_hash: bytes) -> Begun:
        row = {"org_id": org_id, "route": route, "key": key}
        async with self._sessions() as session, session.begin():
            await set_org(session, org_id)
            if (await session.execute(_BEGIN, row | {"request_hash": request_hash})).first():
                return STARTED
            stored = (await session.execute(_READ, row)).first()
        if stored is None:
            # Deleted between the two statements (an abandon or the daily clean-up): the retry will start.
            return IN_PROGRESS
        return _decide(stored.status, stored.request_hash, request_hash, stored.response_code, stored.response_body)

    async def finish(
        self, org_id: str, route: str, key: str, code: int, body: Any, session: AsyncSession | None = None
    ) -> None:
        values = {"org_id": org_id, "route": route, "key": key, "code": code, "body": self._dumps(body)}
        if session is not None:
            await session.execute(_FINISH, values)
            return
        async with self._sessions() as own, own.begin():
            await set_org(own, org_id)
            await own.execute(_FINISH, values)

    async def abandon(self, org_id: str, route: str, key: str) -> None:
        async with self._sessions() as session, session.begin():
            await set_org(session, org_id)
            await session.execute(_ABANDON, {"org_id": org_id, "route": route, "key": key})


class MemoryIdempotencyStore:
    """The same contract in one process. No method awaits, so each is atomic on one event loop."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._rows: dict[tuple[str, str, str], dict[str, Any]] = {}

    async def begin(self, org_id: str, route: str, key: str, request_hash: bytes) -> Begun:
        now = self._clock()
        row = self._rows.get((org_id, route, key))
        if row is not None and not self._stale(row, now):
            return _decide(row["status"], row["hash"], request_hash, row["code"], row["body"])
        self._rows[(org_id, route, key)] = {
            "hash": request_hash,
            "status": "in_progress",
            "code": None,
            "body": None,
            "at": now,
        }
        return STARTED

    async def finish(
        self, org_id: str, route: str, key: str, code: int, body: Any, session: AsyncSession | None = None
    ) -> None:
        row = self._rows.get((org_id, route, key))
        if row is not None:
            row.update(status="done", code=code, body=body)

    async def abandon(self, org_id: str, route: str, key: str) -> None:
        row = self._rows.get((org_id, route, key))
        if row is not None and row["status"] == "in_progress":
            del self._rows[(org_id, route, key)]

    def _stale(self, row: dict[str, Any], now: float) -> bool:
        age = now - row["at"]
        return age > KEPT_FOR_S or (row["status"] == "in_progress" and age > ABANDONED_AFTER_S)
