import asyncio
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from prospektor import tasks
from prospektor.tasks import brokers, registry, worker

MESSAGE = tasks.TaskMessage(org_id="org_1", search_id="srch_1", lead_id="lead_1", stage="crawl")


def lead(n: int) -> tasks.TaskMessage:
    return MESSAGE.model_copy(update={"lead_id": f"lead_{n}"})


@pytest.fixture(autouse=True)
def in_memory():
    registry.clear()
    tasks.use_in_memory()
    yield
    registry.clear()
    tasks.use_redis()


@pytest.fixture
def received() -> list[tasks.Message]:
    seen: list[tasks.Message] = []

    @tasks.task("crawl.lead")
    async def crawl_lead(message: tasks.TaskMessage) -> None:
        seen.append(message)

    return seen


def test_enqueue_hands_the_ids_to_the_handler(received):
    asyncio.run(tasks.enqueue("crawl", "crawl.lead", MESSAGE))

    assert received == [MESSAGE]
    assert isinstance(received[0], tasks.TaskMessage)


def test_a_search_level_message_has_an_empty_lead_id():
    message = tasks.TaskMessage(org_id="org_1", search_id="srch_1", stage="plan")

    assert message.lead_id == ""


def test_a_message_carries_ids_only():
    with pytest.raises(ValueError):
        tasks.TaskMessage(org_id="org_1", search_id="srch_1", stage="crawl", url="https://a.example")


def test_a_handler_gets_its_declared_message_type():
    seen = []

    @tasks.task("export.build", message_type=tasks.ExportMessage)
    async def build(message: tasks.ExportMessage) -> None:
        seen.append(message)

    export = tasks.ExportMessage(org_id="org_1", export_id="exp_1")
    asyncio.run(tasks.enqueue("sync", "export.build", export))

    assert seen == [export]


def test_unknown_queue_is_rejected(received):
    with pytest.raises(tasks.UnknownQueueError):
        asyncio.run(tasks.enqueue("emails", "crawl.lead", MESSAGE))
    with pytest.raises(tasks.UnknownQueueError):
        tasks.task("mail.send", queue="emails")


def test_a_known_task_on_the_wrong_queue_is_rejected(received):
    with pytest.raises(ValueError, match="belongs on queue 'crawl'"):
        asyncio.run(tasks.enqueue("search", "crawl.lead", MESSAGE))
    assert received == []


def test_a_name_outside_the_table_needs_a_queue():
    with pytest.raises(ValueError, match="pass queue="):
        tasks.task("sync.push")


def test_a_name_cannot_be_registered_twice(received):
    with pytest.raises(ValueError, match="already registered"):

        @tasks.task("crawl.lead")
        async def other(message: tasks.TaskMessage) -> None: ...


def test_in_memory_a_task_without_a_handler_is_an_error():
    with pytest.raises(tasks.UnknownTaskError):
        asyncio.run(tasks.enqueue("search", "search.run", MESSAGE))


def test_a_failing_handler_does_not_fail_the_sender():
    @tasks.task("lead.merge")
    async def merge(message: tasks.TaskMessage) -> None:
        raise RuntimeError("boom")

    asyncio.run(tasks.enqueue("search", "lead.merge", MESSAGE))


def test_a_delayed_message_waits_until_it_is_due(received):
    async def scenario() -> tuple[int, int, int]:
        await tasks.enqueue("crawl", "crawl.lead", MESSAGE, delay=5)
        early = await tasks.promote_due("crawl")
        held = len(received)
        due = await tasks.promote_due("crawl", now=time.time() + 6)
        again = await tasks.promote_due("crawl", now=time.time() + 6)
        return early + held, due, again

    assert asyncio.run(scenario()) == (0, 1, 0)
    assert received == [MESSAGE]


def test_concurrent_promotion_sends_each_delayed_message_once(received):
    async def scenario() -> list[int]:
        await tasks.enqueue_many("crawl", "crawl.lead", [lead(n) for n in range(50)], delay=1)
        later = time.time() + 2
        return await asyncio.gather(*(tasks.promote_due("crawl", now=later) for _ in range(8)))

    assert sum(asyncio.run(scenario())) == 50
    assert sorted(m.lead_id for m in received) == sorted(f"lead_{n}" for n in range(50))


def test_a_batch_is_sent_concurrently():
    running = peak = 0
    done: list[str] = []

    @tasks.task("crawl.lead")
    async def crawl_lead(message: tasks.TaskMessage) -> None:
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0.01)
        running -= 1
        done.append(message.lead_id)

    asyncio.run(tasks.enqueue_many("crawl", "crawl.lead", [lead(n) for n in range(100)]))

    assert len(done) == 100
    assert 1 < peak <= brokers._MEMORY_SEND_LIMIT


def test_an_empty_batch_sends_nothing(received):
    asyncio.run(tasks.enqueue_many("crawl", "crawl.lead", []))

    assert received == []


def test_first_use_from_many_threads_builds_one_broker():
    with ThreadPoolExecutor(16) as pool:
        built = list(pool.map(lambda _: brokers.broker_for("crawl"), range(64)))

    assert len({id(broker) for broker in built}) == 1


def test_redis_brokers_take_their_settings_from_the_queue_table(monkeypatch):
    monkeypatch.setenv("PROSPEKTOR_REDIS_URL", "redis://redis.invalid:6379/0")
    tasks.use_redis()

    for name, spec in tasks.QUEUES.items():
        broker = brokers.build_broker(name, read_ahead=7)
        assert broker.queue_name == f"pk:queue:{name}"
        assert broker.consumer_id == "0"  # messages sent before any worker are delivered
        assert broker.maxlen == spec.maxlen
        assert broker.idle_timeout == spec.idle_timeout_s * 1000
        assert broker.count == 7
    assert tasks.QUEUES["crawl"].idle_timeout_s == 300
    assert tasks.QUEUES["scheduled"].idle_timeout_s == 7200
    assert tasks.QUEUES["enrich"].maxlen == 500_000


def test_redis_mode_needs_the_url(monkeypatch):
    monkeypatch.delenv("PROSPEKTOR_REDIS_URL", raising=False)
    tasks.use_redis()

    with pytest.raises(tasks.TasksNotConfiguredError):
        brokers.broker_for("crawl")


def test_worker_concurrency_comes_from_the_documented_variables(monkeypatch):
    monkeypatch.delenv("PROSPEKTOR_CRAWL_CONCURRENCY", raising=False)
    monkeypatch.setenv("PROSPEKTOR_WORKER_CONCURRENCY", "5")
    monkeypatch.setenv("PROSPEKTOR_SYNC_CONCURRENCY", "3")

    assert worker.concurrency_for("crawl") == 20
    assert worker.concurrency_for("search") == 5
    assert worker.concurrency_for("enrich") == 5
    assert worker.concurrency_for("sync") == 3
    with pytest.raises(tasks.UnknownQueueError):
        worker.concurrency_for("emails")


def test_worker_rejects_an_unknown_queue_before_starting():
    with pytest.raises(tasks.UnknownQueueError):
        worker.main(["--queues", "search,emails"])
