"""The credit ledger in Postgres: grant, reserve, trim, claim and settle.

Every function writes in the caller's transaction and never commits. The rules that keep
concurrent callers apart:

- **The org row is the lock for the org's totals.** A function that moves credits first takes
  `orgs` FOR NO KEY UPDATE, then inserts its ledger rows and updates `credit_balance` and
  `credit_reserved` in the same transaction. Two reserves for the last credits run one after the
  other and the second sees what the first left. NO KEY UPDATE, not UPDATE: a row that references
  the org (a lead, a task, an event) takes KEY SHARE on it, and a task that inserted such rows and
  then asked for FOR UPDATE would deadlock against another doing the same.
- **The search row is the lock for a search's reservation.** Trim and settle take `searches`
  FOR NO KEY UPDATE and re-read `credits_spent` under it, so settlement is applied once however
  many finalizers and reapers race. The unique `dedupe_key` is the backstop: a second row raises.
- **Lock order is search, then org.** `reserve` takes only the org (its search row does not exist yet).
- **The budget gate takes no lock of its own:** one conditional UPDATE of `credits_claimed`.
  Call it in a short transaction of its own, so the search row is not held while a provider is asked.
"""

import json
import logging
from collections.abc import Sequence
from datetime import date, timedelta
from typing import Any, Protocol

from pydantic import BaseModel
from sqlalchemy import Executable, Result, text

from prospektor.core import ids
from prospektor.core.credits import usage
from prospektor.core.credits.costs import (
    Costs,
    CreditSettings,
    Line,
    Units,
    affordable_limit,
    charge,
    load_costs,
    uncapped,
    wanted,
)
from prospektor.core.credits.errors import BudgetTooSmall, InsufficientCredits, LedgerConflict, UnknownOrg

logger = logging.getLogger(__name__)

SETTLE_BATCH = 500


class Db(Protocol):
    """An `AsyncSession`, or a `Lane` over one."""

    async def execute(self, statement: Executable, parameters: Any = None) -> Result[Any]: ...


class Balance(BaseModel, frozen=True):
    """`balance` is what can be spent now: credits held by open reservations are already out of it."""

    balance: int
    reserved: int


class Reservation(BaseModel, frozen=True):
    """What `reserve_search` held. `limit` is the lead limit it pays for; `breakdown` goes on the search row."""

    amount: int
    limit: int | None
    breakdown: dict[str, Any]


class Settlement(BaseModel, frozen=True):
    search_id: str
    org_id: str
    reserved: int
    spent: int
    lines: list[Line] = []

    @property
    def released(self) -> int:
        return self.reserved - self.spent


class Drift(BaseModel, frozen=True):
    """An org whose running totals differ from its ledger."""

    org_id: str
    balance: int
    ledger_balance: int
    reserved: int
    ledger_reserved: int


class _Entry(BaseModel, frozen=True):
    delta: int
    kind: str
    dedupe_key: str | None = None
    search_id: str | None = None
    metric: str | None = None
    units: int | None = None
    unit_cost: int | None = None
    reason: str = ""
    actor_type: str = "system"
    actor_id: str | None = None


_LOCK_ORG = text("SELECT credit_balance, credit_reserved FROM orgs WHERE id = :org_id FOR NO KEY UPDATE")

_BALANCE = text("SELECT credit_balance, credit_reserved FROM orgs WHERE id = :org_id")

_MOVE = text("""
UPDATE orgs SET credit_balance = credit_balance + :balance, credit_reserved = credit_reserved + :reserved,
                updated_at = now()
 WHERE id = :org_id
""")

_POST = text("""
INSERT INTO credit_ledger (org_id, delta, kind, metric, units, unit_cost, search_id, reason, dedupe_key,
                           actor_type, actor_id)
VALUES (:org_id, :delta, :kind, :metric, :units, :unit_cost, :search_id, :reason, :dedupe_key,
        :actor_type, :actor_id)
ON CONFLICT (org_id, dedupe_key) WHERE dedupe_key IS NOT NULL DO NOTHING
RETURNING id
""")

_LOCK_SEARCH = text("""
SELECT id, org_id, created_at, cancel_keep_results, credits_reserved, credits_claimed, credits_spent,
       credits_breakdown
  FROM searches WHERE id = :search_id
   FOR NO KEY UPDATE
""")

_TRIM = text("""
UPDATE searches
   SET credits_reserved = :reserved, credits_claimed = :claimed,
       credits_breakdown = coalesce(credits_breakdown, '{}'::jsonb) || CAST(:trimmed AS jsonb)
 WHERE id = :search_id
""")

# The cost is the one in force at submit; `:default_cost` is for a search that stored none.
_CLAIMED = ":units * coalesce((credits_breakdown #>> ARRAY['costs', :cost])::int, :default_cost)"
_CLAIM = text(f"""
UPDATE searches SET credits_claimed = credits_claimed + {_CLAIMED}
 WHERE id = :search_id AND credits_spent IS NULL AND credits_claimed + {_CLAIMED} <= credits_reserved
RETURNING credits_claimed
""")

# Facts are stored results, never counters a task bumped: lead rows, and the one result row of each
# score and enrich task (a discarded or filtered lead's paid-for score and answers are still there).
_FACTS = text("""
SELECT (SELECT count(*) FROM leads WHERE search_id = :search_id AND id >= :low AND id < :high) AS lead,
       (SELECT coalesce(sum((result #>> '{usage,done}')::int), 0) FROM search_tasks
         WHERE search_id = :search_id AND stage = 'score' AND result IS NOT NULL) AS scored_lead,
       (SELECT count(DISTINCT address) FROM search_tasks t
         CROSS JOIN LATERAL jsonb_array_elements_text(t.result -> 'billable_emails') AS address
         WHERE t.search_id = :search_id AND t.stage = 'enrich'
           AND jsonb_typeof(t.result -> 'billable_emails') = 'array') AS verified_email,
       (SELECT count(DISTINCT address) FROM search_tasks t
         CROSS JOIN LATERAL jsonb_array_elements_text(t.result -> 'found_emails') AS address
         WHERE t.search_id = :search_id AND t.stage = 'enrich'
           AND jsonb_typeof(t.result -> 'found_emails') = 'array') AS found_email
""")

_SETTLED = text("""
UPDATE searches
   SET credits_spent = :spent,
       credits_breakdown = coalesce(credits_breakdown, '{}'::jsonb) || CAST(:settled AS jsonb)
 WHERE id = :search_id
""")

_UNSETTLED = text("""
SELECT id FROM searches
 WHERE credits_spent IS NULL AND status IN ('done','partial','failed','cancelled')
   AND finished_at < now() - :age
 ORDER BY finished_at
 LIMIT :batch
""")

# What the ledger says is held: reservations, less what a trim or a release gave back.
_HELD = "kind IN ('reserve','release') OR (kind = 'adjust' AND dedupe_key LIKE 'trim:%')"
_DRIFT = text(f"""
SELECT o.id AS org_id, o.credit_balance AS balance, coalesce(l.balance, 0) AS ledger_balance,
       o.credit_reserved AS reserved, coalesce(l.reserved, 0) AS ledger_reserved
  FROM orgs o
  LEFT JOIN (SELECT org_id, sum(delta)::bigint AS balance,
                    coalesce(-sum(delta) FILTER (WHERE {_HELD}), 0)::bigint AS reserved
               FROM credit_ledger GROUP BY org_id) l ON l.org_id = o.id
 WHERE (CAST(:org_id AS text) IS NULL OR o.id = :org_id)
   AND (o.credit_balance, o.credit_reserved) IS DISTINCT FROM (coalesce(l.balance, 0), coalesce(l.reserved, 0))
 ORDER BY o.id
""")


async def _lock_org(db: Db, org_id: str) -> Balance:
    row = (await db.execute(_LOCK_ORG, {"org_id": org_id})).one_or_none()
    if row is None:
        raise UnknownOrg(org_id)
    return Balance(balance=row.credit_balance, reserved=row.credit_reserved)


async def _post(db: Db, org_id: str, entry: _Entry) -> bool:
    """Insert one ledger row. False when its dedupe key is already in the ledger."""
    return (await db.execute(_POST, entry.model_dump() | {"org_id": org_id})).first() is not None


async def _apply(db: Db, org_id: str, entries: Sequence[_Entry], *, reserved: int) -> None:
    """Ledger rows and the totals they move, under the org lock the caller holds."""
    for entry in entries:
        if not await _post(db, org_id, entry):
            raise LedgerConflict(f"ledger row {entry.dedupe_key} of {org_id} already exists")
    moved = {"org_id": org_id, "balance": sum(entry.delta for entry in entries), "reserved": reserved}
    await db.execute(_MOVE, moved)


async def balance(db: Db, org_id: str) -> Balance:
    row = (await db.execute(_BALANCE, {"org_id": org_id})).one_or_none()
    if row is None:
        raise UnknownOrg(org_id)
    return Balance(balance=row.credit_balance, reserved=row.credit_reserved)


async def grant(
    db: Db,
    org_id: str,
    amount: int,
    *,
    reason: str = "",
    dedupe_key: str | None = None,
    actor_type: str = "operator",
    actor_id: str | None = None,
) -> bool:
    """Add credits. False when `dedupe_key` was already granted: nothing is added a second time."""
    if amount <= 0:
        raise ValueError("A grant must be a positive number of credits")
    await _lock_org(db, org_id)
    entry = _Entry(
        delta=amount, kind="grant", reason=reason, dedupe_key=dedupe_key, actor_type=actor_type, actor_id=actor_id
    )
    if not await _post(db, org_id, entry):
        return False
    await db.execute(_MOVE, {"org_id": org_id, "balance": amount, "reserved": 0})
    return True


_POST_CHARGE = text("""
INSERT INTO credit_ledger (org_id, delta, kind, metric, units, unit_cost, ref_type, ref_id, dedupe_key,
                           actor_type, actor_id)
VALUES (:org_id, :delta, 'charge', 'enrich', 1, :cost, 'enrich', :domain, :dedupe_key, :actor_type, :actor_id)
ON CONFLICT (org_id, dedupe_key) WHERE dedupe_key IS NOT NULL DO NOTHING
RETURNING id
""")

# One statement that cannot overdraw: no row when the balance is short.
_SPEND = text("""
UPDATE orgs SET credit_balance = credit_balance - :cost, updated_at = now()
 WHERE id = :org_id AND credit_balance >= :cost
RETURNING credit_balance
""")


async def charge_enrich(
    db: Db, org_id: str, domain: str, *, cost: int, day: date, actor_type: str = "api_key", actor_id: str | None = None
) -> int:
    """Charge one single-record lookup. Returns what was charged: 0 when this org was
    charged for the domain already that UTC day, or when a lookup costs nothing.

    Raises InsufficientCredits when a concurrent request spent the credits; the caller's
    transaction then rolls the ledger row back."""
    if cost <= 0:
        return 0
    row = {"org_id": org_id, "delta": -cost, "cost": cost, "domain": domain, "dedupe_key": f"enrich:{domain}:{day.isoformat()}",
           "actor_type": actor_type, "actor_id": actor_id}  # fmt: skip
    if (await db.execute(_POST_CHARGE, row)).first() is None:
        return 0
    if (await db.execute(_SPEND, {"org_id": org_id, "cost": cost})).first() is None:
        raise InsufficientCredits((await balance(db, org_id)).balance, cost)
    return cost


_POST_DRAFT = text("""
INSERT INTO credit_ledger (org_id, delta, kind, metric, units, unit_cost, ref_type, ref_id, dedupe_key,
                           actor_type, actor_id)
VALUES (:org_id, :delta, 'charge', 'draft', 1, :cost, 'lead', :lead_id, :dedupe_key, :actor_type, :actor_id)
ON CONFLICT (org_id, dedupe_key) WHERE dedupe_key IS NOT NULL DO NOTHING
RETURNING id
""")


async def charge_draft(
    db: Db, org_id: str, lead_id: str, *, cost: int, request_id: str, actor_type: str = "api_key", actor_id: str | None = None
) -> int:
    """Charge one drafted email (`POST /leads/{id}/draft`). Returns what was charged: 0 when a draft
    costs nothing or this request was charged already. Raises InsufficientCredits as `charge_enrich`."""
    if cost <= 0:
        return 0
    row = {"org_id": org_id, "delta": -cost, "cost": cost, "lead_id": lead_id, "dedupe_key": f"draft:{request_id}",
           "actor_type": actor_type, "actor_id": actor_id}  # fmt: skip
    if (await db.execute(_POST_DRAFT, row)).first() is None:
        return 0
    if (await db.execute(_SPEND, {"org_id": org_id, "cost": cost})).first() is None:
        raise InsufficientCredits((await balance(db, org_id)).balance, cost)
    return cost


async def grant_signup(db: Db, org_id: str, user_id: str, amount: int | None = None) -> bool:
    """The starting credits of the org a sign-up created: once per signing-up user."""
    amount = CreditSettings().signup_credits if amount is None else amount
    if amount == 0:
        return False
    return await grant(db, org_id, amount, reason="signup", dedupe_key=f"signup:{user_id}", actor_type="system")


async def reserve(db: Db, org_id: str, search_id: str, amount: int | None = None, *, minimum: int = 1) -> int:
    """Hold `min(amount, balance)` for a search and return it; `amount` None holds the whole balance.

    Raises InsufficientCredits when the balance is below `minimum`. It cannot overdraw: the balance
    is read under the org row lock, and `orgs.credit_balance >= 0` is checked by the table.
    """
    held = await _lock_org(db, org_id)
    if held.balance < minimum:
        raise InsufficientCredits(held.balance, minimum)
    taken = held.balance if amount is None else min(amount, held.balance)
    if taken <= 0:
        return 0
    entry = _Entry(delta=-taken, kind="reserve", search_id=search_id, dedupe_key=f"reserve:{search_id}")
    await _apply(db, org_id, [entry], reserved=taken)
    return taken


async def reserve_search(
    db: Db,
    org_id: str,
    search_id: str,
    *,
    scoring: bool = False,
    verifying: bool = False,
    finding: bool = False,
    limit: int | None = None,
    budget: int | None = None,
    costs: Costs | None = None,
) -> Reservation:
    """Reserve for a search at submit, before its row is inserted in the same transaction.

    Raises BudgetTooSmall (422) or InsufficientCredits (402).
    """
    costs = costs or load_costs()
    unit = costs.unit(scoring=scoring, verifying=verifying, finding=finding)
    if budget is not None and budget < unit:
        raise BudgetTooSmall(budget, unit)
    amount = await reserve(db, org_id, search_id, wanted(unit, limit, budget), minimum=unit) if unit else 0
    breakdown = {
        "costs": costs.model_dump(),
        "unit": unit,
        "claim_per_lead": costs.claim_per_lead(scoring=scoring),
    }
    return Reservation(amount=amount, limit=affordable_limit(amount, unit, limit), breakdown=breakdown)


async def trim_reservation(db: Db, search_id: str, leads: int) -> int:
    """After discovery: lower the reservation to what `leads` leads can cost and return what was released.

    Also makes the lead-level claim: each lead's own cost and its score. What is left unclaimed is
    the pooled allowance of the per-address stages, which they draw on through `claim`.
    A second call for the same search changes nothing.
    """
    row = (await db.execute(_LOCK_SEARCH, {"search_id": search_id})).one_or_none()
    breakdown = (row.credits_breakdown or {}) if row else {}
    if row is None or row.credits_spent is not None or "trimmed" in breakdown or "unit" not in breakdown:
        return 0
    reserved = min(row.credits_reserved, leads * breakdown["unit"])
    released = row.credits_reserved - reserved
    claimed = min(reserved, leads * breakdown["claim_per_lead"])
    trimmed = {"trimmed": {"leads": leads, "released": released}}
    await db.execute(
        _TRIM, {"search_id": search_id, "reserved": reserved, "claimed": claimed, "trimmed": json.dumps(trimmed)}
    )
    if released:
        await _lock_org(db, row.org_id)
        entry = _Entry(delta=released, kind="adjust", search_id=search_id, dedupe_key=f"trim:{search_id}")
        await _apply(db, row.org_id, [entry], reserved=-released)
    return released


async def claim(db: Db, search_id: str, metric: str, units: int) -> bool:
    """The budget gate: take `units` of `metric` from the search's reservation, or nothing.

    False: the pool is used up, or the search is settled; skip the chargeable step. A claim is not
    handed back, so it can only make a search do less, never charge more.
    """
    if units < 0:
        raise ValueError("A claim cannot be negative")
    if units == 0:
        return True
    costs = load_costs()
    asked = {"search_id": search_id, "units": units, "cost": f"per_{metric}", "default_cost": costs.of(metric)}
    return (await db.execute(_CLAIM, asked)).first() is not None


async def _facts(db: Db, search_id: str, created_at) -> Units:
    low = ids.time_prefix("lead", created_at)
    row = (await db.execute(_FACTS, {"search_id": search_id, "low": low, "high": low + "~"})).one()
    return Units(
        lead=row.lead, scored_lead=row.scored_lead, verified_email=row.verified_email, found_email=row.found_email
    )


async def settle_search(db: Db, search_id: str) -> Settlement | None:
    """Release a search's reservation and charge what its stored results cost, once.

    None when the search is already settled or does not exist. Call it in the transaction that
    sets the terminal status; the scheduler's `settle_unsettled` calls it again for any that was missed.
    """
    row = (await db.execute(_LOCK_SEARCH, {"search_id": search_id})).one_or_none()
    if row is None or row.credits_spent is not None:
        return None
    breakdown = row.credits_breakdown or {}
    costs = Costs.model_validate(breakdown["costs"]) if "costs" in breakdown else load_costs()
    reserved = row.credits_reserved
    # A search cancelled with its results discarded pays only for what cost the platform money.
    lines = charge(costs, await _facts(db, search_id, row.created_at), cap=reserved,
                   charge_leads=row.cancel_keep_results is not False)  # fmt: skip
    spent = sum(line.credits for line in lines)
    if reserved and uncapped(lines) > spent:
        logger.error("search %s: results cost %s, above its reservation of %s", search_id, uncapped(lines), reserved)
    if reserved:
        await _lock_org(db, row.org_id)
        release = _Entry(delta=reserved, kind="release", search_id=search_id, dedupe_key=f"release:{search_id}")
        charges = [
            _Entry(
                delta=-line.credits, kind="settle", metric=line.metric, units=line.units, unit_cost=line.unit_cost,
                search_id=search_id, dedupe_key=f"settle:{search_id}:{line.metric}",
            )
            for line in lines if line.credits
        ]  # fmt: skip
        await _apply(db, row.org_id, [release, *charges], reserved=-reserved)
    settled = {"lines": [line.model_dump() for line in lines]}
    await db.execute(_SETTLED, {"search_id": search_id, "spent": spent, "settled": json.dumps(settled)})
    await usage.record_settlement(db, row.org_id, lines, spent)
    return Settlement(search_id=search_id, org_id=row.org_id, reserved=reserved, spent=spent, lines=lines)


async def unsettled_searches(
    db: Db, *, older_than: timedelta = timedelta(minutes=2), batch: int = SETTLE_BATCH
) -> list[str]:
    """Ended searches nobody settled: their finalize died between the status and the ledger."""
    return list((await db.execute(_UNSETTLED, {"age": older_than, "batch": batch})).scalars())


async def verify_balances(db: Db, org_id: str | None = None) -> list[Drift]:
    """Recompute every org's totals from the ledger and return the orgs that differ. Corrects nothing."""
    return [Drift(**row._mapping) for row in await db.execute(_DRIFT, {"org_id": org_id})]
