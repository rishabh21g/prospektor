"""Enqueue after the commit: the row a message names must be visible when a worker reads it.

A route adds its message with `send_after_commit`; it is sent once the response is on its way, by
which time the request's transaction has committed. A send that fails is logged: the row stays as
it was written and the scheduler re-sends it (`resend_exports` for an export).
"""

import logging
from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import BackgroundTasks, Depends, Request

from prospektor import tasks
from prospektor.tasks import Message

logger = logging.getLogger(__name__)

Enqueue = Callable[[str, str, Message], Awaitable[None]]
Send = Callable[[str, str, Message], None]


async def _send(enqueue: Enqueue, queue: str, task_name: str, message: Message) -> None:
    try:
        await enqueue(queue, task_name, message)
    except Exception:
        logger.error("could not enqueue %s on %s; the scheduler re-sends it", task_name, queue, exc_info=True)


def send_after_commit(request: Request, background: BackgroundTasks) -> Send:
    # Tests put a recording fake on `app.state.enqueue`.
    enqueue: Enqueue = getattr(request.app.state, "enqueue", tasks.enqueue)

    def send(queue: str, task_name: str, message: Message) -> None:
        background.add_task(_send, enqueue, queue, task_name, message)

    return send


SendAfterCommit = Annotated[Send, Depends(send_after_commit)]
