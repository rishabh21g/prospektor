"""Scratch over a small key-value store with expiry: Redis in the workers, memory in tests."""

import json
import time
import zlib
from collections.abc import Callable
from typing import Protocol

PLACES_TTL_SECONDS = 6 * 3600


class KeyValue(Protocol):
    async def get(self, key: str, *, ttl: int | None = None) -> bytes | None:
        """The value, or None when missing or expired. ttl, when given, restarts the key's expiry."""
        ...

    async def set(self, key: str, value: bytes, ttl: int) -> None: ...


class MemoryKeyValue:
    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._values: dict[str, tuple[bytes, float]] = {}

    async def get(self, key: str, *, ttl: int | None = None) -> bytes | None:
        value, expires = self._values.get(key, (None, 0.0))
        if value is None or expires <= self._clock():
            self._values.pop(key, None)
            return None
        if ttl is not None:
            self._values[key] = (value, self._clock() + ttl)
        return value

    async def set(self, key: str, value: bytes, ttl: int) -> None:
        self._values[key] = (value, self._clock() + ttl)


def places_key(search_id: str) -> str:
    return f"pk:srch:{search_id}:places"


class KvScratch:
    """The place-to-postcode map of a search area: zlib-compressed JSON, 6 hours, refreshed on read."""

    def __init__(self, store: KeyValue, ttl: int = PLACES_TTL_SECONDS):
        self._store = store
        self._ttl = ttl

    async def save_postcodes(self, search_id: str, places: dict[str, set[str]]) -> None:
        body = json.dumps({place: sorted(postcodes) for place, postcodes in places.items()})
        await self._store.set(places_key(search_id), zlib.compress(body.encode()), self._ttl)

    async def postcodes(self, search_id: str) -> dict[str, set[str]]:
        stored = await self._store.get(places_key(search_id), ttl=self._ttl)
        if stored is None:
            return {}
        return {place: set(postcodes) for place, postcodes in json.loads(zlib.decompress(stored)).items()}
