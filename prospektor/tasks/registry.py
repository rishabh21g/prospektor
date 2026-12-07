"""Task handlers by name, so no module outside `prospektor/tasks/` imports the queue library.

A handler is `async def handler(message) -> None`. The Postgres claim
is a decorator applied to the handler before it is registered; this module only maps names.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, TypeVar

from prospektor.tasks.messages import Message, TaskMessage
from prospektor.tasks.queues import TASK_QUEUES, check_task_queue

Handler = Callable[[Any], Awaitable[None]]
H = TypeVar("H", bound=Handler)


@dataclass(frozen=True)
class RegisteredTask:
    name: str
    queue: str
    message_type: type[Message]
    handler: Handler


_tasks: dict[str, RegisteredTask] = {}


class UnknownTaskError(LookupError):
    pass


def task(
    name: str, *, queue: str | None = None, message_type: type[Message] = TaskMessage
) -> Callable[[H], H]:
    """Register `handler` for `name`. `queue` is needed only for names outside `TASK_QUEUES`."""
    resolved = queue or TASK_QUEUES.get(name)
    if resolved is None:
        raise ValueError(f"task {name!r} has no known queue; pass queue=")
    check_task_queue(name, resolved)

    def register(handler: H) -> H:
        if name in _tasks and _tasks[name].handler is not handler:
            raise ValueError(f"task {name!r} is already registered")
        _tasks[name] = RegisteredTask(name, resolved, message_type, handler)
        return handler

    return register


def registered(name: str) -> RegisteredTask | None:
    return _tasks.get(name)


def tasks_on(queue: str) -> list[RegisteredTask]:
    return [entry for entry in _tasks.values() if entry.queue == queue]


def clear() -> None:
    """Forget every handler. For tests."""
    _tasks.clear()
