"""An OAuth attempt between the redirect out and the callback: ten minutes, one use.

There is no `pending` connection row: the attempt lives here until the callback succeeds.
"""

import json
import secrets
import time
from typing import Any, Protocol

from pydantic import BaseModel
from redis.asyncio import Redis

TTL_S = 600


class Attempt(BaseModel):
    org_id: str
    user_id: str
    provider: str
    session_id: str
    reconnect_connection_id: str | None = None


class StateStore(Protocol):
    async def put(self, attempt: Attempt) -> str: ...
    async def take(self, state: str) -> Attempt | None: ...


def _key(state: str) -> str:
    return f"pk:oauth:state:{state}"


class RedisStateStore:
    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    async def put(self, attempt: Attempt) -> str:
        state = secrets.token_urlsafe(32)
        await self._redis.set(_key(state), attempt.model_dump_json(), ex=TTL_S)
        return state

    async def take(self, state: str) -> Attempt | None:
        """The attempt, deleted in the same step: a state answers one callback."""
        stored = await self._redis.getdel(_key(state))
        return Attempt.model_validate(json.loads(stored)) if stored else None


class MemoryStateStore:
    """For tests and a single process without Redis."""

    def __init__(self) -> None:
        self._attempts: dict[str, tuple[float, Any]] = {}

    async def put(self, attempt: Attempt) -> str:
        state = secrets.token_urlsafe(32)
        self._attempts[state] = (time.monotonic() + TTL_S, attempt)
        return state

    async def take(self, state: str) -> Attempt | None:
        expires, attempt = self._attempts.pop(state, (0.0, None))
        return attempt if attempt is not None and expires > time.monotonic() else None
