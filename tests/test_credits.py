"""The v2 credit ledger: costs, reserve, trim, the budget gate, settlement and the ledger check.

The cost arithmetic always runs. Everything else needs PROSPEKTOR_TEST_DATABASE_URL and uses real
concurrent sessions, one per racer; nothing here touches the network.
"""

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from test_stages import dataset_lead

from prospektor.core import credits, ids
from prospektor.core.credits import BudgetTooSmall, Costs, InsufficientCredits, Units
from prospektor.core.identity import orgs
from prospektor.db import create_engine, create_session_factory, set_org
from prospektor.pipeline.models import Search
from prospektor.storage.leads import PgLeads
from prospektor.storage.redis import MemoryCoordination
from prospektor.storage.searches import SearchRepo
from prospektor.workers import scheduler_jobs
from prospektor.workers.submit import (
    OrgDeleted,
    cancel_org_searches,
    ensure_lead_partitions,
    request_cancel,
    submit_search,
)

Sessions = async_sessionmaker[AsyncSession]
Step = Callable[[AsyncSession], Awaitable[Any]]

LEEDS = dict(category="dentist", region="Leeds")


# Costs: pure


def test_unit_is_the_lead_plus_each_stage_asked_for():
    costs = Costs(per_lead=1, per_scored_lead=2, per_verified_email=3, per_found_email=4)
    assert costs.unit() == 1
    assert costs.unit(scoring=True) == 3
    assert costs.unit(scoring=True, verifying=True) == 6
    assert costs.unit(scoring=True, verifying=True, finding=True) == 10
    # A lead uses its own cost and its score at most once; the rest is the pooled allowance.
    assert costs.claim_per_lead(scoring=True) == 3 and costs.claim_per_lead() == 1


def test_costs_come_from_the_environment_and_refuse_what_is_not_a_cost(monkeypatch):
    assert credits.load_costs() == Costs()
    monkeypatch.setenv("PROSPEKTOR_CREDITS_PER_LEAD", "2")
    monkeypatch.setenv("PROSPEKTOR_CREDITS_PER_VERIFIED_EMAIL", "")
    monkeypatch.setenv("PROSPEKTOR_CREDITS_PAID_CALLS", '{"some_source": 2}')
    costs = credits.load_costs()
    assert (costs.per_lead, costs.per_verified_email, costs.paid_calls) == (2, 1, {"some_source": 2})
    monkeypatch.setenv("PROSPEKTOR_CREDITS_PER_LEAD", "-1")
    with pytest.raises(ValueError):
        credits.load_costs()


def test_what_a_search_wants_and_the_limit_a_reservation_pays_for():
    assert credits.wanted(2, None, None) is None  # the whole balance
    assert credits.wanted(2, 50, None) == 100
    assert credits.wanted(2, 50, 30) == 30
    assert credits.wanted(2, None, 30) == 30
    assert credits.affordable_limit(30, 2, 50) == 15
    assert credits.affordable_limit(100, 2, 50) == 50
    assert credits.affordable_limit(7, 2, None) == 3
    assert credits.affordable_limit(0, 0, 50) == 50  # nothing is charged, so nothing limits


def test_a_charge_has_one_line_per_metric_and_never_passes_the_reservation():
    costs, units = Costs(per_scored_lead=2), Units(lead=4, scored_lead=2, verified_email=3)
    lines = credits.charge(costs, units, cap=100)
    assert [(line.metric, line.units, line.unit_cost, line.credits) for line in lines] == [
        ("lead", 4, 1, 4), ("scored_lead", 2, 2, 4), ("verified_email", 3, 1, 3),
    ]  # fmt: skip
    # Discarded results: only what cost the platform money.
    assert [line.metric for line in credits.charge(costs, units, cap=100, charge_leads=False)] == [
        "scored_lead", "verified_email",
    ]  # fmt: skip
    capped = credits.charge(costs, units, cap=6)
    assert [line.credits for line in capped] == [4, 2, 0] and sum(line.credits for line in capped) == 6
    assert credits.charge(costs, Units(), cap=10) == []


def test_the_refusals_say_what_the_user_can_do():
    assert str(InsufficientCredits(0, 2)).startswith("No credits left (balance 0)")
    refused = InsufficientCredits(1, 2)
    assert str(refused) == "Not enough credits: one lead in this search costs 2 and the balance is 1."
    assert (refused.code, refused.balance, refused.needed) == ("insufficient_credits", 1, 2)
    assert BudgetTooSmall(1, 2).code == "budget_too_small"


# Postgres


@pytest_asyncio.fixture
async def sessions(pk_migrated_database_url: str) -> AsyncIterator[Sessions]:
    engine = create_engine(pk_migrated_database_url, pool_size=10, max_overflow=60)
    yield create_session_factory(engine)
    await engine.dispose()


async def tx(sessions: Sessions, step: Step) -> Any:
    async with sessions() as session, session.begin():
        return await step(session)


async def race(sessions: Sessions, *steps: Step) -> list[Any]:
    """Run the steps at the same moment, each in a transaction on its own already-open connection.

    A step that raises rolls back and its exception is returned in its place.
    """
    opened = [sessions() for _ in steps]
    try:
        await asyncio.gather(*(session.connection() for session in opened))
        start = asyncio.Event()

        async def run(session: AsyncSession, step: Step) -> Any:
            await start.wait()
            try:
                result = await step(session)
            except Exception as error:
                await session.rollback()
                return error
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


async def new_org(sessions: Sessions, granted: int = 0) -> str:
    org_id = ids.new_id("org")
    await sql(sessions, "INSERT INTO orgs (id, name) VALUES (:id, 'Credits')", id=org_id)
    if granted:
        assert await tx(sessions, lambda s: credits.grant(s, org_id, granted, reason="test"))
    return org_id


async def totals(sessions: Sessions, org_id: str) -> tuple[int, int]:
    held = await tx(sessions, lambda s: credits.balance(s, org_id))
    return held.balance, held.reserved


async def ledger(sessions: Sessions, org_id: str) -> list[tuple[str, int]]:
    rows = await sql(sessions, "SELECT kind, delta FROM credit_ledger WHERE org_id = :o ORDER BY id", o=org_id)
    return [(row.kind, row.delta) for row in rows]


async def in_step(sessions: Sessions, org_id: str) -> bool:
    """The running totals are what the ledger adds up to."""
    return await tx(sessions, lambda s: credits.verify_balances(s, org_id)) == []


async def search_row(sessions: Sessions, search_id: str):
    return (await sql(sessions, "SELECT * FROM searches WHERE id = :s", s=search_id))[0]


async def submit(sessions: Sessions, org_id: str, **asked: Any) -> str:
    budget = asked.pop("budget", None)
    plan = await tx(sessions, lambda s: submit_search(s, org_id, Search(**LEEDS | asked), budget=budget))
    return plan.search_id


async def results(sessions: Sessions, org_id: str, search_id: str, *, leads: int, scored: int, verified: list[str]):
    """Stored results as the stages leave them: lead rows, and the result rows of score and enrich tasks."""
    found = [dataset_lead(str(n), name=f"Dental {n}", lat=-33.0 - n * 0.02) for n in range(leads)]
    lead_ids = await tx(sessions, lambda s: PgLeads(s, org_id).add(search_id, found))
    tasks = [(lead_ids[n], "score", {"usage": {"done": 1}}) for n in range(scored)]
    # Each address is reported by its lead; the last one by the first lead too, and is still one address.
    answered = [[address] for address in verified] + ([verified[-1:]] if verified else [])
    tasks += [(lead_ids[n], "enrich", {"billable_emails": addresses}) for n, addresses in enumerate(answered)]
    for lead_id, stage, result in tasks:
        await sql(
            sessions,
            "INSERT INTO search_tasks (search_id, lead_id, stage, org_id, queue, state, result) "
            "VALUES (:s, :l, :stage, :o, 'enrich', 'succeeded', CAST(:result AS jsonb))",
            s=search_id, l=lead_id, stage=stage, o=org_id, result=json.dumps(result),
        )  # fmt: skip
    await tx(sessions, lambda s: credits.trim_reservation(s, search_id, leads))


# Grant


@pytest.mark.asyncio
async def test_a_grant_moves_the_balance_with_its_ledger_row_and_a_signup_grant_is_made_once(sessions, monkeypatch):
    org_id = await new_org(sessions, granted=40)
    assert await totals(sessions, org_id) == (40, 0)

    # Five sign-up requests of one user at once: one grant.
    granted = await race(sessions, *[lambda s: credits.grant_signup(s, org_id, "usr_1") for _ in range(5)])
    assert sorted(granted) == [False, False, False, False, True]
    assert await totals(sessions, org_id) == (540, 0)
    assert await ledger(sessions, org_id) == [("grant", 40), ("grant", 500)]
    assert await in_step(sessions, org_id)

    monkeypatch.setenv("PROSPEKTOR_SIGNUP_CREDITS", "0")
    assert not await tx(sessions, lambda s: credits.grant_signup(s, org_id, "usr_2"))
    with pytest.raises(ValueError):
        await tx(sessions, lambda s: credits.grant(s, org_id, 0))
    with pytest.raises(credits.UnknownOrg):
        await tx(sessions, lambda s: credits.grant(s, "org_missing", 5))


@pytest.mark.asyncio
async def test_writers_that_already_reference_the_org_do_not_deadlock_on_its_lock(sessions):
    """Each transaction inserts a row that references the org, then takes the org lock: FOR UPDATE would deadlock."""
    org_id = await new_org(sessions)
    inserted, everyone = 0, asyncio.Event()

    async def insert_then_grant(session: AsyncSession) -> bool:
        nonlocal inserted
        await session.execute(
            text("INSERT INTO searches (id, org_id, origin, params, category_query, region_query, sources) "
                 "VALUES (:id, :org, 'api', '{}', 'dentist', 'Leeds', '{overture}')"),
            {"id": ids.new_id("srch"), "org": org_id},
        )  # fmt: skip
        inserted += 1
        if inserted == 6:
            everyone.set()
        await everyone.wait()
        return await credits.grant(session, org_id, 10)

    assert await asyncio.wait_for(race(sessions, *[insert_then_grant] * 6), 20) == [True] * 6
    assert await totals(sessions, org_id) == (60, 0)


# Reserve


@pytest.mark.asyncio
async def test_twenty_submits_at_once_never_overdraw_and_reserve_exactly_the_balance(sessions):
    org_id = await new_org(sessions, granted=95)

    async def one(session: AsyncSession) -> str:
        return (await submit_search(session, org_id, Search(**LEEDS, limit=10))).search_id

    outcomes = await race(sessions, *[one] * 20)
    refused = [outcome for outcome in outcomes if isinstance(outcome, InsufficientCredits)]
    submitted = [outcome for outcome in outcomes if isinstance(outcome, str)]
    assert len(refused) + len(submitted) == 20 and len(submitted) == 10

    rows = await sql(sessions, "SELECT credits_reserved, lead_limit, params FROM searches WHERE org_id = :o", o=org_id)
    # Nine got what they asked for; the tenth got the last five credits and a limit to match.
    assert sorted(row.credits_reserved for row in rows) == [5] + [10] * 9
    assert all(row.lead_limit == row.credits_reserved == row.params["limit"] for row in rows)
    assert await totals(sessions, org_id) == (0, 95)
    assert sorted(await ledger(sessions, org_id)) == sorted([("grant", 95), ("reserve", -5)] + [("reserve", -10)] * 9)
    assert await in_step(sessions, org_id)
    # A refused submit wrote nothing.
    assert len(await sql(sessions, "SELECT 1 FROM search_tasks WHERE org_id = :o", o=org_id)) == 10


@pytest.mark.asyncio
async def test_a_submit_without_credits_or_with_too_small_a_budget_is_refused_and_writes_nothing(sessions):
    broke = await new_org(sessions)
    with pytest.raises(InsufficientCredits) as refused:
        await submit(sessions, broke)
    assert (refused.value.balance, refused.value.needed) == (0, 1)

    org_id = await new_org(sessions, granted=2)
    with pytest.raises(InsufficientCredits) as refused:
        await submit(sessions, org_id, icp="clinics", verify=True, limit=5)
    assert str(refused.value) == "Not enough credits: one lead in this search costs 3 and the balance is 2."
    with pytest.raises(BudgetTooSmall):
        await submit(sessions, org_id, verify=True, budget=1)
    assert await sql(sessions, "SELECT 1 FROM searches WHERE org_id IN (:a, :b)", a=broke, b=org_id) == []
    assert await totals(sessions, org_id) == (2, 0) and await ledger(sessions, org_id) == [("grant", 2)]


@pytest.mark.asyncio
async def test_a_reservation_is_the_smallest_of_budget_limit_and_balance_and_lowers_the_limit(sessions):
    org_id = await new_org(sessions, granted=100)
    by_budget = await search_row(sessions, await submit(sessions, org_id, verify=True, limit=50, budget=7))
    assert (by_budget.credits_reserved, by_budget.lead_limit, by_budget.credits_claimed) == (7, 3, 0)
    assert by_budget.credits_breakdown == {"costs": Costs().model_dump(), "unit": 2, "claim_per_lead": 1}
    by_limit = await search_row(sessions, await submit(sessions, org_id, limit=5))
    assert (by_limit.credits_reserved, by_limit.lead_limit) == (5, 5)
    # Neither given: the whole balance, until the trim.
    the_rest = await search_row(sessions, await submit(sessions, org_id, icp="clinics"))
    assert (the_rest.credits_reserved, the_rest.lead_limit, the_rest.credits_breakdown["claim_per_lead"]) == (88, 44, 2)
    assert await totals(sessions, org_id) == (0, 100)
    counted = await sql(sessions, "SELECT value FROM usage_counters WHERE org_id = :o AND metric = 'searches'", o=org_id)
    assert [row.value for row in counted] == [3]


# Trim


@pytest.mark.asyncio
async def test_trim_lowers_the_reservation_to_what_the_leads_can_cost_once(sessions):
    org_id = await new_org(sessions, granted=100)
    search_id = await submit(sessions, org_id, verify=True)
    assert await totals(sessions, org_id) == (0, 100)

    # Two resolves of one search at once: one trims.
    released = await race(sessions, *[lambda s: credits.trim_reservation(s, search_id, 12)] * 2)
    assert sorted(released) == [0, 76]
    row = await search_row(sessions, search_id)
    assert (row.credits_reserved, row.credits_claimed) == (24, 12)
    assert row.credits_breakdown["trimmed"] == {"leads": 12, "released": 76}
    assert await totals(sessions, org_id) == (76, 24)
    assert await ledger(sessions, org_id) == [("grant", 100), ("reserve", -100), ("adjust", 76)]
    assert await in_step(sessions, org_id)

    # A reservation that was sized by its limit has nothing to give back, and writes no row.
    exact = await submit(sessions, org_id, limit=3)
    assert await tx(sessions, lambda s: credits.trim_reservation(s, exact, 3)) == 0
    assert (await search_row(sessions, exact)).credits_claimed == 3
    assert await totals(sessions, org_id) == (73, 27)


# The budget gate


@pytest.mark.asyncio
async def test_concurrent_claims_never_take_more_than_the_pool(sessions):
    org_id = await new_org(sessions, granted=500)
    search_id = await submit(sessions, org_id, verify=True, limit=30)
    await tx(sessions, lambda s: credits.trim_reservation(s, search_id, 30))
    # 60 reserved, 30 claimed for the leads: the pool is 30 addresses.

    granted = await race(sessions, *[lambda s: credits.claim(s, search_id, "verified_email", 1)] * 50)
    assert granted.count(True) == 30 and granted.count(False) == 20
    assert (await search_row(sessions, search_id)).credits_claimed == 60

    # Claims of several units are granted whole or not at all.
    other = await submit(sessions, org_id, verify=True, limit=30)
    await tx(sessions, lambda s: credits.trim_reservation(s, other, 30))
    granted = await race(sessions, *[lambda s: credits.claim(s, other, "verified_email", 7)] * 12)
    assert granted.count(True) == 4
    assert (await search_row(sessions, other)).credits_claimed == 30 + 28
    assert await tx(sessions, lambda s: credits.claim(s, other, "verified_email", 2))
    assert not await tx(sessions, lambda s: credits.claim(s, other, "verified_email", 1))
    assert await tx(sessions, lambda s: credits.claim(s, other, "verified_email", 0))


@pytest.mark.asyncio
async def test_a_claim_uses_the_cost_in_force_at_submit_and_a_settled_search_grants_none(sessions, monkeypatch):
    org_id = await new_org(sessions, granted=100)
    monkeypatch.setenv("PROSPEKTOR_CREDITS_PER_VERIFIED_EMAIL", "3")
    search_id = await submit(sessions, org_id, verify=True, limit=2)
    await tx(sessions, lambda s: credits.trim_reservation(s, search_id, 2))
    monkeypatch.setenv("PROSPEKTOR_CREDITS_PER_VERIFIED_EMAIL", "1")
    assert await tx(sessions, lambda s: credits.claim(s, search_id, "verified_email", 2))
    row = await search_row(sessions, search_id)
    assert (row.credits_reserved, row.credits_claimed) == (8, 2 + 6)

    await tx(sessions, lambda s: credits.settle_search(s, search_id))
    await sql(sessions, "UPDATE searches SET credits_claimed = 0 WHERE id = :s", s=search_id)
    assert not await tx(sessions, lambda s: credits.claim(s, search_id, "verified_email", 1))


# Settlement

VERIFIED = ["a@one.example", "b@two.example", "c@three.example"]


async def running_search(sessions: Sessions, org_id: str, *, leads: int = 4, scored: int = 2) -> str:
    """Limit 10 at 3 credits a lead, then four leads: 12 held, two scores and three answers stored."""
    search_id = await submit(sessions, org_id, icp="clinics", verify=True, limit=10)
    await sql(sessions, "UPDATE searches SET status = 'running', stage = 'processing' WHERE id = :s", s=search_id)
    await results(sessions, org_id, search_id, leads=leads, scored=scored, verified=VERIFIED)
    return search_id


async def end(sessions: Sessions, org_id: str, search_id: str, status: str) -> None:
    async with sessions() as session, session.begin():
        repo = SearchRepo(session, org_id)
        if status == "failed":
            assert await repo.fail(search_id, "region_not_found", "No such place.")
        else:
            assert await repo.finish(search_id, status, {}, leads=0)


@pytest.mark.parametrize("status", ["done", "partial"])
@pytest.mark.asyncio
async def test_a_search_that_kept_its_leads_pays_for_them_and_gets_the_rest_back(sessions, status):
    org_id = await new_org(sessions, granted=1000)
    search_id = await running_search(sessions, org_id)
    assert await totals(sessions, org_id) == (988, 12)

    await end(sessions, org_id, search_id, status)
    row = await search_row(sessions, search_id)
    assert (row.status, row.credits_spent, row.credits_reserved) == (status, 9, 12)
    assert row.credits_breakdown["lines"] == [
        {"metric": "lead", "units": 4, "unit_cost": 1, "credits": 4},
        {"metric": "scored_lead", "units": 2, "unit_cost": 1, "credits": 2},
        {"metric": "verified_email", "units": 3, "unit_cost": 1, "credits": 3},
    ]
    assert await totals(sessions, org_id) == (991, 0)
    assert await ledger(sessions, org_id) == [
        ("grant", 1000), ("reserve", -30), ("adjust", 18), ("release", 12), ("settle", -4), ("settle", -2), ("settle", -3),
    ]  # fmt: skip
    settles = await sql(sessions, "SELECT metric, units, unit_cost, dedupe_key FROM credit_ledger WHERE org_id = :o AND kind = 'settle' ORDER BY id", o=org_id)
    assert [tuple(row) for row in settles] == [
        ("lead", 4, 1, f"settle:{search_id}:lead"),
        ("scored_lead", 2, 1, f"settle:{search_id}:scored_lead"),
        ("verified_email", 3, 1, f"settle:{search_id}:verified_email"),
    ]
    assert await in_step(sessions, org_id)
    used = await sql(sessions, "SELECT metric, key_owner, value FROM usage_counters WHERE org_id = :o ORDER BY metric", o=org_id)
    assert [tuple(row) for row in used] == [
        ("credits_spent", "", 9), ("leads", "platform", 4), ("scored_leads", "platform", 2),
        ("searches", "", 1), ("verified_emails", "platform", 3),
    ]  # fmt: skip


@pytest.mark.asyncio
async def test_a_search_that_failed_before_any_lead_gets_everything_back(sessions):
    org_id = await new_org(sessions, granted=1000)
    search_id = await submit(sessions, org_id, icp="clinics", verify=True, limit=10)
    assert await totals(sessions, org_id) == (970, 30)
    await end(sessions, org_id, search_id, "failed")
    row = await search_row(sessions, search_id)
    assert (row.status, row.credits_spent, row.credits_breakdown["lines"]) == ("failed", 0, [])
    assert await totals(sessions, org_id) == (1000, 0)
    assert await ledger(sessions, org_id) == [("grant", 1000), ("reserve", -30), ("release", 30)]
    assert await in_step(sessions, org_id)


@pytest.mark.asyncio
async def test_a_search_cancelled_while_queued_releases_its_whole_reservation(sessions):
    org_id = await new_org(sessions, granted=1000)
    search_id = await submit(sessions, org_id, limit=10)
    request = await tx(sessions, lambda s: request_cancel(s, org_id, search_id))
    assert request.was == "queued"
    row = await search_row(sessions, search_id)
    assert (row.status, row.credits_spent) == ("cancelled", 0)
    assert await totals(sessions, org_id) == (1000, 0)
    assert await ledger(sessions, org_id) == [("grant", 1000), ("reserve", -10), ("release", 10)]


@pytest.mark.asyncio
async def test_a_cancel_that_discards_pays_only_for_the_scores_and_answers_already_bought(sessions):
    org_id = await new_org(sessions, granted=1000)
    search_id = await running_search(sessions, org_id)
    await sql(sessions, "UPDATE searches SET status = 'cancelling', cancel_keep_results = false WHERE id = :s", s=search_id)
    await sql(sessions, "DELETE FROM leads WHERE search_id = :s", s=search_id)

    await end(sessions, org_id, search_id, "cancelled")
    row = await search_row(sessions, search_id)
    assert (row.status, row.credits_spent) == ("cancelled", 5)
    assert [line["metric"] for line in row.credits_breakdown["lines"]] == ["scored_lead", "verified_email"]
    assert await totals(sessions, org_id) == (995, 0)
    assert (await ledger(sessions, org_id))[-3:] == [("release", 12), ("settle", -2), ("settle", -3)]
    assert await in_step(sessions, org_id)


@pytest.mark.asyncio
async def test_a_cancel_that_keeps_the_results_is_charged_as_a_normal_settlement(sessions):
    org_id = await new_org(sessions, granted=1000)
    search_id = await running_search(sessions, org_id)
    await sql(sessions, "UPDATE searches SET status = 'cancelling', cancel_keep_results = true WHERE id = :s", s=search_id)
    await end(sessions, org_id, search_id, "partial")
    assert (await search_row(sessions, search_id)).credits_spent == 9
    assert await totals(sessions, org_id) == (991, 0)


@pytest.mark.asyncio
async def test_results_that_cost_more_than_the_reservation_are_charged_the_reservation(sessions, caplog):
    org_id = await new_org(sessions, granted=1000)
    search_id = await running_search(sessions, org_id)
    # The gate should make this impossible; the cap is the safety net.
    await sql(sessions, "UPDATE searches SET credits_reserved = 5 WHERE id = :s", s=search_id)
    await sql(sessions, "UPDATE orgs SET credit_balance = credit_balance + 7, credit_reserved = 5 WHERE id = :o", o=org_id)
    with caplog.at_level(logging.ERROR, logger="prospektor.core.credits.ledger"):
        settled = await tx(sessions, lambda s: credits.settle_search(s, search_id))
    assert (settled.reserved, settled.spent, settled.released) == (5, 5, 0)
    assert [line.credits for line in settled.lines] == [4, 1, 0]
    assert "above its reservation" in caplog.text
    assert (await ledger(sessions, org_id))[-3:] == [("release", 5), ("settle", -4), ("settle", -1)]


@pytest.mark.asyncio
async def test_settling_twice_and_eight_settlers_at_once_apply_one_settlement(sessions):
    org_id = await new_org(sessions, granted=1000)
    search_id = await running_search(sessions, org_id)

    settled = await race(sessions, *[lambda s: credits.settle_search(s, search_id)] * 8)
    applied = [outcome for outcome in settled if outcome is not None]
    assert len(applied) == 1 and (applied[0].reserved, applied[0].spent) == (12, 9)
    assert await tx(sessions, lambda s: credits.settle_search(s, search_id)) is None

    assert [kind for kind, _ in await ledger(sessions, org_id)].count("release") == 1
    assert await totals(sessions, org_id) == (991, 0)
    assert await in_step(sessions, org_id)
    assert await tx(sessions, lambda s: credits.settle_search(s, "srch_missing")) is None


@pytest.mark.asyncio
async def test_finalize_and_the_reaper_racing_on_one_search_settle_it_once(sessions):
    org_id = await new_org(sessions, granted=1000)
    search_id = await running_search(sessions, org_id)

    async def finalize(session: AsyncSession) -> bool:
        return await SearchRepo(session, org_id).finish(search_id, "done", {}, leads=4)

    outcomes = await race(sessions, finalize, lambda s: credits.settle_search(s, search_id), finalize)
    assert outcomes.count(True) == 1
    assert (await search_row(sessions, search_id)).credits_spent == 9
    assert await totals(sessions, org_id) == (991, 0)
    assert [kind for kind, _ in await ledger(sessions, org_id)].count("release") == 1


# As the application roles, under row-level security


async def as_role(sessions: Sessions, role: str, org_id: str, step: Step) -> Any:
    async with sessions() as session, session.begin():
        await session.execute(text(f"SET LOCAL ROLE {role}"))
        await set_org(session, org_id)
        return await step(session)


@pytest.mark.asyncio
async def test_the_api_and_worker_roles_can_run_a_search_through_the_ledger_and_only_their_own(sessions):
    org_id, other = await new_org(sessions, granted=100), await new_org(sessions, granted=100)
    await tx(sessions, ensure_lead_partitions)

    plan = await as_role(sessions, "prospektor_api", org_id, lambda s: submit_search(s, org_id, Search(**LEEDS, verify=True)))
    search_id = plan.search_id
    await sql(sessions, "UPDATE searches SET status = 'running' WHERE id = :s", s=search_id)
    assert await as_role(sessions, "prospektor_worker", org_id, lambda s: credits.trim_reservation(s, search_id, 5)) == 90
    assert await as_role(sessions, "prospektor_worker", org_id, lambda s: credits.claim(s, search_id, "verified_email", 2))
    # Scoped to another org, the search is not there to claim from, trim or settle.
    assert not await as_role(sessions, "prospektor_worker", other, lambda s: credits.claim(s, search_id, "verified_email", 1))
    assert await as_role(sessions, "prospektor_worker", other, lambda s: credits.settle_search(s, search_id)) is None

    assert await as_role(sessions, "prospektor_worker", org_id, lambda s: SearchRepo(s, org_id).finish(search_id, "done", {}, leads=0))
    assert (await search_row(sessions, search_id)).credits_spent == 0
    assert await totals(sessions, org_id) == (100, 0) and await totals(sessions, other) == (100, 0)
    assert await in_step(sessions, org_id)


# The scheduler's jobs


def job_context(sessions: Sessions) -> scheduler_jobs.JobContext:
    return scheduler_jobs.JobContext(sessions=sessions, store=MemoryCoordination())


@pytest.mark.asyncio
async def test_the_reaper_settles_a_dead_reservation_once_and_leaves_a_fresh_one(sessions):
    org_id = await new_org(sessions, granted=1000)
    dead, fresh, open_ = [await running_search(sessions, org_id) for _ in range(3)]
    # What a finalize that died between the status and the ledger leaves behind.
    await sql(sessions, "UPDATE searches SET status = 'done', finished_at = now() - interval '3 minutes' WHERE id = :s", s=dead)
    await sql(sessions, "UPDATE searches SET status = 'done', finished_at = now() WHERE id = :s", s=fresh)
    assert await totals(sessions, org_id) == (964, 36)

    ctx = job_context(sessions)
    first, second = await asyncio.gather(scheduler_jobs.settle_unsettled(ctx), scheduler_jobs.settle_unsettled(ctx))
    assert first["settled"] + second["settled"] == 1
    assert (await scheduler_jobs.settle_unsettled(ctx))["unsettled"] == 0

    assert (await search_row(sessions, dead)).credits_spent == 9
    assert (await search_row(sessions, fresh)).credits_spent is None
    assert (await search_row(sessions, open_)).credits_spent is None
    assert await totals(sessions, org_id) == (967, 24)
    assert [kind for kind, _ in await ledger(sessions, org_id)].count("release") == 1
    assert await in_step(sessions, org_id)
    assert {"settle_unsettled", "check_ledger"} <= set(scheduler_jobs.build_jobs())


@pytest.mark.asyncio
async def test_the_ledger_check_finds_a_tampered_total_and_corrects_nothing(sessions, caplog):
    org_id = await new_org(sessions, granted=100)
    search_id = await submit(sessions, org_id, limit=10)
    assert await in_step(sessions, org_id)

    await sql(sessions, "UPDATE orgs SET credit_balance = credit_balance + 5 WHERE id = :o", o=org_id)
    [drift] = await tx(sessions, lambda s: credits.verify_balances(s, org_id))
    assert (drift.org_id, drift.balance, drift.ledger_balance, drift.reserved, drift.ledger_reserved) == (org_id, 95, 90, 10, 10)

    await sql(sessions, "UPDATE orgs SET credit_balance = 90, credit_reserved = 0 WHERE id = :o", o=org_id)
    [drift] = await tx(sessions, lambda s: credits.verify_balances(s, org_id))
    assert (drift.reserved, drift.ledger_reserved) == (0, 10)

    with caplog.at_level(logging.ERROR, logger="prospektor.workers.scheduler_jobs"):
        counts = await scheduler_jobs.check_ledger(job_context(sessions))
    assert counts["orgs_with_drift"] >= 1 and org_id in caplog.text
    assert await totals(sessions, org_id) == (90, 0)

    # Once the search is settled the ledger holds nothing, and the totals agree again.
    await sql(sessions, "UPDATE orgs SET credit_reserved = 10 WHERE id = :o", o=org_id)
    await tx(sessions, lambda s: credits.settle_search(s, search_id))
    assert await in_step(sessions, org_id) and await totals(sessions, org_id) == (100, 0)


@pytest.mark.asyncio
async def test_submits_racing_the_delete_of_their_org_leave_no_open_search_and_no_held_credit(sessions):
    org_id = await new_org(sessions, granted=200)
    await submit(sessions, org_id, limit=10)

    async def delete(session: AsyncSession) -> int:
        await orgs.lock(session, org_id)
        await orgs.soft_delete(session, org_id, None)
        return len(await cancel_org_searches(session, org_id))

    async def one(session: AsyncSession) -> str:
        return (await submit_search(session, org_id, Search(**LEEDS, limit=10))).search_id

    outcomes = await race(sessions, delete, *[one] * 8)
    submitted = [outcome for outcome in outcomes[1:] if isinstance(outcome, str)]
    refused = [outcome for outcome in outcomes[1:] if isinstance(outcome, OrgDeleted)]
    # Both sides take the org's row lock: a submit committed first and was cancelled by the delete,
    # or came second, found the org deleted and wrote nothing.
    assert len(submitted) + len(refused) == 8
    assert outcomes[0] == 1 + len(submitted)
    rows = await sql(sessions, "SELECT id, status FROM searches WHERE org_id = :o", o=org_id)
    assert {row.id for row in rows} >= set(submitted) and len(rows) == 1 + len(submitted)
    assert {row.status for row in rows} == {"cancelled"}
    assert await totals(sessions, org_id) == (200, 0) and await in_step(sessions, org_id)
