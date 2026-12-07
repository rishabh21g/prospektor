"""Postgres implementations of what the pipeline needs, over the models in `prospektor.db`.

`task_store` is the durable task protocol and `sweeps` the scheduler's repairs of it. Neither
imports the queue library: they return the keys of the messages to send.
"""

from prospektor.storage.protocol import (
    STAGES,
    ProtocolSettings,
    StageSpec,
    TaskKey,
    TaskState,
    backoff,
    get_protocol_settings,
    queue_for,
    stage_spec,
)
from prospektor.storage.task_store import (
    Admission,
    Cancelled,
    Claim,
    Completion,
    Failure,
    Inserted,
    NewTask,
    cancel_open_tasks,
    claim,
    complete,
    fail,
    heartbeat,
    insert_tasks,
    maybe_finalize,
    next_queued_plan,
    pump,
    pump_windows,
    release,
    start_search,
)

__all__ = [
    "STAGES",
    "Admission",
    "Cancelled",
    "Claim",
    "Completion",
    "Failure",
    "Inserted",
    "NewTask",
    "ProtocolSettings",
    "StageSpec",
    "TaskKey",
    "TaskState",
    "backoff",
    "cancel_open_tasks",
    "claim",
    "complete",
    "fail",
    "get_protocol_settings",
    "heartbeat",
    "insert_tasks",
    "maybe_finalize",
    "next_queued_plan",
    "pump",
    "pump_windows",
    "queue_for",
    "release",
    "stage_spec",
    "start_search",
]
