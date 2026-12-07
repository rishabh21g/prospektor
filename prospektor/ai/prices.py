"""What model tokens cost, where it is known. Unknown models (local ones, most third parties) have no price."""

import json
import logging
import os
from collections.abc import Mapping
from functools import lru_cache

logger = logging.getLogger(__name__)

# USD per million tokens (input, output), matched on the start of the model id. Anthropic's list prices
# (claude-api skill model table, cached 2026-11-03). Extend or override with PROSPEKTOR_AI_PRICES.
PRICES: dict[str, tuple[float, float]] = {
    "claude-haiku-4-5": (1.0, 5.0),
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-opus-5-5": (4.0, 20.0),
}
# Cache reads and writes, as a share of the input price (Anthropic's 5-minute cache).
CACHE_READ_SHARE = 0.1
CACHE_WRITE_SHARE = 1.25


@lru_cache
def price_table(overrides: str | None = None) -> dict[str, tuple[float, float]]:
    """The table with `PROSPEKTOR_AI_PRICES` ({"model-prefix": [input, output]}) on top. A bad value is ignored."""
    table = dict(PRICES)
    if overrides:
        try:
            extra: Mapping[str, list[float]] = json.loads(overrides)
            table |= {prefix: (float(pair[0]), float(pair[1])) for prefix, pair in extra.items()}
        except (ValueError, TypeError, IndexError, AttributeError):
            logger.warning("PROSPEKTOR_AI_PRICES is not {\"model\": [input, output]}; ignored")
    return table


def price_of(model: str) -> tuple[float, float] | None:
    table = price_table(os.environ.get("PROSPEKTOR_AI_PRICES"))
    # The longest matching prefix wins, so an override for a precise id beats a family's price.
    for prefix in sorted(table, key=len, reverse=True):
        if model.startswith(prefix):
            return table[prefix]
    return None


def cost_usd(
    model: str, input_tokens: int, output_tokens: int, cache_read_tokens: int = 0, cache_write_tokens: int = 0
) -> float | None:
    """None when the model has no known price."""
    price = price_of(model)
    if price is None:
        return None
    price_in, price_out = price
    cached = cache_read_tokens * CACHE_READ_SHARE + cache_write_tokens * CACHE_WRITE_SHARE
    return ((input_tokens + cached) * price_in + output_tokens * price_out) / 1_000_000
