"""The task protocol's vocabulary: keys, states, the stage table and the dispatch windows.

Values are the starting ones; environment variables read by the scheduler and the search
worker override them.
"""

from datetime import timedelta
from enum import StrEnum
from functools import lru_cache

from pydantic import BaseModel
from pydantic_settings import BaseSettings, SettingsConfigDict


class TaskState(StrEnum):
    PENDING = "pending"
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"
    CANCELLED = "cancelled"


OPEN_STATES = (TaskState.PENDING, TaskState.QUEUED, TaskState.RUNNING)

FINALIZE = "finalize"
PLAN = "plan"


class TaskKey(BaseModel, frozen=True):
    """What a queue message carries. `delay` is how long the sender should hold it back."""

    search_id: str
    lead_id: str = ""
    stage: str
    org_id: str
    queue: str
    delay: timedelta | None = None


class StageSpec(BaseModel, frozen=True):
    queue: str
    lease: timedelta
    timeout: timedelta | None  # None: the connector's own timeout per call
    heartbeat: bool = False
    max_attempts: int = 3

    @property
    def heartbeat_every(self) -> timedelta:
        return self.lease / 3


def _spec(queue: str, lease_s: int, timeout_s: int | None, heartbeat: bool = False) -> StageSpec:
    timeout = None if timeout_s is None else timedelta(seconds=timeout_s)
    return StageSpec(queue=queue, lease=timedelta(seconds=lease_s), timeout=timeout, heartbeat=heartbeat)


# Keyed by stage kind: `discover:<source>:<page>` is `discover`, `crawl:alt` is `crawl`.
STAGES: dict[str, StageSpec] = {
    "plan": _spec("search", 120, 60),
    "resolve": _spec("search", 300, 900, heartbeat=True),
    "resolve_live": _spec("search", 300, 900, heartbeat=True),
    "finalize": _spec("search", 300, 900, heartbeat=True),
    "discover": _spec("search", 120, None, heartbeat=True),
    "crawl": _spec("crawl", 120, 90, heartbeat=True),
    "browser": _spec("browser", 120, 180, heartbeat=True),
    "merge": _spec("search", 60, 30),
    "enrich": _spec("enrich", 180, 150, heartbeat=True),
    "score": _spec("enrich", 120, 90),
    "opener": _spec("enrich", 120, 90),
    "website": _spec("enrich", 120, 90),
}


class UnknownStageError(ValueError):
    pass


def stage_kind(stage: str) -> str:
    return stage.split(":", 1)[0]


def stage_spec(stage: str) -> StageSpec:
    try:
        return STAGES[stage_kind(stage)]
    except KeyError:
        raise UnknownStageError(f"unknown stage {stage!r}; known: {sorted(STAGES)}") from None


def queue_for(stage: str) -> str:
    return stage_spec(stage).queue


# Retry backoff by attempt, stretched by up to this share of jitter.
BACKOFF_SECONDS = (1, 4, 16)
BACKOFF_JITTER = 0.25

ADMISSION_DEFER = timedelta(seconds=15)
DEFAULT_MAX_RUNNING_SEARCHES = 3
BROWSER_ORG_WINDOW = 2
# The crawl window widens while fewer than this many crawl tasks are queued across all orgs.
CRAWL_BORROW_BELOW = 20
SWEEP_BATCH = 1000
STALL_TRIES = 3


def backoff(attempt: int, jitter: float) -> timedelta:
    """Delay before the retry that follows `attempt` (1-based); `jitter` is in [0, 1)."""
    base = BACKOFF_SECONDS[min(max(attempt, 1), len(BACKOFF_SECONDS)) - 1]
    return timedelta(seconds=base * (1 + BACKOFF_JITTER * jitter))


class ProtocolSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PROSPEKTOR_", extra="ignore")

    crawl_org_window: int = 20
    crawl_org_window_max: int = 80
    enrich_org_window: int = 40
    merge_org_window: int = 100  # the whole `search` queue, which is mostly `merge`
    orphan_queued_s: int = 120
    search_stall_minutes: int = 30
    search_max_minutes: int = 120

    def window(self, queue: str) -> int:
        """The per-org window of a queue, before any borrowing."""
        windows = {
            "crawl": self.crawl_org_window,
            "enrich": self.enrich_org_window,
            "search": self.merge_org_window,
            "browser": BROWSER_ORG_WINDOW,
        }
        return windows[queue]


@lru_cache
def get_protocol_settings() -> ProtocolSettings:
    return ProtocolSettings()
