"""The scheduler: dispatch, the clock under its leader lock, the job lock, and the jobs
against a real Postgres. The Postgres tests skip without a database."""

import asyncio
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from test_task_store import (  # noqa: F401  (`sessions` is the fixture)
    Sessions,
    add,
    claimed,
    expire_lease,
    make_org,
    make_search,
    running_search_with,
    search_row,
    sessions,
    sql,
    states,
    task,
)

from prospektor import tasks
from prospektor.storage.protocol import TaskKey, UnknownStageError
from prospektor.storage.redis import MemoryCoordination, cancel_key, heartbeat_key
from prospektor.storage.task_store import NewTask
from prospektor.tasks import brokers, registry
from prospektor.workers import scheduler
from prospektor.workers.dispatch import gather_bounded, send_keys, task_name_for
from prospektor.workers.scheduler_clock import LEADER_KEY, LEADER_TTL_S, REFIRE_S, Clock
from prospektor.workers.scheduler_jobs import (
    JOB_QUEUE,
    JOB_TASK,
    Counts,
    Job,
    JobContext,
    JobMessage,
    build_jobs,
    create_partitions,
    job_lock_key,
    last_run_key,
    reconcile,
    run_job,
)


class FakeTime:
    def __init__(self, at: float = 1_000_000.0):
        self.at = at

    def now(self) -> float:
        return self.at

    def advance(self, seconds: float) -> None:
        self.at += seconds


@pytest.fixture(autouse=True)
def in_memory() -> Iterator[None]:
    registry.clear()
    tasks.use_in_memory()
    tasks.task(JOB_TASK, queue=JOB_QUEUE, message_type=JobMessage)(scheduler.run_scheduled_job)
    yield
    scheduler.use_context(None)
    registry.clear()
    tasks.use_redis()


@pytest.fixture
def clock_time() -> FakeTime:
    return FakeTime()


@pytest.fixture
def store(clock_time: FakeTime) -> MemoryCoordination:
    return MemoryCoordination(clock_time.now)


def key(stage: str, lead_id: str = "", delay: timedelta | None = None, search_id: str = "srch_1") -> TaskKey:
    queue = {"crawl": "crawl", "browser": "browser", "enrich": "enrich", "score": "enrich", "opener": "enrich"}
    kind = stage.split(":", 1)[0]
    return TaskKey(
        search_id=search_id, lead_id=lead_id, stage=stage, org_id="org_1", queue=queue.get(kind, "search"), delay=delay
    )


Sent = list[tuple[str, str, list[tasks.TaskMessage], float | None]]


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> Sent:
    """Every bulk send as (queue, task name, messages, delay), in place of the broker."""
    calls: Sent = []

    async def record(queue: str, name: str, messages: Any, delay: float | None = None) -> None:
        calls.append((queue, name, list(messages), delay))

    monkeypatch.setattr(tasks, "enqueue_many", record)
    return calls


def counting_job(name: str = "tidy", interval_s: float = 30, max_run_s: float = 60) -> tuple[Job, list[float]]:
    runs: list[float] = []

    async def run(ctx: JobContext) -> Counts:
        runs.append(ctx.now())
        return {"runs": len(runs)}

    return Job(name, interval_s, max_run_s, run), runs


def recording_fire() -> tuple[list[str], Any]:
    fired: list[str] = []

    async def fire(name: str) -> None:
        fired.append(name)

    return fired, fire


def test_every_stage_has_the_task_name_of_orchestration_section_4() -> None:
    names = {
        "plan": "search.run",
        "resolve": "search.stage",
        "discover:google_places:3": "search.stage",
        "resolve_live": "search.stage",
        "finalize": "search.stage",
        "merge": "lead.merge",
        "merge:alt": "lead.merge",
        "crawl": "crawl.lead",
        "crawl:alt": "crawl.lead",
        "browser": "crawl.browser",
        "enrich": "lead.enrich",
        "score": "lead.score",
        "opener": "lead.opener",
    }
    assert {stage: task_name_for(stage) for stage in names} == names
    # Every name sits on the queue the stage table gives the stage.
    assert all(tasks.TASK_QUEUES[name] == key(stage).queue for stage, name in names.items())
    with pytest.raises(UnknownStageError):
        task_name_for("teleport")


@pytest.mark.asyncio
async def test_send_keys_sends_one_batch_per_queue_task_name_and_delay(sent: Sent) -> None:
    wait = timedelta(seconds=4)
    keys = [
        key("crawl", "lead_1"),
        key("crawl", "lead_2"),
        key("crawl", "lead_1"),  # the same key twice is one message
        key("crawl", "lead_3", delay=wait),
        key("merge", "lead_1"),
        key("finalize"),
        key("resolve"),
        key("plan"),
        key("enrich", "lead_1"),
    ]

    await send_keys(keys)

    batches = {(queue, name, delay): [(m.lead_id, m.stage) for m in messages] for queue, name, messages, delay in sent}
    assert len(sent) == len(batches) == 6
    assert batches == {
        ("crawl", "crawl.lead", None): [("lead_1", "crawl"), ("lead_2", "crawl")],
        ("crawl", "crawl.lead", 4.0): [("lead_3", "crawl")],
        ("search", "lead.merge", None): [("lead_1", "merge")],
        ("search", "search.stage", None): [("", "finalize"), ("", "resolve")],
        ("search", "search.run", None): [("", "plan")],
        ("enrich", "lead.enrich", None): [("lead_1", "enrich")],
    }
    assert sent[0][2][0] == tasks.TaskMessage(org_id="org_1", search_id="srch_1", lead_id="lead_1", stage="crawl")


@pytest.mark.asyncio
async def test_send_keys_holds_a_delayed_key_back_until_it_is_due() -> None:
    seen: list[tasks.TaskMessage] = []

    @tasks.task("crawl.lead")
    async def crawl_lead(message: tasks.TaskMessage) -> None:
        seen.append(message)

    await send_keys([key("crawl", "now"), key("crawl", "later", delay=timedelta(seconds=30))])

    assert [m.lead_id for m in seen] == ["now"]
    assert len(brokers.held_in_memory["crawl"]) == 1
    due_at = brokers.held_in_memory["crawl"][0][0]
    assert await tasks.promote_due("crawl", now=due_at - 1) == 0
    assert await tasks.promote_due("crawl", now=due_at) == 1
    assert [m.lead_id for m in seen] == ["now", "later"]


@pytest.mark.asyncio
async def test_send_keys_sends_the_other_groups_when_one_fails() -> None:
    merged: list[str] = []

    @tasks.task("lead.merge")
    async def merge(message: tasks.TaskMessage) -> None:
        merged.append(message.lead_id)

    # Nothing handles `crawl.lead` here, which the in-memory broker reports as a failed send.
    with pytest.raises(ExceptionGroup) as failed:
        await send_keys([key("crawl", "lead_1"), key("merge", "lead_1"), key("merge", "lead_2")])

    assert merged == ["lead_1", "lead_2"]
    assert [type(error) for error in failed.value.exceptions] == [tasks.UnknownTaskError]


@pytest.mark.asyncio
async def test_gather_bounded_never_runs_more_than_its_limit_at_once() -> None:
    running = peak = 0

    async def work(n: int) -> int:
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0)
        running -= 1
        return n

    assert await gather_bounded((work(n) for n in range(50)), limit=4) == list(range(50))
    assert peak == 4


@pytest.mark.asyncio
async def test_only_the_leader_fires_when_two_schedulers_tick_together(
    store: MemoryCoordination, clock_time: FakeTime
) -> None:
    job, _ = counting_job()
    fired_a, fire_a = recording_fire()
    fired_b, fire_b = recording_fire()
    a = Clock(store, [job], fire=fire_a, instance="a", now=clock_time.now)
    b = Clock(store, [job], fire=fire_b, instance="b", now=clock_time.now)

    # Two minutes of ticks, the standby asking first: the job never succeeds, so it is due every 30 s.
    for _ in range(12):
        await asyncio.gather(b.tick(), a.tick())
        clock_time.advance(10)

    leader, standby = (fired_a, fired_b) if fired_a else (fired_b, fired_a)
    assert leader == ["tidy"] * 4 and standby == []
    assert a.is_leader != b.is_leader
    assert await store.get(LEADER_KEY) == ("a" if a.is_leader else "b")


@pytest.mark.asyncio
async def test_a_standby_takes_over_and_the_stalled_leader_does_not_fire(
    store: MemoryCoordination, clock_time: FakeTime
) -> None:
    job, _ = counting_job()
    fired_a, fire_a = recording_fire()
    fired_b, fire_b = recording_fire()
    a = Clock(store, [job], fire=fire_a, instance="a", now=clock_time.now)
    b = Clock(store, [job], fire=fire_b, instance="b", now=clock_time.now)
    assert await a.tick() == ["tidy"] and await b.tick() == []

    # `a` stops ticking for longer than the lock lives: its key expires and `b` takes it.
    clock_time.advance(LEADER_TTL_S + 1)
    assert not a.is_leader
    assert await b.tick() == ["tidy"]
    assert await a.tick() == []
    assert (fired_a, fired_b) == (["tidy"], ["tidy"])
    assert await store.get(LEADER_KEY) == "b"


@pytest.mark.asyncio
async def test_a_leader_whose_tick_was_held_up_past_the_lock_does_not_fire(
    store: MemoryCoordination, clock_time: FakeTime
) -> None:
    job, _ = counting_job()
    fired, fire = recording_fire()

    class SlowStore(MemoryCoordination):
        async def get(self, name: str) -> str | None:
            clock_time.advance(LEADER_TTL_S + 1)  # the read comes back after the lock expired
            return await super().get(name)

    clock = Clock(SlowStore(clock_time.now), [job], fire=fire, instance="a", now=clock_time.now)

    assert await clock.tick() == [] and fired == []


@pytest.mark.asyncio
async def test_resigning_frees_the_lock_but_never_a_successors(store: MemoryCoordination, clock_time: FakeTime) -> None:
    job, _ = counting_job()
    _, fire = recording_fire()
    a = Clock(store, [job], fire=fire, instance="a", now=clock_time.now)
    b = Clock(store, [job], fire=fire, instance="b", now=clock_time.now)
    await a.tick()

    await a.resign()
    assert await store.get(LEADER_KEY) is None
    await b.tick()
    await a.resign()  # `a` no longer owns the key
    assert await store.get(LEADER_KEY) == "b"


@pytest.mark.asyncio
async def test_a_job_is_due_an_interval_after_its_last_successful_run(
    store: MemoryCoordination, clock_time: FakeTime
) -> None:
    quick, _ = counting_job("quick", interval_s=30)
    daily, _ = counting_job("daily", interval_s=86_400)
    _, fire = recording_fire()
    clock = Clock(store, [quick, daily], fire=fire, instance="a", now=clock_time.now)

    assert await clock.tick() == ["quick", "daily"]
    # `quick` succeeded, `daily` did not: only `daily` is put on the queue again, a minute later.
    await store.put(last_run_key("quick"), str(clock_time.now()), 60_000_000)
    clock_time.advance(1)
    assert await clock.tick() == []
    clock_time.advance(REFIRE_S - 1)
    assert await clock.tick() == ["quick", "daily"]
    await store.put(last_run_key("quick"), str(clock_time.now()), 60_000_000)
    await store.put(last_run_key("daily"), str(clock_time.now()), 60_000_000)
    clock_time.advance(REFIRE_S)
    assert await clock.tick() == ["quick"]

    # A new leader reads the same last runs: `daily` is not run again on a failover.
    await store.put(last_run_key("quick"), str(clock_time.now()), 60_000_000)
    await clock.resign()
    successor = Clock(store, [quick, daily], fire=fire, instance="b", now=clock_time.now)
    assert await successor.tick() == []
    clock_time.advance(30)
    assert await successor.tick() == ["quick"]


@pytest.mark.asyncio
async def test_a_job_that_could_not_be_enqueued_stays_due(store: MemoryCoordination, clock_time: FakeTime) -> None:
    job, _ = counting_job()
    attempts: list[str] = []

    async def fire(name: str) -> None:
        attempts.append(name)
        if len(attempts) == 1:
            raise ConnectionError("redis is away")

    clock = Clock(store, [job], fire=fire, instance="a", now=clock_time.now)

    assert await clock.tick() == []
    clock_time.advance(1)
    assert await clock.tick() == ["tidy"]


@pytest.mark.asyncio
async def test_the_clock_pauses_without_redis_and_resumes(clock_time: FakeTime) -> None:
    job, _ = counting_job()
    fired, fire = recording_fire()

    class FlakyStore(MemoryCoordination):
        down = True

        async def renew(self, name: str, owner: str, ttl_ms: int) -> bool:
            if self.down:
                raise ConnectionError("redis is away")
            return await super().renew(name, owner, ttl_ms)

    flaky = FlakyStore(clock_time.now)
    clock = Clock(flaky, [job], fire=fire, instance="a", now=clock_time.now)
    stop = asyncio.Event()
    running = asyncio.create_task(clock.run(stop))
    await asyncio.sleep(0.01)
    assert fired == [] and not clock.is_leader

    flaky.down = False
    stop.set()
    await running
    assert await clock.tick() == ["tidy"]


@pytest.mark.asyncio
async def test_a_job_that_is_still_running_is_not_started_again(store: MemoryCoordination, clock_time: FakeTime) -> None:
    started, finish = asyncio.Event(), asyncio.Event()
    runs = 0

    async def slow(ctx: JobContext) -> Counts:
        nonlocal runs
        runs += 1
        started.set()
        await finish.wait()
        return {}

    job = Job("slow", 30, 60, slow)
    ctx = JobContext(sessions=None, store=store, now=clock_time.now)  # type: ignore[arg-type]

    first = asyncio.create_task(run_job(ctx, job))
    await started.wait()
    assert await run_job(ctx, job) is None
    finish.set()
    assert await first == {}
    assert runs == 1 and await store.get(job_lock_key("slow")) is None
    assert await store.get(last_run_key("slow")) == str(clock_time.now())

    assert await run_job(ctx, job) == {}
    assert runs == 2


@pytest.mark.asyncio
async def test_eight_deliveries_of_one_job_at_once_run_it_once(store: MemoryCoordination, clock_time: FakeTime) -> None:
    runs = 0

    async def slow(ctx: JobContext) -> Counts:
        nonlocal runs
        runs += 1
        await asyncio.sleep(0.01)
        return {}

    ctx = JobContext(sessions=None, store=store, now=clock_time.now)  # type: ignore[arg-type]

    results = await asyncio.gather(*(run_job(ctx, Job("slow", 30, 60, slow)) for _ in range(8)))

    assert runs == 1 and results.count(None) == 7


@pytest.mark.asyncio
async def test_a_job_is_cancelled_at_its_maximum_run_time_and_frees_its_lock(
    store: MemoryCoordination, clock_time: FakeTime
) -> None:
    async def hangs(ctx: JobContext) -> Counts:
        await asyncio.Event().wait()
        return {}

    ctx = JobContext(sessions=None, store=store, now=clock_time.now)  # type: ignore[arg-type]

    with pytest.raises(TimeoutError):
        await run_job(ctx, Job("hangs", 30, 0.01, hangs))

    assert await store.get(job_lock_key("hangs")) is None
    assert await store.get(last_run_key("hangs")) is None  # a failed run is not a last run


@pytest.mark.asyncio
async def test_a_job_that_must_not_refire_counts_a_failed_run_as_its_last(
    store: MemoryCoordination, clock_time: FakeTime
) -> None:
    async def fails(ctx: JobContext) -> Counts:
        raise RuntimeError("the ingest")

    ctx = JobContext(sessions=None, store=store, now=clock_time.now)  # type: ignore[arg-type]

    with pytest.raises(RuntimeError):
        await run_job(ctx, Job("ingest", 86_400, 60, fails, refire_after_failure=False))

    assert await store.get(last_run_key("ingest")) == str(clock_time.now())
    assert not build_jobs()["refresh_sources"].refire_after_failure
    assert all(job.refire_after_failure for name, job in build_jobs().items() if name != "refresh_sources")


@pytest.mark.asyncio
async def test_a_run_whose_lock_lapsed_does_not_free_the_next_runs_lock(
    store: MemoryCoordination, clock_time: FakeTime
) -> None:
    async def outlives_its_lock(ctx: JobContext) -> Counts:
        clock_time.advance(1_000)
        assert await ctx.store.acquire(job_lock_key("long"), "the next run", 60_000)
        return {}

    ctx = JobContext(sessions=None, store=store, now=clock_time.now)  # type: ignore[arg-type]

    await run_job(ctx, Job("long", 30, 60, outlives_its_lock))

    assert await store.get(job_lock_key("long")) == "the next run"


@pytest.mark.asyncio
async def test_the_clock_puts_a_due_job_on_scheduled_and_the_handler_runs_it(
    store: MemoryCoordination, clock_time: FakeTime, monkeypatch: pytest.MonkeyPatch
) -> None:
    job, runs = counting_job(scheduler.RECONCILE)
    monkeypatch.setattr(scheduler, "build_jobs", lambda: {job.name: job})
    scheduler.use_context(JobContext(sessions=None, store=store, now=clock_time.now))  # type: ignore[arg-type]
    clock = Clock(store, [job], fire=scheduler.enqueue_job, instance="a", now=clock_time.now)

    assert await clock.tick() == [scheduler.RECONCILE]
    assert runs == [clock_time.now()]
    clock_time.advance(29)
    assert await clock.tick() == []
    clock_time.advance(1)
    assert await clock.tick() == [scheduler.RECONCILE]
    assert len(runs) == 2

    # A job name this release does not know is dropped, not raised.
    await tasks.enqueue(JOB_QUEUE, JOB_TASK, JobMessage(job="retired"))


@pytest.mark.asyncio
async def test_health_needs_a_heartbeat_a_leader_and_a_recent_reconcile(
    store: MemoryCoordination, clock_time: FakeTime
) -> None:
    async def healthy() -> bool:
        return await scheduler.healthy(store, "box", clock_time.now())

    stop = asyncio.Event()
    stop.set()
    assert not await healthy()
    await scheduler.beat(store, stop, "box")  # a stopped loop writes nothing
    assert await store.get(heartbeat_key("box")) is None

    await store.put(heartbeat_key("box"), "1", 60_000)
    await store.put(LEADER_KEY, "another-box", 30_000)
    assert not await healthy()
    await store.put(last_run_key(scheduler.RECONCILE), str(clock_time.now()), 600_000)
    assert await healthy()

    clock_time.advance(25)
    await store.put(LEADER_KEY, "another-box", 30_000)
    clock_time.advance(25)
    assert await healthy()
    clock_time.advance(11)  # the heartbeat is now 61 s old
    assert not await healthy()


def test_milestone_one_jobs_and_their_periods(monkeypatch: pytest.MonkeyPatch) -> None:
    assert {name: job.interval_s for name, job in build_jobs().items()} == {
        "reconcile": 30,
        "reap": 300,
        "settle_unsettled": 300,
        "check_ledger": 86_400,
        "create_partitions": 86_400,
        "resend_exports": 300,
        "expire_exports": 86_400,
        "suppression.purge": 86_400,
        "sync_pull": 21_600,
        "org.purge": 86_400,
        "refresh_sources": 86_400,
    }
    monkeypatch.setenv("PROSPEKTOR_RECONCILE_INTERVAL_S", "10")
    assert build_jobs()["reconcile"].interval_s == 10


def context(sessions: Sessions, store: MemoryCoordination) -> JobContext:
    return JobContext(sessions=sessions, store=store)


@pytest.mark.asyncio
async def test_an_expired_lease_becomes_a_message_on_its_queue(
    sessions: Sessions, store: MemoryCoordination, sent: Sent
) -> None:
    org_id, search_id = await running_search_with(sessions, "crawl", lead_id="lead_1")
    await add(sessions, NewTask(search_id=search_id, stage="resolve", state="queued"))
    await claimed(sessions, search_id, "crawl", lead_id="lead_1")
    await claimed(sessions, search_id, "resolve")
    await expire_lease(sessions, search_id)

    counts = await run_job(context(sessions, store), build_jobs()["reconcile"])

    assert counts is not None and counts["expired_requeued"] == 2
    message = tasks.TaskMessage(org_id=org_id, search_id=search_id, lead_id="lead_1", stage="crawl")
    assert sorted(sent, key=lambda call: call[0]) == [
        ("crawl", "crawl.lead", [message], None),
        ("search", "search.stage", [message.model_copy(update={"lead_id": "", "stage": "resolve"})], None),
    ]
    assert await states(sessions, search_id) == {("lead_1", "crawl"): "queued", ("", "resolve"): "queued"}
    assert (await task(sessions, search_id, "crawl", "lead_1")).attempts == 1


@pytest.mark.asyncio
async def test_two_schedulers_reconciling_at_once_send_each_message_once(sessions: Sessions, sent: Sent) -> None:
    org_id = await make_org(sessions)
    search_id = await make_search(sessions, org_id)
    leads = [f"lead_{n:04d}" for n in range(30)]
    await add(sessions, *(NewTask(search_id=search_id, stage="merge", lead_id=lead, state="queued") for lead in leads))
    for lead in leads:
        await claimed(sessions, search_id, "merge", lead_id=lead)
    await expire_lease(sessions, search_id)

    # Each has its own Redis, so no job lock stands between them: Postgres alone must decide.
    await asyncio.gather(
        reconcile(context(sessions, MemoryCoordination())), reconcile(context(sessions, MemoryCoordination()))
    )

    resent = [m.lead_id for queue, name, messages, _ in sent for m in messages if name == "lead.merge"]
    assert sorted(resent) == leads


@pytest.mark.asyncio
async def test_reaping_a_search_past_its_deadline_flags_it_and_sends_finalize(
    sessions: Sessions, store: MemoryCoordination, sent: Sent
) -> None:
    org_id, search_id = await running_search_with(sessions, "crawl", lead_id="lead_1")
    _, cancelled_by_user = await running_search_with(sessions, "crawl", lead_id="lead_1")
    await sql(sessions, "UPDATE searches SET deadline_at = now() - interval '1 minute'")
    await store.put(cancel_key(cancelled_by_user), "discard", 60_000)

    counts = await run_job(context(sessions, store), build_jobs()["reap"])

    assert counts == {"deadline": 2, "stalled": 0, "resent": 0}
    assert await store.get(cancel_key(search_id)) == "keep"
    assert await store.get(cancel_key(cancelled_by_user)) == "discard"
    row = await search_row(sessions, search_id)
    assert (row.status, row.error_code, row.cancel_keep_results) == ("cancelling", "deadline", True)
    assert await states(sessions, search_id) == {("lead_1", "crawl"): "cancelled", ("", "finalize"): "queued"}
    [(queue, name, messages, delay)] = sent
    assert (queue, name, delay) == ("search", "search.stage", None)
    assert sorted((m.search_id, m.stage) for m in messages) == sorted(
        (found, "finalize") for found in (search_id, cancelled_by_user)
    )
    assert {m.org_id for m in messages if m.search_id == search_id} == {org_id}


@pytest.mark.asyncio
async def test_partition_upkeep_is_repeatable_and_reports_stray_rows(
    sessions: Sessions, store: MemoryCoordination
) -> None:
    ctx = context(sessions, store)

    assert await create_partitions(ctx) == {"default_partitions_with_rows": 0}
    assert await asyncio.gather(create_partitions(ctx), run_job(ctx, build_jobs()["create_partitions"])) == [
        {"default_partitions_with_rows": 0},
        {"default_partitions_with_rows": 0},
    ]
    months = await sql(sessions, "SELECT count(*) AS n FROM pg_class WHERE relname ~ '^leads_[0-9]{4}_[0-9]{2}$'")
    assert months[0].n >= 4
