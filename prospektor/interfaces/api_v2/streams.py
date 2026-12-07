"""How many event streams may be open: per process, and per user, key and org.

Counted in this process only. One event loop, so the counts need no lock.
"""

from collections import Counter
from collections.abc import Sequence

from fastapi import FastAPI

from prospektor.core.principal import Principal
from prospektor.interfaces.api_v2.errors import ApiError

PER_USER = 5
PER_KEY = 10
PER_ORG = 30


def too_many_streams() -> ApiError:
    return ApiError(429, "rate_limited", "Too many open event streams. Poll the search instead.")


def holders_of(principal: Principal) -> list[tuple[str, int]]:
    own = (f"key:{principal.key_id}", PER_KEY) if principal.kind == "api_key" else (f"user:{principal.user_id}", PER_USER)
    return [own, (f"org:{principal.org_id}", PER_ORG)]


class OpenStreams:
    def __init__(self, maximum: int):
        self._maximum = maximum
        self._open: Counter[str] = Counter()
        self.total = 0

    def take(self, holders: Sequence[tuple[str, int]]) -> None:
        """Count one stream against every holder, or against none: raises `429 rate_limited`."""
        if self.total >= self._maximum or any(self._open[name] >= limit for name, limit in holders):
            raise too_many_streams()
        self.total += 1
        for name, _ in holders:
            self._open[name] += 1

    def give_back(self, holders: Sequence[tuple[str, int]]) -> None:
        self.total -= 1
        for name, _ in holders:
            self._open[name] -= 1
            if self._open[name] <= 0:
                del self._open[name]


def open_streams(app: FastAPI, maximum: int) -> OpenStreams:
    streams: OpenStreams | None = getattr(app.state, "pk_open_streams", None)
    if streams is None:
        streams = app.state.pk_open_streams = OpenStreams(maximum)
    return streams
