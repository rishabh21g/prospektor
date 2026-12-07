"""`usage_counters`: daily per-org counts for the usage page. Not the billing record."""

from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert

from prospektor.core.credits.costs import Line
from prospektor.db import models

COUNTERS = models.UsageCounter.__table__

# Settlement metric -> the counter it adds to.
_SETTLED_AS = {
    "lead": "leads",
    "scored_lead": "scored_leads",
    "verified_email": "verified_emails",
    "found_email": "found_emails",
}


async def record(
    db: Any,
    org_id: str,
    counts: Mapping[str, int],
    *,
    key_owner: str = "",
    source: str = "",
    api_key_id: str = "",
    day: date | None = None,
    est_cost_usd: Decimal = Decimal(0),
) -> None:
    """Add to the day's counters in the caller's transaction. Every write is an additive upsert.

    `est_cost_usd` is what the counted calls cost their key's owner; it goes on every row written.
    """
    day = day or datetime.now(UTC).date()
    rows = [
        {"org_id": org_id, "day": day, "metric": metric, "source": source, "key_owner": key_owner,
         "api_key_id": api_key_id, "value": value, "est_cost_usd": est_cost_usd}
        for metric, value in sorted(counts.items()) if value
    ]  # fmt: skip
    if not rows:
        return
    added = insert(COUNTERS)
    await db.execute(
        added.on_conflict_do_update(
            index_elements=[column.name for column in COUNTERS.primary_key],
            set_={
                "value": COUNTERS.c.value + added.excluded.value,
                "est_cost_usd": COUNTERS.c.est_cost_usd + added.excluded.est_cost_usd,
                "updated_at": func.now(),
            },
        ),
        rows,
    )


async def record_settlement(db: Any, org_id: str, lines: Sequence[Line], spent: int) -> None:
    """What `worker-search` writes in the settle transaction: results on the platform key, and the charge."""
    await record(db, org_id, {_SETTLED_AS[line.metric]: line.units for line in lines}, key_owner="platform")
    await record(db, org_id, {"credits_spent": spent})


# Token fields of a model call (`prospektor.ai.llm.Usage`) -> their counter.
AI_METRICS = {
    "requests": "ai_requests",
    "input_tokens": "ai_input_tokens",
    "output_tokens": "ai_output_tokens",
    "cache_read_tokens": "ai_cache_read_tokens",
    "cache_write_tokens": "ai_cache_write_tokens",
}


def ai_source(task: str, provider: str | None, model: str) -> str:
    """The `source` dimension of an AI counter: which step, on which provider and model."""
    return f"{task}:{provider or 'unknown'}/{model}"


async def record_ai(
    db: Any,
    org_id: str,
    task: str,
    provider: str | None,
    model: str,
    tokens: Mapping[str, int],
    *,
    est_cost_usd: Decimal | None = None,
    api_key_id: str = "",
    day: date | None = None,
) -> None:
    """One model step's tokens on the platform key. The estimated cost goes on the `ai_requests` row only."""
    counts = {AI_METRICS[name]: value for name, value in tokens.items() if name in AI_METRICS}
    source = ai_source(task, provider, model)
    requests = {"ai_requests": counts.pop("ai_requests", 0)}
    await record(db, org_id, counts, source=source, key_owner="platform", api_key_id=api_key_id, day=day)
    await record(db, org_id, requests, source=source, key_owner="platform", api_key_id=api_key_id, day=day,
                 est_cost_usd=est_cost_usd or Decimal(0))  # fmt: skip
