"""A memo for async work: a value is computed once per key, however many callers ask at once."""

import asyncio
from collections.abc import Awaitable, Callable


class Once[K, V]:
    """Callers asking for a key that is being computed wait for that answer instead of starting
    their own. A failed or cancelled computation is not kept; the next caller in line tries again.
    """

    def __init__(self) -> None:
        self._values: dict[K, V] = {}
        self._locks: dict[K, asyncio.Lock] = {}

    async def get(self, key: K, compute: Callable[[], Awaitable[V]]) -> V:
        if key in self._values:
            return self._values[key]
        async with self._locks.setdefault(key, asyncio.Lock()):
            if key not in self._values:
                self._values[key] = await compute()
            # Later callers find the value; the ones already waiting hold the lock itself.
            self._locks.pop(key, None)
            return self._values[key]
