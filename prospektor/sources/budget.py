"""Per-search request and spend caps for a live source."""

import threading
from decimal import Decimal

from prospektor.sources.errors import SourceBudgetExceeded

Cap = tuple[int | None, Decimal | None]


def smaller_cap(org: Cap, search: Cap) -> Cap:
    """The org's setting and the search's own budget combined: a search can lower a cap, never raise it."""

    def least(a, b):
        return b if a is None else a if b is None else min(a, b)

    return least(org[0], search[0]), least(org[1], search[1])


class Budget:
    """Counts calls and spend. `spend` raises before the call that would cross a cap is made."""

    def __init__(
        self,
        source: str,
        max_calls: int | None = None,
        max_usd: Decimal | None = None,
        *,
        calls: int = 0,
        usd: Decimal = Decimal(0),
    ):
        self.source = source
        self.max_calls = max_calls
        self.max_usd = max_usd
        # What earlier pages of the same search already spent: each page is its own task.
        self.calls = calls
        self.usd = usd
        # Pages of one search are fetched concurrently, so the check and the count are one step.
        self._lock = threading.Lock()

    @property
    def capped(self) -> bool:
        return self.max_calls is not None or self.max_usd is not None

    def spend(self, calls: int = 1, usd: Decimal = Decimal(0)) -> None:
        with self._lock:
            over_calls = self.max_calls is not None and self.calls + calls > self.max_calls
            over_usd = self.max_usd is not None and self.usd + usd > self.max_usd
            if over_calls or over_usd:
                raise SourceBudgetExceeded(
                    f"{self.source}: the search's budget is used up ({self.calls} calls, ${self.usd})"
                )
            self.calls += calls
            self.usd += usd
