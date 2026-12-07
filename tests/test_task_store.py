"""The task protocol against a real Postgres. Skips without a database."""

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import timedelta
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.pool import NullPool

from prospektor.core import ids
from prospektor.db import create_engine, create_session_factory
from prospektor.storage import task_store as store
from prospektor.storage.protocol import (
    ADMISSION_DEFER,
    ProtocolSettings,
    TaskState,
    UnknownStageError,
    backoff,
    queue_for,
    stage_spec,
)
from prospektor.storage.task_store import NewTask

Sessions = async_sessionmaker[AsyncSession]
Step = Callable[[AsyncSession], Awaitable[Any]]


@pytest_asyncio.fixture
async def sessions(pk_migrated_database_url: str) -> AsyncIterator[Sessions]:
    """Sessions on the migrated scratch database, emptied first: sweeps and the borrow rule see every org."""
    engine = create_engine(pk_migrated_database_url, poolclass=NullPool)
    async with engine.begin() as connection:
        await connection.execute(text("TRUNCATE search_tasks, search_events, searches, orgs CASCADE"))
    yield create_session_factory(engine)
    await engine.dispose()


async def tx(sessions: Sessions, step: Step) -> Any:
    """Run one step in its own committed transaction."""
    async with sessions() as session, session.begin():
        return await step(session)


async def race(sessions: Sessions, *steps: Step) -> list[Any]:
    """Run the steps at the same moment, each on its own already-open connection."""
    opened = [sessions() for _ in steps]
    try:
        await asyncio.gather(*(session.connection() for session in opened))
        start = asyncio.Event()

        async def run(session: AsyncSession, step: Step) -> Any:
            await start.wait()
            result = await step(session)
            await session.commit()
            return result

        racers = [asyncio.create_task(run(session, step)) for session, step in zip(opened, steps, strict=True)]
        start.set()
        return list(await asyncio.gather(*racers))
    finally:
        await asyncio.gather(*(session.close() for session in opened))


async def sql(sessions: Sessions, statement: str, **params: Any) -> list[Any]:
    async with sessions() as session, session.begin():
        result = await session.execute(text(statement), params)
        return list(result.all()) if result.returns_rows else []


async def make_org(sessions: Sessions, **settings: Any) -> str:
    org_id = ids.new_id("org")
    await sql(
        sessions,
        "INSERT INTO orgs (id, name, settings) VALUES (:id, 'Test org', CAST(:settings AS jsonb))",
        id=org_id,
        settings=json.dumps(settings),
    )
    return org_id


async def make_search(sessions: Sessions, org_id: str, status: str = "running") -> str:
    search_id = ids.new_id("srch")
    await sql(
        sessions,
        """
        INSERT INTO searches (id, org_id, origin, status, params, category_query, region_query, sources)
        VALUES (:id, :org_id, 'api', :status, '{}', 'dentists', 'Leeds', '{overture}')
        """,
        id=search_id,
        org_id=org_id,
        status=status,
    )
    return search_id


async def add(sessions: Sessions, *tasks: NewTask) -> store.Inserted:
    return await tx(sessions, lambda s: store.insert_tasks(s, tasks))


async def task(sessions: Sessions, search_id: str, stage: str, lead_id: str = "") -> Any:
    rows = await sql(
        sessions,
        "SELECT * FROM search_tasks WHERE search_id = :s AND lead_id = :l AND stage = :t",
        s=search_id,
        l=lead_id,
        t=stage,
    )
    return rows[0] if rows else None


async def states(sessions: Sessions, search_id: str) -> dict[tuple[str, str], str]:
    rows = await sql(sessions, "SELECT lead_id, stage, state FROM search_tasks WHERE search_id = :s", s=search_id)
    return {(row.lead_id, row.stage): row.state for row in rows}


async def search_row(sessions: Sessions, search_id: str) -> Any:
    return (await sql(sessions, "SELECT * FROM searches WHERE id = :s", s=search_id))[0]


async def expire_lease(sessions: Sessions, search_id: str) -> None:
    await sql(
        sessions,
        "UPDATE search_tasks SET lease_expires_at = now() - interval '1 second' WHERE search_id = :s AND state = 'running'",
        s=search_id,
    )


async def make_due(sessions: Sessions, search_id: str) -> None:
    await sql(sessions, "UPDATE search_tasks SET not_before = now() WHERE search_id = :s", s=search_id)


async def claimed(sessions: Sessions, search_id: str, stage: str, worker: str = "w1", lead_id: str = "") -> Any:
    return await tx(sessions, lambda s: store.claim(s, search_id=search_id, stage=stage, lead_id=lead_id, worker=worker))


async def running_search_with(sessions: Sessions, *stages: str, lead_id: str = "") -> tuple[str, str]:
    org_id = await make_org(sessions)
    search_id = await make_search(sessions, org_id)
    await add(sessions, *(NewTask(search_id=search_id, stage=stage, lead_id=lead_id, state="queued") for stage in stages))
    return org_id, search_id


def test_stage_table_covers_page_and_alt_stages() -> None:
    assert queue_for("discover:google_places:3") == "search"
    assert queue_for("crawl:alt") == "crawl"
    assert queue_for("merge:alt") == "search"
    assert queue_for("browser") == "browser"
    assert stage_spec("resolve").lease == timedelta(seconds=300)
    assert stage_spec("enrich").heartbeat_every == timedelta(seconds=60)
    assert stage_spec("discover:x:0").timeout is None
    with pytest.raises(UnknownStageError):
        stage_spec("teleport")


def test_backoff_is_one_four_sixteen_seconds_plus_jitter() -> None:
    assert [backoff(attempt, 0).total_seconds() for attempt in (1, 2, 3, 9)] == [1, 4, 16, 16]
    assert backoff(2, 0.999).total_seconds() == pytest.approx(5, abs=0.01)


def test_windows_come_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PROSPEKTOR_CRAWL_ORG_WINDOW", "5")
    monkeypatch.setenv("PROSPEKTOR_ORPHAN_QUEUED_S", "30")
    settings = ProtocolSettings()
    assert (settings.window("crawl"), settings.window("enrich"), settings.window("search")) == (5, 40, 100)
    assert (settings.window("browser"), settings.orphan_queued_s, settings.crawl_org_window_max) == (2, 30, 80)


@pytest.mark.asyncio
async def test_insert_tasks_sets_queue_and_state_and_ignores_an_existing_key(sessions: Sessions) -> None:
    org_id = await make_org(sessions)
    search_id = await make_search(sessions, org_id, status="queued")
    tasks = [NewTask(search_id=search_id, stage="plan"), NewTask(search_id=search_id, stage="crawl", lead_id="lead_1")]

    created = await add(sessions, *tasks)
    assert [(key.stage, key.queue, key.org_id) for key in created.queued] == [("plan", "search", org_id)]
    assert [(key.stage, key.queue, key.lead_id) for key in created.pending] == [("crawl", "crawl", "lead_1")]
    assert (await task(sessions, search_id, "plan")).queued_at is not None

    assert await add(sessions, *tasks) == store.Inserted()
    assert len(await states(sessions, search_id)) == 2


@pytest.mark.asyncio
async def test_only_one_of_many_racing_workers_claims_a_task(sessions: Sessions) -> None:
    _, search_id = await running_search_with(sessions, "resolve")

    def racer(worker: str) -> Step:
        return lambda s: store.claim(s, search_id=search_id, stage="resolve", worker=worker)

    claims = await race(sessions, *(racer(f"w{n}") for n in range(8)))

    winners = [held for held in claims if held is not None]
    assert len(winners) == 1
    row = await task(sessions, search_id, "resolve")
    assert (row.state, row.attempts, row.lease_owner) == ("running", 1, winners[0].worker)


@pytest.mark.asyncio
async def test_a_duplicate_or_stale_message_changes_nothing(sessions: Sessions) -> None:
    _, search_id = await running_search_with(sessions, "resolve")
    held = await claimed(sessions, search_id, "resolve")
    assert await claimed(sessions, search_id, "resolve", "w2") is None  # held by a live lease

    assert (await tx(sessions, lambda s: store.complete(s, held, result={"leads": 3}))).won
    done = await task(sessions, search_id, "resolve")
    assert await claimed(sessions, search_id, "resolve", "w2") is None  # already done
    assert await task(sessions, search_id, "resolve") == done
    assert (done.state, done.attempts, done.result) == ("succeeded", 1, {"leads": 3})
    assert await claimed(sessions, search_id, "merge", lead_id="lead_missing") is None  # no such row


@pytest.mark.asyncio
async def test_a_worker_whose_lease_was_taken_over_cannot_complete_and_its_writes_roll_back(sessions: Sessions) -> None:
    _, search_id = await running_search_with(sessions, "resolve")
    first = await claimed(sessions, search_id, "resolve", "w1")
    await expire_lease(sessions, search_id)
    second = await claimed(sessions, search_id, "resolve", "w2")
    assert (first.attempts, second.attempts) == (1, 2)
    successor = NewTask(search_id=search_id, stage="crawl", lead_id="lead_1")

    async with sessions() as session:
        await session.execute(text("UPDATE searches SET region_name = 'stale' WHERE id = :s"), {"s": search_id})
        outcome = await store.complete(session, first, successors=[successor])
        assert not outcome.won
        await session.rollback()

    assert (await search_row(sessions, search_id)).region_name is None
    assert await task(sessions, search_id, "crawl", "lead_1") is None
    assert not await tx(sessions, lambda s: store.heartbeat(s, first))

    won = await tx(sessions, lambda s: store.complete(s, second, successors=[successor]))
    assert won.won and [key.lead_id for key in won.pending] == ["lead_1"]


@pytest.mark.asyncio
async def test_heartbeat_extends_the_lease_of_its_holder_only(sessions: Sessions) -> None:
    _, search_id = await running_search_with(sessions, "enrich", lead_id="lead_1")
    held = await claimed(sessions, search_id, "enrich", lead_id="lead_1")

    assert await tx(sessions, lambda s: store.heartbeat(s, held, timedelta(minutes=30)))
    row = await task(sessions, search_id, "enrich", "lead_1")
    assert row.lease_expires_at - held.lease_expires_at > timedelta(minutes=20)

    impostor = held.model_copy(update={"worker": "someone-else"})
    assert not await tx(sessions, lambda s: store.heartbeat(s, impostor))


@pytest.mark.asyncio
async def test_complete_creates_each_successor_once(sessions: Sessions) -> None:
    _, search_id = await running_search_with(sessions, "plan", "crawl")
    plan = await claimed(sessions, search_id, "plan")
    crawl = await claimed(sessions, search_id, "crawl")
    resolve = NewTask(search_id=search_id, stage="resolve")

    first = await tx(sessions, lambda s: store.complete(s, plan, successors=[resolve]))
    again = await tx(sessions, lambda s: store.complete(s, crawl, successors=[resolve]))

    assert [key.stage for key in first.queued] == ["resolve"]
    assert again.won and again.queued == []
    assert (await task(sessions, search_id, "resolve")).state == "queued"


@pytest.mark.asyncio
async def test_fail_backs_off_then_fails_with_the_successors_a_failure_warrants(sessions: Sessions) -> None:
    _, search_id = await running_search_with(sessions, "crawl", lead_id="lead_1")
    merge = NewTask(search_id=search_id, stage="merge", lead_id="lead_1")

    for attempt, base in ((1, 1), (2, 4)):
        held = await claimed(sessions, search_id, "crawl", lead_id="lead_1")
        assert held.attempts == attempt
        failure = await tx(sessions, lambda s, h=held: store.fail(s, h, error_code="timeout", successors=[merge]))
        assert failure.outcome == "retry" and failure.queued == failure.pending == []
        assert base <= failure.resend.delay.total_seconds() < base * 1.25
        row = await task(sessions, search_id, "crawl", "lead_1")
        assert (row.state, row.error_code, row.lease_owner) == ("queued", "timeout", None)
        assert await claimed(sessions, search_id, "crawl", lead_id="lead_1") is None  # not due yet
        await make_due(sessions, search_id)

    last = await claimed(sessions, search_id, "crawl", lead_id="lead_1")
    failure = await tx(sessions, lambda s: store.fail(s, last, error_code="timeout", successors=[merge]))
    row = await task(sessions, search_id, "crawl", "lead_1")
    assert failure.outcome == "failed" and failure.resend is None
    assert [(key.stage, key.lead_id) for key in failure.pending] == [("merge", "lead_1")]
    assert (row.state, row.attempts, row.error_code, row.finished_at is not None) == ("failed", 3, "timeout", True)

    assert (await tx(sessions, lambda s: store.fail(s, last, error_code="timeout"))).outcome == "lost"


@pytest.mark.asyncio
async def test_a_failure_that_cannot_be_retried_fails_at_once(sessions: Sessions) -> None:
    _, search_id = await running_search_with(sessions, "plan")
    held = await claimed(sessions, search_id, "plan")
    failure = await tx(
        sessions, lambda s: store.fail(s, held, error_code="region_not_found", error_message="No such place.", retryable=False)
    )
    row = await task(sessions, search_id, "plan")
    assert failure.outcome == "failed"
    assert (row.state, row.attempts, row.error_code, row.error_message) == ("failed", 1, "region_not_found", "No such place.")


@pytest.mark.asyncio
async def test_release_on_shutdown_lets_another_worker_take_the_task_at_once(sessions: Sessions) -> None:
    _, search_id = await running_search_with(sessions, "resolve")
    held = await claimed(sessions, search_id, "resolve", "w1")

    assert await tx(sessions, lambda s: store.release(s, held)) == held.key
    taken = await claimed(sessions, search_id, "resolve", "w2")
    assert taken.attempts == 2
    assert await tx(sessions, lambda s: store.release(s, held)) is None  # no longer the holder


@pytest.mark.asyncio
async def test_release_with_a_deferral_returns_the_attempt(sessions: Sessions) -> None:
    _, search_id = await running_search_with(sessions, "finalize")
    held = await claimed(sessions, search_id, "finalize")

    resend = await tx(sessions, lambda s: store.release(s, held, defer=timedelta(seconds=5)))
    row = await task(sessions, search_id, "finalize")
    assert resend.delay == timedelta(seconds=5)
    assert (row.state, row.attempts, row.lease_owner) == ("queued", 0, None)
    assert await claimed(sessions, search_id, "finalize") is None
    await make_due(sessions, search_id)
    assert (await claimed(sessions, search_id, "finalize")).attempts == 1


async def queued_search_with_plan(sessions: Sessions, org_id: str) -> str:
    search_id = await make_search(sessions, org_id, status="queued")
    await add(sessions, NewTask(search_id=search_id, stage="plan"))
    return search_id


@pytest.mark.asyncio
async def test_claiming_plan_starts_the_search(sessions: Sessions) -> None:
    org_id = await make_org(sessions)
    search_id = await queued_search_with_plan(sessions, org_id)
    held = await claimed(sessions, search_id, "plan")

    assert (await tx(sessions, lambda s: store.start_search(s, held))).outcome == "started"
    search = await search_row(sessions, search_id)
    assert (search.status, search.stage) == ("running", "planning")
    assert search.deadline_at - search.started_at == timedelta(minutes=120)
    assert (await tx(sessions, lambda s: store.start_search(s, held))).outcome == "resumed"


@pytest.mark.asyncio
async def test_admission_defers_a_plan_over_the_limit_without_using_an_attempt(sessions: Sessions) -> None:
    org_id = await make_org(sessions, max_running_searches=1)
    await make_search(sessions, org_id, status="cancelling")
    search_id = await queued_search_with_plan(sessions, org_id)
    held = await claimed(sessions, search_id, "plan")

    admission = await tx(sessions, lambda s: store.start_search(s, held))
    row = await task(sessions, search_id, "plan")
    assert (admission.outcome, admission.resend.delay) == ("deferred", ADMISSION_DEFER)
    assert (row.state, row.attempts) == ("queued", 0)
    assert (await search_row(sessions, search_id)).status == "queued"

    # finalize's last step: the oldest queued search's plan becomes due at once.
    resend = await tx(sessions, lambda s: store.next_queued_plan(s, org_id))
    assert (resend.search_id, resend.stage) == (search_id, "plan")
    assert (await claimed(sessions, search_id, "plan")).attempts == 1


@pytest.mark.asyncio
async def test_racing_plans_never_start_more_searches_than_the_limit(sessions: Sessions) -> None:
    org_id = await make_org(sessions)
    searches = [await queued_search_with_plan(sessions, org_id) for _ in range(6)]
    claims = [await claimed(sessions, search_id, "plan", f"w{n}") for n, search_id in enumerate(searches)]

    def starter(held: store.Claim) -> Step:
        return lambda s: store.start_search(s, held)

    admissions = await race(sessions, *(starter(held) for held in claims))

    assert sorted(admission.outcome for admission in admissions) == ["deferred"] * 3 + ["started"] * 3
    running = await sql(sessions, "SELECT count(*) AS n FROM searches WHERE org_id = :o AND status = 'running'", o=org_id)
    assert running[0].n == 3


@pytest.mark.asyncio
async def test_plan_of_a_search_cancelled_before_it_started_is_stopped(sessions: Sessions) -> None:
    org_id = await make_org(sessions)
    search_id = await queued_search_with_plan(sessions, org_id)
    held = await claimed(sessions, search_id, "plan")
    await sql(sessions, "UPDATE searches SET status = 'cancelled' WHERE id = :s", s=search_id)

    assert (await tx(sessions, lambda s: store.start_search(s, held))).outcome == "stopped"
    assert (await task(sessions, search_id, "plan")).state == "cancelled"


async def pending_leads(sessions: Sessions, search_id: str, stage: str, count: int, prefix: str = "lead") -> None:
    tasks = [
        NewTask(search_id=search_id, stage=stage, lead_id=f"{prefix}_{n:04d}", release_order=n) for n in range(count)
    ]
    await add(sessions, *tasks)


@pytest.mark.asyncio
async def test_pump_fills_the_window_in_release_order_across_searches(sessions: Sessions) -> None:
    org_id = await make_org(sessions)
    first, second = await make_search(sessions, org_id), await make_search(sessions, org_id)
    await pending_leads(sessions, first, "enrich", 30)
    await pending_leads(sessions, second, "enrich", 30)

    released = await tx(sessions, lambda s: store.pump(s, org_id, "enrich"))

    # Both searches interleave: each gets its 20 lowest release orders of the 40-slot window.
    assert len(released) == 40 and {key.queue for key in released} == {"enrich"}
    for search_id in (first, second):
        assert sorted(key.lead_id for key in released if key.search_id == search_id) == [
            f"lead_{n:04d}" for n in range(20)
        ]
    assert await tx(sessions, lambda s: store.pump(s, org_id, "enrich")) == []


@pytest.mark.asyncio
async def test_racing_pumps_never_exceed_the_window(sessions: Sessions) -> None:
    org_id = await make_org(sessions)
    search_id = await make_search(sessions, org_id)
    await pending_leads(sessions, search_id, "enrich", 120)

    batches = await race(sessions, *([lambda s: store.pump(s, org_id, "enrich")] * 6))

    released = [key.lead_id for batch in batches for key in batch]
    assert len(released) == len(set(released)) == 40
    in_flight = [state for state in (await states(sessions, search_id)).values() if state == "queued"]
    assert len(in_flight) == 40


@pytest.mark.asyncio
async def test_one_out_one_in(sessions: Sessions) -> None:
    org_id = await make_org(sessions)
    search_id = await make_search(sessions, org_id)
    await pending_leads(sessions, search_id, "enrich", 41)
    await tx(sessions, lambda s: store.pump(s, org_id, "enrich"))

    held = await claimed(sessions, search_id, "enrich", lead_id="lead_0000")
    assert await tx(sessions, lambda s: store.pump(s, org_id, "enrich")) == []  # running still holds its slot
    await tx(sessions, lambda s: store.complete(s, held))

    assert [key.lead_id for key in await tx(sessions, lambda s: store.pump(s, org_id, "enrich"))] == ["lead_0040"]


@pytest.mark.asyncio
async def test_a_lone_org_borrows_idle_crawl_slots_and_gives_them_up_when_others_wait(sessions: Sessions) -> None:
    lone = await make_org(sessions)
    search_id = await make_search(sessions, lone)
    await pending_leads(sessions, search_id, "crawl", 100)
    assert len(await tx(sessions, lambda s: store.pump(s, lone, "crawl"))) == 80

    # 80 crawl tasks now wait across all orgs, so a newcomer gets the plain 20-slot window.
    newcomer = await make_org(sessions)
    other = await make_search(sessions, newcomer)
    await pending_leads(sessions, other, "crawl", 100)
    assert len(await tx(sessions, lambda s: store.pump(s, newcomer, "crawl"))) == 20
    assert await tx(sessions, lambda s: store.pump(s, lone, "crawl")) == []

    strict = ProtocolSettings(crawl_org_window_max=20)
    await sql(sessions, "DELETE FROM search_tasks WHERE state = 'queued'")
    assert len(await tx(sessions, lambda s: store.pump(s, lone, "crawl", strict))) == 20


@pytest.mark.asyncio
async def test_fan_in_waits_for_the_last_open_task(sessions: Sessions) -> None:
    _, search_id = await running_search_with(sessions, "enrich", lead_id="lead_1")
    assert await tx(sessions, lambda s: store.maybe_finalize(s, search_id)) is None

    held = await claimed(sessions, search_id, "enrich", lead_id="lead_1")
    assert await tx(sessions, lambda s: store.maybe_finalize(s, search_id)) is None
    await tx(sessions, lambda s: store.complete(s, held))

    finalize = await tx(sessions, lambda s: store.maybe_finalize(s, search_id))
    assert (finalize.stage, finalize.queue, finalize.lead_id) == ("finalize", "search", "")
    assert await tx(sessions, lambda s: store.maybe_finalize(s, search_id)) is None


@pytest.mark.asyncio
async def test_the_last_two_tasks_finishing_together_create_one_finalize(sessions: Sessions) -> None:
    org_id = await make_org(sessions)
    search_id = await make_search(sessions, org_id)
    leads = ["lead_1", "lead_2"]
    await add(sessions, *(NewTask(search_id=search_id, stage="score", lead_id=lead, state="queued") for lead in leads))
    claims = [await claimed(sessions, search_id, "score", f"w{n}", lead) for n, lead in enumerate(leads)]

    def finisher(held: store.Claim) -> Step:
        return lambda s: store.complete(s, held)

    assert all(done.won for done in await race(sessions, *(finisher(held) for held in claims)))
    created = await race(sessions, *([lambda s: store.maybe_finalize(s, search_id)] * 4))

    assert len([key for key in created if key is not None]) == 1
    assert (await states(sessions, search_id))[("", "finalize")] == "queued"


@pytest.mark.asyncio
async def test_cancel_marks_pending_and_queued_cancelled_and_inserts_finalize(sessions: Sessions) -> None:
    org_id = await make_org(sessions)
    search_id = await make_search(sessions, org_id)
    await pending_leads(sessions, search_id, "crawl", 3)
    await add(sessions, NewTask(search_id=search_id, stage="merge", lead_id="lead_m", state="queued"))
    await add(sessions, NewTask(search_id=search_id, stage="enrich", lead_id="lead_e", state="queued"))
    busy = await claimed(sessions, search_id, "enrich", lead_id="lead_e")

    # Nothing happens until api has set the search cancelling.
    assert await tx(sessions, lambda s: store.cancel_open_tasks(s, search_id)) == store.Cancelled(cancelled=0)
    await sql(sessions, "UPDATE searches SET status = 'cancelling' WHERE id = :s", s=search_id)

    outcome = await tx(sessions, lambda s: store.cancel_open_tasks(s, search_id))
    after = await states(sessions, search_id)
    assert outcome.cancelled == 4 and outcome.finalize.stage == "finalize"
    assert after.pop(("lead_e", "enrich")) == "running"
    assert after.pop(("", "finalize")) == "queued"
    assert set(after.values()) == {"cancelled"}

    # The task that was mid-flight finishes, but its successor is born cancelled.
    score = NewTask(search_id=search_id, stage="score", lead_id="lead_e")
    done = await tx(sessions, lambda s: store.complete(s, busy, successors=[score]))
    assert done.won and done.queued == done.pending == []
    assert (await task(sessions, search_id, "score", "lead_e")).state == TaskState.CANCELLED

    again = await tx(sessions, lambda s: store.cancel_open_tasks(s, search_id))
    assert again == store.Cancelled(cancelled=0)  # the queued finalize is neither cancelled nor duplicated


@pytest.mark.asyncio
async def test_a_cancel_racing_a_claim_leaves_the_task_cancelled_or_running_never_both(sessions: Sessions) -> None:
    org_id = await make_org(sessions)
    search_id = await make_search(sessions, org_id, status="cancelling")
    leads = [f"lead_{n}" for n in range(10)]
    await sql(
        sessions,
        """
        INSERT INTO search_tasks (search_id, lead_id, stage, org_id, queue, state, queued_at)
        SELECT :s, lead, 'merge', :o, 'search', 'queued', now() FROM unnest(CAST(:leads AS text[])) AS lead
        """,
        s=search_id,
        o=org_id,
        leads=leads,
    )

    def claimer(lead: str) -> Step:
        return lambda s: store.claim(s, search_id=search_id, stage="merge", lead_id=lead, worker="w1")

    cancel, *claims = await race(
        sessions, lambda s: store.cancel_open_tasks(s, search_id), *(claimer(lead) for lead in leads)
    )

    after = await states(sessions, search_id)
    won = {held.key.lead_id for held in claims if held is not None}
    assert cancel.cancelled + len(won) == len(leads)
    for lead in leads:
        assert after[(lead, "merge")] == ("running" if lead in won else "cancelled")
