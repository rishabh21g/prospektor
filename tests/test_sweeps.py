"""The scheduler's sweeps against a real Postgres. Skips without a database."""

from datetime import timedelta

import pytest
from test_task_store import (  # noqa: F401  (`sessions` is the fixture)
    Sessions,
    Step,
    add,
    claimed,
    expire_lease,
    make_org,
    make_search,
    pending_leads,
    race,
    running_search_with,
    search_row,
    sessions,
    sql,
    states,
    task,
    tx,
)

from prospektor.storage import sweeps
from prospektor.storage import task_store as store
from prospektor.storage.protocol import TaskKey
from prospektor.storage.task_store import NewTask


async def queued_leads(sessions: Sessions, search_id: str, stage: str, count: int) -> list[str]:
    leads = [f"lead_{n:04d}" for n in range(count)]
    await add(sessions, *(NewTask(search_id=search_id, stage=stage, lead_id=lead, state="queued") for lead in leads))
    return leads


async def age_queued(sessions: Sessions, search_id: str, seconds: int) -> None:
    await sql(
        sessions,
        "UPDATE search_tasks SET queued_at = now() - make_interval(secs => :age) WHERE search_id = :s AND state = 'queued'",
        s=search_id,
        age=seconds,
    )


@pytest.mark.asyncio
async def test_expired_lease_is_requeued_and_a_renewed_one_is_left_alone(sessions: Sessions) -> None:
    org_id = await make_org(sessions)
    dead, alive = await make_search(sessions, org_id), await make_search(sessions, org_id)
    for search_id in (dead, alive):
        await add(sessions, NewTask(search_id=search_id, stage="resolve"))
        await claimed(sessions, search_id, "resolve")
    await expire_lease(sessions, dead)

    swept = await tx(sessions, sweeps.requeue_expired_leases)

    assert [key.search_id for key in swept.requeued] == [dead] and swept.failed == []
    row = await task(sessions, dead, "resolve")
    assert (row.state, row.attempts, row.lease_owner) == ("queued", 1, None)
    assert (await task(sessions, alive, "resolve")).state == "running"
    assert (await claimed(sessions, dead, "resolve", "w2")).attempts == 2
    assert await tx(sessions, sweeps.requeue_expired_leases) == sweeps.ExpiredLeases()


@pytest.mark.asyncio
async def test_expired_lease_with_no_attempts_left_fails_with_its_successors(sessions: Sessions) -> None:
    _, search_id = await running_search_with(sessions, "crawl", lead_id="lead_1")
    await claimed(sessions, search_id, "crawl", lead_id="lead_1")
    await sql(sessions, "UPDATE search_tasks SET attempts = max_attempts WHERE search_id = :s", s=search_id)
    await expire_lease(sessions, search_id)

    def merge_after(key: TaskKey) -> list[NewTask]:
        return [NewTask(search_id=key.search_id, stage="merge", lead_id=key.lead_id)]

    swept = await tx(sessions, lambda s: sweeps.requeue_expired_leases(s, failure_successors=merge_after))

    row = await task(sessions, search_id, "crawl", "lead_1")
    assert swept.requeued == [] and [key.stage for key in swept.failed] == ["crawl"]
    assert (row.state, row.error_code, row.attempts) == ("failed", "lease_expired", 3)
    assert [(key.stage, key.lead_id) for key in swept.successors.pending] == [("merge", "lead_1")]


@pytest.mark.asyncio
async def test_a_sweep_racing_a_completion_never_resurrects_a_succeeded_task(sessions: Sessions) -> None:
    org_id = await make_org(sessions)
    search_id = await make_search(sessions, org_id)
    leads = await queued_leads(sessions, search_id, "merge", 12)
    claims = [await claimed(sessions, search_id, "merge", lead_id=lead) for lead in leads]
    await expire_lease(sessions, search_id)

    def finisher(held: store.Claim) -> Step:
        return lambda s: store.complete(s, held)

    swept, *completions = await race(sessions, sweeps.requeue_expired_leases, *(finisher(held) for held in claims))

    after = await states(sessions, search_id)
    requeued = {key.lead_id for key in swept.requeued}
    for lead, done in zip(leads, completions, strict=True):
        # Exactly one of the two acted on each row, and the row says which.
        assert done.won != (lead in requeued)
        assert after[(lead, "merge")] == ("succeeded" if done.won else "queued")
        assert (await task(sessions, search_id, "merge", lead)).attempts == 1


@pytest.mark.asyncio
async def test_a_sweep_racing_a_takeover_counts_the_attempt_once(sessions: Sessions) -> None:
    org_id = await make_org(sessions)
    search_id = await make_search(sessions, org_id)
    leads = await queued_leads(sessions, search_id, "merge", 12)
    for lead in leads:
        await claimed(sessions, search_id, "merge", lead_id=lead)
    await expire_lease(sessions, search_id)

    def taker(lead: str) -> Step:
        return lambda s: store.claim(s, search_id=search_id, stage="merge", lead_id=lead, worker="w2")

    _, *claims = await race(sessions, sweeps.requeue_expired_leases, *(taker(lead) for lead in leads))

    for lead, held in zip(leads, claims, strict=True):
        row = await task(sessions, search_id, "merge", lead)
        # Either order ends with w2 holding attempt 2: the sweep itself never counts one.
        assert held is not None and (row.state, row.attempts, row.lease_owner) == ("running", 2, "w2")


@pytest.mark.asyncio
async def test_two_schedulers_sweeping_together_act_on_each_row_once(sessions: Sessions) -> None:
    org_id = await make_org(sessions)
    search_id = await make_search(sessions, org_id)
    leads = await queued_leads(sessions, search_id, "merge", 40)
    for lead in leads[:20]:
        await claimed(sessions, search_id, "merge", lead_id=lead)
    await expire_lease(sessions, search_id)
    await age_queued(sessions, search_id, 300)

    first, second = await race(sessions, sweeps.requeue_expired_leases, sweeps.requeue_expired_leases)
    requeued = [key.lead_id for key in (*first.requeued, *second.requeued)]
    assert sorted(requeued) == leads[:20]

    resent = await race(sessions, sweeps.resend_orphan_queued, sweeps.resend_orphan_queued)
    assert sorted(key.lead_id for batch in resent for key in batch) == leads[20:]


@pytest.mark.asyncio
async def test_orphan_queued_is_resent_once_per_threshold(sessions: Sessions) -> None:
    org_id = await make_org(sessions)
    lost, fresh, deferred = [await make_search(sessions, org_id) for _ in range(3)]
    for search_id in (lost, fresh, deferred):
        await add(sessions, NewTask(search_id=search_id, stage="resolve"))
    await age_queued(sessions, lost, 121)
    await age_queued(sessions, fresh, 100)
    await age_queued(sessions, deferred, 500)
    await sql(
        sessions, "UPDATE search_tasks SET not_before = now() + interval '10 seconds' WHERE search_id = :s", s=deferred
    )

    resent = await tx(sessions, sweeps.resend_orphan_queued)

    assert [(key.search_id, key.stage, key.queue, key.org_id) for key in resent] == [(lost, "resolve", "search", org_id)]
    assert await tx(sessions, sweeps.resend_orphan_queued) == []
    row = await task(sessions, lost, "resolve")
    assert (row.state, row.attempts) == ("queued", 0)

    short = timedelta(seconds=60)
    assert [key.search_id for key in await tx(sessions, lambda s: sweeps.resend_orphan_queued(s, older_than=short))] == [fresh]


@pytest.mark.asyncio
async def test_an_orphan_sweep_racing_a_claim_does_not_disturb_the_claim(sessions: Sessions) -> None:
    org_id = await make_org(sessions)
    search_id = await make_search(sessions, org_id)
    leads = await queued_leads(sessions, search_id, "merge", 12)
    await age_queued(sessions, search_id, 300)

    def claimer(lead: str) -> Step:
        return lambda s: store.claim(s, search_id=search_id, stage="merge", lead_id=lead, worker="w1")

    _, *claims = await race(sessions, sweeps.resend_orphan_queued, *(claimer(lead) for lead in leads))

    assert all(held is not None for held in claims)
    for lead in leads:
        row = await task(sessions, search_id, "merge", lead)
        assert (row.state, row.attempts, row.lease_owner) == ("running", 1, "w1")


@pytest.mark.asyncio
async def test_idle_pending_runs_the_pump_for_every_org_with_room(sessions: Sessions) -> None:
    orgs = [await make_org(sessions) for _ in range(3)]
    for org_id in orgs:
        search_id = await make_search(sessions, org_id)
        await pending_leads(sessions, search_id, "enrich", 50)
        await pending_leads(sessions, search_id, "merge", 5)

    pumped = await tx(sessions, sweeps.pump_idle_pending)

    for org_id in orgs:
        mine = [key.queue for key in pumped if key.org_id == org_id]
        assert (mine.count("enrich"), mine.count("search")) == (40, 5)
    assert await tx(sessions, sweeps.pump_idle_pending) == []  # the enrich windows are full


@pytest.mark.asyncio
async def test_idle_pending_sweeps_and_worker_pumps_together_stay_inside_the_window(sessions: Sessions) -> None:
    org_id = await make_org(sessions)
    search_id = await make_search(sessions, org_id)
    await pending_leads(sessions, search_id, "enrich", 120)

    batches = await race(
        sessions,
        sweeps.pump_idle_pending,
        sweeps.pump_idle_pending,
        *([lambda s: store.pump(s, org_id, "enrich")] * 3),
    )

    released = [key.lead_id for batch in batches for key in batch]
    assert len(released) == len(set(released)) == 40


@pytest.mark.asyncio
async def test_a_finished_search_gets_exactly_one_finalize_under_a_race(sessions: Sessions) -> None:
    org_id = await make_org(sessions)
    finished, busy, unstarted = (
        await make_search(sessions, org_id),
        await make_search(sessions, org_id),
        await make_search(sessions, org_id, status="queued"),
    )
    await add(sessions, NewTask(search_id=finished, stage="resolve"))
    held = await claimed(sessions, finished, "resolve")
    await tx(sessions, lambda s: store.complete(s, held))
    await add(sessions, NewTask(search_id=busy, stage="resolve"))

    created = await race(
        sessions,
        sweeps.finalize_finished_searches,
        sweeps.finalize_finished_searches,
        lambda s: store.maybe_finalize(s, finished),
    )

    keys = [*created[0], *created[1], *([created[2]] if created[2] else [])]
    assert [(key.search_id, key.stage) for key in keys] == [(finished, "finalize")]
    assert ("", "finalize") not in await states(sessions, busy)
    assert await states(sessions, unstarted) == {}

    # A finalize row that exists, in any state, is not created again.
    await sql(sessions, "UPDATE search_tasks SET state = 'failed' WHERE search_id = :s AND stage = 'finalize'", s=finished)
    assert await tx(sessions, sweeps.finalize_finished_searches) == []


async def overdue_search(sessions: Sessions, org_id: str) -> str:
    search_id = await make_search(sessions, org_id)
    await sql(sessions, "UPDATE searches SET deadline_at = now() - interval '1 minute' WHERE id = :s", s=search_id)
    await pending_leads(sessions, search_id, "crawl", 3)
    await add(sessions, NewTask(search_id=search_id, stage="enrich", lead_id="lead_busy", state="queued"))
    await claimed(sessions, search_id, "enrich", lead_id="lead_busy")
    return search_id


@pytest.mark.asyncio
async def test_deadline_winds_a_search_down_and_keeps_its_results(sessions: Sessions) -> None:
    org_id = await make_org(sessions)
    overdue = await overdue_search(sessions, org_id)
    in_time = await make_search(sessions, org_id)
    await sql(sessions, "UPDATE searches SET deadline_at = now() + interval '1 hour' WHERE id = :s", s=in_time)

    reaped = await tx(sessions, sweeps.reap_deadline)

    assert [(r.search_id, r.org_id, r.error_code, r.cancelled) for r in reaped] == [(overdue, org_id, "deadline", 3)]
    assert reaped[0].finalize.stage == "finalize"
    search = await search_row(sessions, overdue)
    assert (search.status, search.error_code, search.cancel_keep_results) == ("cancelling", "deadline", True)
    after = await states(sessions, overdue)
    assert (after.pop(("lead_busy", "enrich")), after.pop(("", "finalize"))) == ("running", "queued")
    assert set(after.values()) == {"cancelled"}
    assert (await search_row(sessions, in_time)).status == "running"
    assert await tx(sessions, sweeps.reap_deadline) == []  # finalize is on its way


@pytest.mark.asyncio
async def test_deadline_keeps_a_users_own_cancellation_and_revives_a_dead_finalize(sessions: Sessions) -> None:
    org_id = await make_org(sessions)
    search_id = await overdue_search(sessions, org_id)
    await sql(
        sessions,
        "UPDATE searches SET status = 'cancelling', cancel_keep_results = false, error_code = NULL WHERE id = :s",
        s=search_id,
    )
    await sql(
        sessions,
        """
        INSERT INTO search_tasks (search_id, stage, org_id, queue, state, attempts, error_code)
        VALUES (:s, 'finalize', :o, 'search', 'failed', 3, 'lease_expired')
        """,
        s=search_id,
        o=org_id,
    )

    reaped = await tx(sessions, sweeps.reap_deadline)

    search = await search_row(sessions, search_id)
    finalize = await task(sessions, search_id, "finalize")
    assert len(reaped) == 1 and reaped[0].finalize is not None
    assert (search.cancel_keep_results, search.error_code) == (False, None)
    assert (finalize.state, finalize.attempts, finalize.error_code) == ("queued", 0, None)


@pytest.mark.asyncio
async def test_two_reapers_wind_each_search_down_once(sessions: Sessions) -> None:
    org_id = await make_org(sessions)
    overdue = sorted([await overdue_search(sessions, org_id) for _ in range(4)])

    first, second = await race(sessions, sweeps.reap_deadline, sweeps.reap_deadline)

    assert sorted(r.search_id for r in (*first, *second)) == overdue
    assert all(r.finalize is not None and r.cancelled == 3 for r in (*first, *second))


async def stalled_search(sessions: Sessions, org_id: str, status: str = "running") -> str:
    search_id = await make_search(sessions, org_id, status=status)
    await sql(sessions, "UPDATE searches SET last_progress_at = now() - interval '45 minutes' WHERE id = :s", s=search_id)
    return search_id


async def stall_warnings(sessions: Sessions, search_id: str) -> list[int]:
    rows = await sql(
        sessions,
        "SELECT seq FROM search_events WHERE search_id = :s AND data->>'code' = 'stalled' ORDER BY seq",
        s=search_id,
    )
    return [row.seq for row in rows]


async def let_spacing_pass(sessions: Sessions, search_id: str) -> None:
    await sql(sessions, "UPDATE search_events SET at = at - interval '5 minutes' WHERE search_id = :s", s=search_id)


@pytest.mark.asyncio
async def test_stalled_search_is_retried_twice_then_wound_down(sessions: Sessions) -> None:
    org_id = await make_org(sessions)
    search_id = await stalled_search(sessions, org_id)
    waiting = await stalled_search(sessions, org_id, status="queued")  # held back by admission: not stalled
    await add(sessions, NewTask(search_id=search_id, stage="resolve"))
    await pending_leads(sessions, search_id, "crawl", 2)

    for tries in (1, 2):
        stalled = await tx(sessions, sweeps.reap_stalled)
        assert [(key.search_id, key.stage) for key in stalled.resend] == [(search_id, "resolve")]
        assert stalled.reaped == []
        assert await stall_warnings(sessions, search_id) == list(range(1, tries + 1))
        # A second run inside the reaper's period is not another try.
        assert await tx(sessions, sweeps.reap_stalled) == sweeps.Stalled()
        await let_spacing_pass(sessions, search_id)
    assert (await search_row(sessions, search_id)).status == "running"

    stalled = await tx(sessions, sweeps.reap_stalled)

    search = await search_row(sessions, search_id)
    assert stalled.resend == [] and [(r.search_id, r.error_code, r.cancelled) for r in stalled.reaped] == [
        (search_id, "stalled", 3)
    ]
    assert (search.status, search.error_code, search.cancel_keep_results) == ("cancelling", "stalled", True)
    assert (await states(sessions, search_id))[("", "finalize")] == "queued"
    assert await tx(sessions, sweeps.reap_stalled) == sweeps.Stalled()
    assert (await search_row(sessions, waiting)).status == "queued"


@pytest.mark.asyncio
async def test_progress_resets_the_stall_count(sessions: Sessions) -> None:
    org_id = await make_org(sessions)
    search_id = await stalled_search(sessions, org_id)
    for _ in range(2):
        await tx(sessions, sweeps.reap_stalled)
        await let_spacing_pass(sessions, search_id)
    await sql(sessions, "UPDATE searches SET last_progress_at = now() - interval '31 minutes' WHERE id = :s", s=search_id)
    await sql(sessions, "UPDATE search_events SET at = now() - interval '40 minutes' WHERE search_id = :s", s=search_id)

    stalled = await tx(sessions, sweeps.reap_stalled)

    assert stalled.reaped == [] and (await search_row(sessions, search_id)).status == "running"


@pytest.mark.asyncio
async def test_two_stall_reapers_count_one_try(sessions: Sessions) -> None:
    org_id = await make_org(sessions)
    searches = [await stalled_search(sessions, org_id) for _ in range(4)]

    await race(sessions, sweeps.reap_stalled, sweeps.reap_stalled)

    for search_id in searches:
        assert await stall_warnings(sessions, search_id) == [1]


@pytest.mark.asyncio
async def test_reconcile_runs_the_four_sweeps_together_on_their_own_sessions(sessions: Sessions) -> None:
    org_id = await make_org(sessions)
    dead, lost, idle, finished = [await make_search(sessions, org_id) for _ in range(4)]
    await add(sessions, NewTask(search_id=dead, stage="resolve"))
    await claimed(sessions, dead, "resolve")
    await expire_lease(sessions, dead)
    await add(sessions, NewTask(search_id=lost, stage="resolve"))
    await age_queued(sessions, lost, 300)
    await pending_leads(sessions, idle, "enrich", 2)

    done = await sweeps.reconcile(sessions)

    assert [key.search_id for key in done.expired.requeued] == [dead]
    assert [key.search_id for key in done.orphans] == [lost]
    assert sorted(key.lead_id for key in done.pumped) == ["lead_0000", "lead_0001"]
    assert [(key.search_id, key.stage) for key in done.finalizers] == [(finished, "finalize")]
    assert len(done.send) == 5
    assert (await sweeps.reconcile(sessions)).send == []


@pytest.mark.asyncio
async def test_reap_runs_both_reapers_and_lists_what_to_send(sessions: Sessions) -> None:
    org_id = await make_org(sessions)
    overdue = await overdue_search(sessions, org_id)
    stalled = await stalled_search(sessions, org_id)
    await add(sessions, NewTask(search_id=stalled, stage="resolve"))

    done = await sweeps.reap(sessions)

    assert [r.search_id for r in done.deadline] == [overdue]
    assert sorted((key.search_id, key.stage) for key in done.send) == sorted([(overdue, "finalize"), (stalled, "resolve")])
