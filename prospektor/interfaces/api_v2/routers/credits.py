"""Credits and usage: the balance, the ledger, the daily counters and the caller's limits."""

from datetime import UTC, date, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from prospektor.core import credits
from prospektor.core.principal import Principal
from prospektor.interfaces.api_v2.deps import DbSession, Org, get_resources, get_settings, require_scope
from prospektor.interfaces.api_v2.errors import validation_failed
from prospektor.interfaces.api_v2.limits import EXEMPT
from prospektor.interfaces.api_v2.pagination import binding_of, cut, decode_cursor, encode_cursor, invalid_cursor
from prospektor.interfaces.api_v2.resources import Resources
from prospektor.interfaces.api_v2.routers.searches import Quotas
from prospektor.interfaces.api_v2.schemas.credits import (
    Costs,
    CreditBalance,
    LedgerActor,
    LedgerEntry,
    LedgerPage,
    LimitClass,
    Limits,
    Usage,
    UsageRow,
)
from prospektor.interfaces.api_v2.settings import ApiSettings
from prospektor.storage import credit_reads, search_reads
from prospektor.storage.credit_reads import GROUPS, LedgerFilter

router = APIRouter(tags=["credits"])

Read = Annotated[Principal, Depends(require_scope("read"))]
MAX_USAGE_DAYS = 400
_LEDGER_FIELDS = ("id", "delta", "kind", "metric", "source", "units", "unit_cost", "search_id", "ref_type", "ref_id",
                  "reason", "created_at")  # fmt: skip


def _utc(when: datetime | None) -> datetime | None:
    return when.replace(tzinfo=UTC) if when is not None and when.tzinfo is None else when


@router.get("/credits")
async def get_credits(principal: Read, org: Org, session: DbSession) -> CreditBalance:
    """`balance` is what can be spent now: credits held by open searches are already out of it."""
    held = await credits.balance(session, org.org_id)
    return CreditBalance(balance=held.balance, reserved=held.reserved, costs=Costs(**credits.load_costs().model_dump()))


@router.get("/credits/ledger")
async def ledger(
    principal: Read,
    org: Org,
    session: DbSession,
    settings: Annotated[ApiSettings, Depends(get_settings)],
    kind: str | None = None,
    search_id: str | None = None,
    actor_id: str | None = None,
    since: Annotated[datetime | None, Query(alias="from")] = None,
    until: Annotated[datetime | None, Query(alias="to")] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
    cursor: Annotated[str | None, Query(max_length=2048)] = None,
) -> LedgerPage:
    """Newest first."""
    wanted = LedgerFilter(kind=kind, search_id=search_id, actor_id=actor_id, since=_utc(since), until=_utc(until))
    binding = binding_of(list="ledger", filter=wanted.model_dump(mode="json"))
    before = None
    if cursor:
        before = decode_cursor(settings.secret_bytes, cursor, binding).get("id")
        if not isinstance(before, int):
            raise invalid_cursor()
    rows, more = cut(await credit_reads.ledger_page(session, org.org_id, wanted, before=before, limit=limit + 1), limit)
    entries = [
        LedgerEntry(
            **{name: getattr(row, name) for name in _LEDGER_FIELDS},
            actor=LedgerActor(type=row.actor_type, id=row.actor_id),
        )
        for row in rows
    ]
    next_cursor = encode_cursor(settings.secret_bytes, {"id": rows[-1].id}, binding) if more else None
    return LedgerPage(data=entries, next_cursor=next_cursor)


def _names(text: str | None) -> list[str]:
    return [part.strip() for part in (text or "").split(",") if part.strip()]


@router.get("/usage")
async def usage(
    principal: Read,
    org: Org,
    session: DbSession,
    first: Annotated[date, Query(alias="from")],
    to: date,
    metric: str | None = None,
    group_by: str | None = None,
) -> Usage:
    """Daily counters summed per metric and per each dimension in `group_by`. Not the billing record."""
    groups = _names(group_by)
    unknown = sorted(set(groups) - set(GROUPS))
    if unknown:
        raise validation_failed({"group_by": f"unknown values {unknown}; known: {list(GROUPS)}"})
    if to < first or (to - first).days > MAX_USAGE_DAYS:
        raise validation_failed({"to": f"must be on or after `from`, and at most {MAX_USAGE_DAYS} days after it"})
    rows = await credit_reads.usage(session, org.org_id, first=first, last=to, metrics=_names(metric), group_by=groups)
    data = [
        UsageRow(
            metric=row.metric,
            value=int(row.value),
            est_cost_usd=float(row.est_cost_usd),
            # A dimension that does not apply is stored as '' and reads as null.
            **{name: getattr(row, name) or None for name in groups},
        )
        for row in rows
    ]
    return Usage(first=first, to=to, data=data)


@router.get("/limits")
async def limits(
    principal: Read,
    org: Org,
    session: DbSession,
    quotas: Quotas,
    resources: Annotated[Resources, Depends(get_resources)],
) -> Limits:
    """The limit classes in force, and how many searches the org may run and is running."""
    classes = [
        LimitClass(name=name, per=scope, rate_per_min=round(rate.per_second * 60, 4), burst=rate.burst)
        for name, scopes in resources.limits.classes.items()
        if name != EXEMPT
        for scope, rate in scopes.items()
    ]
    org_settings = await search_reads.org_settings(session, org.org_id)
    active = await search_reads.active_counts(session, org.org_id)
    return Limits(
        classes=classes,
        max_running_searches=int(org_settings.get("max_running_searches") or quotas.max_running_searches),
        running_searches=active.get("running", 0) + active.get("cancelling", 0),
    )
