"""From `search_tasks` keys to queue messages: the task name of each stage, and the send.

A message is a hint. Every key sent here is already a committed row, so a send that fails is
repaired by the scheduler's orphan sweep.
"""

import asyncio
from collections import defaultdict
from collections.abc import Awaitable, Iterable, Sequence

from prospektor import tasks
from prospektor.storage.protocol import TaskKey, UnknownStageError, stage_kind

# Keyed by stage kind, as `STAGES` is.
_TASK_NAMES: dict[str, str] = {
    "plan": "search.run",
    "resolve": "search.stage",
    "discover": "search.stage",
    "resolve_live": "search.stage",
    "finalize": "search.stage",
    "merge": "lead.merge",
    "crawl": "crawl.lead",
    "browser": "crawl.browser",
    "enrich": "lead.enrich",
    "score": "lead.score",
    "opener": "lead.opener",
    "website": "lead.website",
}

# Round trips to Redis in flight at once. Retries carry their own jittered delay, so a large
# batch can be as many groups as keys.
SEND_CONCURRENCY = 16


def task_name_for(stage: str) -> str:
    try:
        return _TASK_NAMES[stage_kind(stage)]
    except KeyError:
        raise UnknownStageError(f"no task name for stage {stage!r}") from None


async def gather_bounded[T](work: Iterable[Awaitable[T]], limit: int = SEND_CONCURRENCY) -> list[T]:
    """Run everything, at most `limit` at once, and only then raise what failed."""
    slots = asyncio.Semaphore(limit)

    async def run(one: Awaitable[T]) -> T:
        async with slots:
            return await one

    results = await asyncio.gather(*(run(one) for one in work), return_exceptions=True)
    failures = [result for result in results if isinstance(result, Exception)]
    if failures:
        raise ExceptionGroup("some concurrent calls failed", failures)
    return [result for result in results if not isinstance(result, BaseException)]


async def send_keys(keys: Sequence[TaskKey]) -> None:
    """Send one message per distinct key: one bulk send per (queue, task name, delay), concurrently.

    One group failing does not stop the others; the failures are raised together afterwards.
    """
    groups: dict[tuple[str, str, float | None], list[tasks.TaskMessage]] = defaultdict(list)
    for key in dict.fromkeys(keys):
        delay = key.delay.total_seconds() if key.delay else None
        message = tasks.TaskMessage(
            org_id=key.org_id, search_id=key.search_id, lead_id=key.lead_id, stage=key.stage
        )
        groups[key.queue, task_name_for(key.stage), delay].append(message)
    await gather_bounded(
        tasks.enqueue_many(queue, name, messages, delay)
        for (queue, name, delay), messages in groups.items()
    )
