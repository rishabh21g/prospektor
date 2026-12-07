"""The six queues, their transport settings and the task names each carries.
"""

from pydantic import BaseModel


class QueueSpec(BaseModel, frozen=True):
    name: str
    idle_timeout_s: int  # redelivery timeout; above the longest Postgres lease on the queue
    maxlen: int  # stream length bound; acknowledged entries stay until trimmed

    @property
    def stream(self) -> str:
        return f"pk:queue:{self.name}"

    @property
    def delayed_key(self) -> str:
        return f"pk:queue:{self.name}:delayed"


QUEUES: dict[str, QueueSpec] = {
    spec.name: spec
    for spec in (
        QueueSpec(name="search", idle_timeout_s=15 * 60, maxlen=10_000),
        QueueSpec(name="crawl", idle_timeout_s=5 * 60, maxlen=500_000),
        QueueSpec(name="enrich", idle_timeout_s=10 * 60, maxlen=500_000),
        QueueSpec(name="sync", idle_timeout_s=10 * 60, maxlen=100_000),
        QueueSpec(name="scheduled", idle_timeout_s=2 * 60 * 60, maxlen=10_000),
        QueueSpec(name="browser", idle_timeout_s=5 * 60, maxlen=10_000),
    )
}

# One consumer group per stream, shared by every worker of that queue.
CONSUMER_GROUP = "pk-workers"

# Names not listed here (the integrations framework's `sync.*`, the scheduler's jobs) pass
# their queue to `task(...)` themselves.
TASK_QUEUES: dict[str, str] = {
    "search.run": "search",
    "search.stage": "search",
    "search.cancel": "search",
    "lead.merge": "search",
    "crawl.lead": "crawl",
    "crawl.site": "crawl",
    "crawl.browser": "browser",
    "lead.enrich": "enrich",
    "lead.score": "enrich",
    "lead.opener": "enrich",
    "ai.icp_from_site": "enrich",
    "export.build": "sync",
}


class UnknownQueueError(ValueError):
    pass


def queue_spec(queue: str) -> QueueSpec:
    try:
        return QUEUES[queue]
    except KeyError:
        raise UnknownQueueError(f"unknown queue {queue!r}; known: {sorted(QUEUES)}") from None


def check_task_queue(task_name: str, queue: str) -> None:
    """Reject a known task name sent to, or registered on, the wrong queue."""
    queue_spec(queue)
    expected = TASK_QUEUES.get(task_name)
    if expected is not None and expected != queue:
        raise ValueError(f"task {task_name!r} belongs on queue {expected!r}, not {queue!r}")
