"""Sending task messages. Sending needs no handler in this process: `api` enqueues by name."""

from collections.abc import Sequence

from taskiq import AsyncBroker
from taskiq.message import BrokerMessage, TaskiqMessage

from prospektor.tasks import brokers, delayed
from prospektor.tasks.messages import Message
from prospektor.tasks.queues import check_task_queue


async def enqueue(
    queue: str, task_name: str, message: Message, delay: float | None = None
) -> None:
    """Send `message` for `task_name` on `queue`, now or after `delay` seconds.

    A message is a hint: the caller has already written the task's row to Postgres.
    """
    await enqueue_many(queue, task_name, [message], delay)


async def enqueue_many(
    queue: str, task_name: str, messages: Sequence[Message], delay: float | None = None
) -> None:
    """Send a batch (a task's successors, a pump's release) as one operation."""
    check_task_queue(task_name, queue)
    broker = brokers.broker_for(queue)
    wires = [_wire(broker, task_name, message) for message in messages]
    if delay is not None and delay > 0:
        await delayed.hold(queue, wires, delay)
    else:
        await brokers.send_many(queue, wires)


def _wire(broker: AsyncBroker, task_name: str, message: Message) -> BrokerMessage:
    return broker.formatter.dumps(
        TaskiqMessage(
            task_id=broker.id_generator(),
            task_name=task_name,
            labels={},
            args=[],
            kwargs={"message": message.model_dump(mode="json")},
        )
    )
