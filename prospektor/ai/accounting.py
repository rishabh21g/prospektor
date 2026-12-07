"""A model step's tokens on the org's usage counters (`usage_counters`), with its estimated cost when known."""

from datetime import date
from decimal import Decimal
from typing import Any

from prospektor.ai.llm import Usage
from prospektor.ai.prices import cost_usd
from prospektor.core.credits.usage import record_ai


def estimated_cost(model: str, used: Usage) -> Decimal | None:
    cost = cost_usd(model, used.input_tokens, used.output_tokens, used.cache_read_tokens, used.cache_write_tokens)
    return None if cost is None else Decimal(str(round(cost, 4)))


async def record_step(
    db: Any, org_id: str, task: str, provider: str | None, model: str, used: Usage, *, api_key_id: str = "", day: date | None = None
) -> None:
    """Nothing is written for a step that made no request (the heuristic, a skipped lead)."""
    if not used.requests:
        return
    await record_ai(db, org_id, task, provider, model, used.model_dump(), est_cost_usd=estimated_cost(model, used),
                    api_key_id=api_key_id, day=day)  # fmt: skip
