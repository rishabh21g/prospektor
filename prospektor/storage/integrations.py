"""The integration tables: connections, field mappings, runs, items and links.

Every statement names the org. Credentials pass through here sealed; nothing in this module opens one.
"""

from collections.abc import Sequence
from datetime import date, datetime
from typing import Any

from sqlalchemy import Row, func, literal, select, text, tuple_
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.ext.asyncio import AsyncSession

from prospektor.core import ids
from prospektor.core.crypto import Sealed
from prospektor.db import models
from prospektor.integrations.provider import MappingRule
from prospektor.storage.lead_selection import Selection, matching_ids

CONNECTIONS = models.Connection.__table__
MAPPINGS = models.FieldMapping.__table__
RUNS = models.SyncRun.__table__
ITEMS = models.SyncItem.__table__
LINKS = models.SyncLink.__table__
LEADS = models.Lead.__table__

OPEN_RUNS = ("queued", "running", "paused")
WRITTEN = ("created", "updated", "unchanged")
# Not sent again by a retried batch.
SETTLED = (*WRITTEN, "skipped", "unknown")
_COUNTERS = {"created": "created_count", "updated": "updated_count", "unchanged": "unchanged_count",
             "skipped": "skipped_count", "failed": "failed_count"}  # fmt: skip

# One batch of one connection at a time, for the rest of the transaction.
_PUSH_LOCK = text(
    "SELECT pg_try_advisory_xact_lock(hashtextextended('sync.push:' || CAST(:org_id AS text) || ':' || CAST(:connection_id AS text), 0))"
)


def _own(table: Any, org_id: str, row_id: str) -> list[Any]:
    return [table.c.id == row_id, table.c.org_id == org_id]


# Connections


async def add_connection(
    session: AsyncSession,
    org_id: str,
    connection_id: str,
    *,
    provider: str,
    label: str,
    auth_kind: str,
    capabilities: Sequence[str],
    account_id: str,
    account_name: str | None,
    scopes: Sequence[str],
    sealed: Sealed,
    expires_at: datetime | None,
    settings: dict[str, Any],
    created_by: str | None,
    hint: str | None = None,
    acknowledgement: dict[str, Any] | None = None,
) -> Row:
    """A new connection. `hint` is the tail of a pasted secret; an OAuth connection has none."""
    values = {
        "label": label, "auth_kind": auth_kind, "capabilities": list(capabilities),
        "external_account_name": account_name, "scopes": list(scopes), "credentials_enc": sealed.blob,
        "credentials_key_id": sealed.key_id, "access_expires_at": expires_at, "credentials_hint": hint,
        "acknowledgement": acknowledgement,
    }  # fmt: skip
    created = await session.execute(
        insert(CONNECTIONS)
        .values(
            id=connection_id, org_id=org_id, provider=provider, external_account_id=account_id,
            settings=settings, created_by=created_by, last_validated_at=func.now(), **values,
        )  # fmt: skip
        .returning(CONNECTIONS)
    )
    return created.one()


async def live_connection_of(session: AsyncSession, org_id: str, provider: str, account_id: str) -> Row | None:
    found = await session.execute(
        select(CONNECTIONS).where(
            CONNECTIONS.c.org_id == org_id,
            CONNECTIONS.c.provider == provider,
            CONNECTIONS.c.external_account_id == account_id,
            CONNECTIONS.c.status != "disconnected",
        )
    )
    return found.one_or_none()


async def get_connection(session: AsyncSession, org_id: str, connection_id: str, *, lock: bool = False) -> Row | None:
    query = select(CONNECTIONS).where(*_own(CONNECTIONS, org_id, connection_id))
    return (await session.execute(query.with_for_update() if lock else query)).one_or_none()


async def list_connections(session: AsyncSession, org_id: str, providers: Sequence[str]) -> list[Row]:
    found = await session.execute(
        select(CONNECTIONS)
        .where(CONNECTIONS.c.org_id == org_id, CONNECTIONS.c.provider.in_(providers))
        .order_by(CONNECTIONS.c.created_at.desc(), CONNECTIONS.c.id)
    )
    return list(found.all())


async def set_credentials(
    session: AsyncSession, org_id: str, connection_id: str, sealed: Sealed, expires_at: datetime | None, *, version: int
) -> bool:
    """Store a refreshed token set. False when another refresh got there first."""
    stored = await session.execute(
        CONNECTIONS.update()
        .where(*_own(CONNECTIONS, org_id, connection_id), CONNECTIONS.c.credentials_version == version)
        .where(CONNECTIONS.c.status != "disconnected")
        .values(
            credentials_enc=sealed.blob, credentials_key_id=sealed.key_id, access_expires_at=expires_at,
            credentials_version=version + 1, status="active", last_error_code=None, consecutive_failures=0,
            updated_at=func.now(),
        )  # fmt: skip
        .returning(CONNECTIONS.c.id)
    )
    return stored.first() is not None


async def reconnect(
    session: AsyncSession,
    org_id: str,
    connection_id: str,
    sealed: Sealed,
    expires_at: datetime | None,
    scopes: Sequence[str],
    hint: str | None = None,
) -> None:
    await session.execute(
        CONNECTIONS.update()
        .where(*_own(CONNECTIONS, org_id, connection_id), CONNECTIONS.c.status != "disconnected")
        .values(
            credentials_enc=sealed.blob, credentials_key_id=sealed.key_id, access_expires_at=expires_at,
            credentials_version=CONNECTIONS.c.credentials_version + 1, scopes=list(scopes), status="active",
            last_error_code=None, last_error_at=None, consecutive_failures=0, last_validated_at=func.now(),
            updated_at=func.now(), credentials_hint=hint,
        )  # fmt: skip
    )


async def needs_reauth(session: AsyncSession, org_id: str, connection_id: str, code: str) -> None:
    await session.execute(
        CONNECTIONS.update()
        .where(*_own(CONNECTIONS, org_id, connection_id), CONNECTIONS.c.status == "active")
        .values(status="needs_reauth", last_error_code=code, last_error_at=func.now(), updated_at=func.now())
    )


async def touch(session: AsyncSession, org_id: str, connection_id: str, *, validated: bool = False) -> None:
    values: dict[str, Any] = {"last_used_at": func.now()}
    if validated:
        values |= {"last_validated_at": func.now(), "last_error_code": None, "consecutive_failures": 0}
    await session.execute(CONNECTIONS.update().where(*_own(CONNECTIONS, org_id, connection_id)).values(**values))


async def update_connection(
    session: AsyncSession, org_id: str, connection_id: str, *, label: str | None, settings: dict[str, Any] | None
) -> Row | None:
    values: dict[str, Any] = {"updated_at": func.now()}
    if label is not None:
        values["label"] = label
    if settings is not None:
        values["settings"] = CONNECTIONS.c.settings.op("||")(literal(settings, JSONB))
    changed = await session.execute(
        CONNECTIONS.update()
        .where(*_own(CONNECTIONS, org_id, connection_id), CONNECTIONS.c.status != "disconnected")
        .values(**values)
        .returning(CONNECTIONS)
    )
    return changed.one_or_none()


SUBMISSIONS_USED = "submissions_used"


async def add_submissions(session: AsyncSession, org_id: str, connection_id: str, count: int) -> None:
    """Count what a capped target was sent, in the transaction that records the results."""
    used = func.coalesce(CONNECTIONS.c.settings[SUBMISSIONS_USED].as_integer(), 0) + count
    counted = func.jsonb_build_object(SUBMISSIONS_USED, used)
    await session.execute(
        CONNECTIONS.update().where(*_own(CONNECTIONS, org_id, connection_id)).values(settings=CONNECTIONS.c.settings.op("||")(counted))
    )


async def move_account(session: AsyncSession, org_id: str, connection_id: str, account_id: str) -> None:
    """Point a connection at the new account its new secret opens. Its count starts again."""
    fresh = func.jsonb_build_object(SUBMISSIONS_USED, 0)
    await session.execute(
        CONNECTIONS.update()
        .where(*_own(CONNECTIONS, org_id, connection_id), CONNECTIONS.c.status != "disconnected")
        .values(external_account_id=account_id, settings=CONNECTIONS.c.settings.op("||")(fresh), updated_at=func.now())
    )


async def disconnect(session: AsyncSession, org_id: str, connection_id: str) -> bool:
    """What a disconnect deletes: the credentials, the mapping, every vendor id. History stays."""
    gone = await session.execute(
        CONNECTIONS.update()
        .where(*_own(CONNECTIONS, org_id, connection_id), CONNECTIONS.c.status != "disconnected")
        .values(
            status="disconnected", credentials_enc=None, credentials_key_id=None, credentials_hint=None,
            access_expires_at=None, disconnected_at=func.now(), updated_at=func.now(),
        )  # fmt: skip
        .returning(CONNECTIONS.c.id)
    )
    if gone.first() is None:
        return False
    scope = lambda table: (table.c.org_id == org_id, table.c.connection_id == connection_id)  # noqa: E731
    await session.execute(MAPPINGS.delete().where(*scope(MAPPINGS)))
    await session.execute(LINKS.delete().where(*scope(LINKS)))
    await session.execute(
        ITEMS.update().where(*scope(ITEMS)).values(external_id=None, external_url=None, error_detail=None)
    )
    await session.execute(
        RUNS.update().where(*scope(RUNS), RUNS.c.status.in_(OPEN_RUNS)).values(status="cancelled", finished_at=func.now())
    )
    return True


# Field mappings


def _rule(row: Row) -> MappingRule:
    return MappingRule(
        object_kind=row.object_kind, target_field=row.target_field, target_label=row.target_label,
        target_type=row.target_type or "string", source_field=row.source_field, constant_value=row.constant_value,
        transform=row.transform, write_policy=row.write_policy, create_in_target=row.create_in_target,
        enabled=row.enabled, options=tuple(row.options),
    )  # fmt: skip


async def mapping_rows(session: AsyncSession, org_id: str, connection_id: str) -> list[Row]:
    found = await session.execute(
        select(MAPPINGS)
        .where(MAPPINGS.c.org_id == org_id, MAPPINGS.c.connection_id == connection_id)
        .order_by(MAPPINGS.c.object_kind, MAPPINGS.c.position, MAPPINGS.c.id)
    )
    return list(found.all())


async def mappings(session: AsyncSession, org_id: str, connection_id: str) -> list[MappingRule]:
    return [_rule(row) for row in await mapping_rows(session, org_id, connection_id)]


async def replace_mappings(
    session: AsyncSession, org_id: str, connection_id: str, rules: Sequence[MappingRule], *, is_default: bool
) -> None:
    await session.execute(MAPPINGS.delete().where(MAPPINGS.c.org_id == org_id, MAPPINGS.c.connection_id == connection_id))
    if not rules:
        return
    await session.execute(
        insert(MAPPINGS),
        [
            rule.model_dump() | {"options": list(rule.options), "org_id": org_id, "connection_id": connection_id,
                                 "is_default": is_default, "position": position}  # fmt: skip
            for position, rule in enumerate(rules)
        ],
    )


# Runs


async def create_run(
    session: AsyncSession,
    org_id: str,
    connection_id: str,
    *,
    trigger: str,
    selection: dict[str, Any],
    options: dict[str, Any],
    mapping: Sequence[MappingRule],
    idempotency_key: str | None,
    created_by: str | None,
    parent_run_id: str | None = None,
) -> tuple[Row, bool]:
    """The run, and whether this call made it: a repeated `Idempotency-Key` returns the first one."""
    made = await session.execute(
        insert(RUNS)
        .values(
            id=ids.new_id("sync"), org_id=org_id, connection_id=connection_id, kind="push", trigger=trigger,
            search_id=selection.get("search_id"), list_id=selection.get("list_id"), selection=selection,
            options=options, mapping_snapshot=[rule.model_dump(mode="json") for rule in mapping],
            idempotency_key=idempotency_key, created_by=created_by, parent_run_id=parent_run_id,
        )  # fmt: skip
        .on_conflict_do_nothing(index_elements=["org_id", "idempotency_key"], index_where=text("idempotency_key IS NOT NULL"))
        .returning(RUNS)
    )
    row = made.one_or_none()
    if row is not None:
        return row, True
    first = await session.execute(select(RUNS).where(RUNS.c.org_id == org_id, RUNS.c.idempotency_key == idempotency_key))
    return first.one(), False


async def get_run(session: AsyncSession, org_id: str, run_id: str, *, lock: bool = False) -> Row | None:
    query = select(RUNS).where(*_own(RUNS, org_id, run_id))
    return (await session.execute(query.with_for_update() if lock else query)).one_or_none()


def _run_filters(
    org_id: str, connection_id: str | None, search_id: str | None, list_id: str | None, kind: str | None, statuses: Sequence[str] | None
) -> list[Any]:
    conditions = [RUNS.c.org_id == org_id]
    for column, value in ((RUNS.c.connection_id, connection_id), (RUNS.c.search_id, search_id), (RUNS.c.list_id, list_id), (RUNS.c.kind, kind)):
        if value is not None:
            conditions.append(column == value)
    if statuses:
        conditions.append(RUNS.c.status.in_(statuses))
    return conditions


async def list_runs(
    session: AsyncSession,
    org_id: str,
    *,
    connection_id: str | None = None,
    search_id: str | None = None,
    list_id: str | None = None,
    kind: str | None = None,
    statuses: Sequence[str] | None = None,
    before_id: str | None,
    limit: int,
) -> list[Row]:
    """Newest first: a `sync_` id sorts by its time."""
    conditions = _run_filters(org_id, connection_id, search_id, list_id, kind, statuses)
    if before_id is not None:
        conditions.append(RUNS.c.id < before_id)
    found = await session.execute(select(RUNS).where(*conditions).order_by(RUNS.c.id.desc()).limit(limit))
    return list(found.all())


async def count_runs(
    session: AsyncSession,
    org_id: str,
    *,
    connection_id: str | None = None,
    search_id: str | None = None,
    list_id: str | None = None,
    kind: str | None = None,
    statuses: Sequence[str] | None = None,
) -> int:
    conditions = _run_filters(org_id, connection_id, search_id, list_id, kind, statuses)
    return (await session.execute(select(func.count()).select_from(RUNS).where(*conditions))).scalar_one()


async def paused_runs(session: AsyncSession, org_id: str, connection_id: str) -> list[Row]:
    """The runs waiting for this connection's owner to reconnect."""
    found = await session.execute(
        select(RUNS)
        .where(RUNS.c.org_id == org_id, RUNS.c.connection_id == connection_id, RUNS.c.status == "paused")
        .order_by(RUNS.c.id)
    )
    return list(found.all())


async def set_run(session: AsyncSession, org_id: str, run_id: str, *, only_if: Sequence[str] = OPEN_RUNS, **values: Any) -> bool:
    changed = await session.execute(
        RUNS.update().where(*_own(RUNS, org_id, run_id), RUNS.c.status.in_(only_if)).values(**values).returning(RUNS.c.id)
    )
    return changed.first() is not None


async def lock_push(session: AsyncSession, org_id: str, connection_id: str) -> bool:
    return bool((await session.execute(_PUSH_LOCK, {"org_id": org_id, "connection_id": connection_id})).scalar_one())


async def count_items(session: AsyncSession, org_id: str, run_id: str) -> dict[str, int]:
    found = await session.execute(
        select(ITEMS.c.status, func.count()).where(ITEMS.c.org_id == org_id, ITEMS.c.run_id == run_id).group_by(ITEMS.c.status)
    )
    return {status: count for status, count in found}


async def tally(session: AsyncSession, org_id: str, run_id: str, *, batches_done: int | None = None, now: datetime) -> dict[str, int]:
    """Bring the run's counters level with its items: recounted, so a batch run twice counts once."""
    counts = await count_items(session, org_id, run_id)
    values: dict[str, Any] = {column: counts.get(status, 0) for status, column in _COUNTERS.items()}
    values |= {"total_items": sum(counts.values()), "heartbeat_at": now}
    if batches_done is not None:
        values["batches_done"] = batches_done
    await session.execute(RUNS.update().where(*_own(RUNS, org_id, run_id)).values(**values))
    return counts


# Items and links


async def add_items(session: AsyncSession, org_id: str, rows: Sequence[dict[str, Any]]) -> None:
    """Insert the planner's items for this org. A re-run of the planner adds nothing twice."""
    if rows:
        owned = [row | {"org_id": org_id} for row in rows]
        await session.execute(insert(ITEMS).on_conflict_do_nothing(constraint="sync_items_record_uq"), owned)


async def last_batch(session: AsyncSession, org_id: str, run_id: str) -> int | None:
    found = await session.execute(select(func.max(ITEMS.c.batch_no)).where(ITEMS.c.org_id == org_id, ITEMS.c.run_id == run_id))
    return found.scalar_one_or_none()


async def batch_items(session: AsyncSession, org_id: str, run_id: str, batch_no: int) -> list[Row]:
    """The batch's items still to send, companies before contacts. Settled items are never sent again."""
    found = await session.execute(
        select(ITEMS)
        .where(ITEMS.c.org_id == org_id, ITEMS.c.run_id == run_id, ITEMS.c.batch_no == batch_no)
        .where(ITEMS.c.status.not_in(SETTLED), ITEMS.c.retryable.is_not(False))
        .order_by(ITEMS.c.object_kind, ITEMS.c.id)
    )
    return list(found.all())


async def mark_sending(session: AsyncSession, org_id: str, item_ids: Sequence[int]) -> None:
    """The at-least-once marker: committed before the vendor is called."""
    await session.execute(
        ITEMS.update()
        .where(ITEMS.c.org_id == org_id, ITEMS.c.id.in_(item_ids))
        .values(status="sending", attempts=ITEMS.c.attempts + 1, updated_at=func.now())
    )


async def unmark_sending(session: AsyncSession, org_id: str, item_ids: Sequence[int]) -> None:
    """Back to `pending`: the target refused the call before taking anything, so these are still to send."""
    await session.execute(
        ITEMS.update()
        .where(ITEMS.c.org_id == org_id, ITEMS.c.id.in_(item_ids), ITEMS.c.status == "sending")
        .values(status="pending", updated_at=func.now())
    )


async def settle_item(session: AsyncSession, org_id: str, item_id: int, **values: Any) -> None:
    await session.execute(
        ITEMS.update().where(ITEMS.c.org_id == org_id, ITEMS.c.id == item_id).values(updated_at=func.now(), **values)
    )


async def fail_unsent(
    session: AsyncSession, org_id: str, run_id: str, batch_no: int, code: str, message: str, *, status: str = "failed"
) -> None:
    """A batch that could not be sent: its items fail and may be retried. `unknown` where the
    target may hold what it answered an error to."""
    await session.execute(
        ITEMS.update()
        .where(ITEMS.c.org_id == org_id, ITEMS.c.run_id == run_id, ITEMS.c.batch_no == batch_no)
        .where(ITEMS.c.status.in_(("pending", "sending")))
        .values(status=status, error_code=code, error_message=message[:300], retryable=True, updated_at=func.now())
    )


async def put_link(
    session: AsyncSession, org_id: str, item: Row, *, status: str, external_id: str | None, external_url: str | None,
    error_code: str | None = None,
) -> None:  # fmt: skip
    """The current link of a written record, in the transaction that records the item.
    `error_code` is how it was written where that says something, such as `matched_existing`."""
    values = {
        "external_id": external_id, "external_url": external_url, "payload_hash": item.payload_hash,
        "last_status": status, "last_error_code": error_code, "last_run_id": item.run_id, "synced_at": func.now(),
    }  # fmt: skip
    await session.execute(
        insert(LINKS)
        .values(
            connection_id=item.connection_id, org_id=org_id, object_kind=item.object_kind,
            record_key=item.record_key, object_key=item.object_key, **values,
        )  # fmt: skip
        .on_conflict_do_update(
            index_elements=["connection_id", "object_kind", "record_key", "object_key"],
            set_=values | {"external_id": func.coalesce(external_id, LINKS.c.external_id)},
        )
    )


Key = tuple[str, str, str]  # object_kind, record_key, object_key


async def links(session: AsyncSession, org_id: str, connection_id: str, keys: Sequence[Key]) -> dict[Key, Row]:
    if not keys:
        return {}
    found = await session.execute(
        select(LINKS)
        .where(LINKS.c.org_id == org_id, LINKS.c.connection_id == connection_id)
        .where(tuple_(LINKS.c.object_kind, LINKS.c.record_key, LINKS.c.object_key).in_(keys))
    )
    return {(row.object_kind, row.record_key, row.object_key): row for row in found}


async def list_items(
    session: AsyncSession,
    org_id: str,
    run_id: str,
    *,
    statuses: Sequence[str] | None,
    object_kind: str | None = None,
    after_id: int | None,
    limit: int,
) -> list[Row]:
    conditions = [ITEMS.c.org_id == org_id, ITEMS.c.run_id == run_id]
    if statuses:
        conditions.append(ITEMS.c.status.in_(statuses))
    if object_kind is not None:
        conditions.append(ITEMS.c.object_kind == object_kind)
    if after_id is not None:
        conditions.append(ITEMS.c.id > after_id)
    found = await session.execute(select(ITEMS).where(*conditions).order_by(ITEMS.c.id).limit(limit))
    return list(found.all())


async def retry_lead_ids(session: AsyncSession, org_id: str, run_id: str) -> list[str]:
    """The leads behind a run's failed and unknown items: what a retry sends again."""
    found = await session.execute(
        select(ITEMS.c.lead_id)
        .where(ITEMS.c.org_id == org_id, ITEMS.c.run_id == run_id, ITEMS.c.lead_id.is_not(None))
        .where(ITEMS.c.status.in_(("failed", "unknown")))
        .distinct()
        .order_by(ITEMS.c.lead_id)
    )
    return list(found.scalars())


async def count_selected(session: AsyncSession, org_id: str, selection: Selection) -> int:
    """How many leads a selection names: the most a push of it could send as one record each."""
    chosen = matching_ids(org_id, selection).subquery()
    return (await session.execute(select(func.count()).select_from(chosen))).scalar_one()


async def lead_names(session: AsyncSession, org_id: str, lead_ids: Sequence[str]) -> dict[str, str]:
    if not lead_ids:
        return {}
    found = await session.execute(select(LEADS.c.id, LEADS.c.name).where(LEADS.c.org_id == org_id, LEADS.c.id.in_(lead_ids)))
    return {row.id: row.name for row in found}


# Inbound: the day's pull run, the contacts a poll asks about, and what an event changes


def pull_key(connection_id: str, day: date) -> str:
    return f"pull:{connection_id}:{day.isoformat()}"


async def open_pull_run(session: AsyncSession, org_id: str, connection_id: str, day: date) -> tuple[Row, bool]:
    """The connection's inbound run of that day, and whether this call made it: one a day, whoever asks first."""
    key = pull_key(connection_id, day)
    made = await session.execute(
        insert(RUNS)
        .values(id=ids.new_id("sync"), org_id=org_id, connection_id=connection_id, kind="pull", trigger="scheduled", idempotency_key=key)
        .on_conflict_do_nothing(index_elements=["org_id", "idempotency_key"], index_where=text("idempotency_key IS NOT NULL"))
        .returning(RUNS)
    )
    row = made.one_or_none()
    if row is not None:
        return row, True
    first = await session.execute(select(RUNS).where(RUNS.c.org_id == org_id, RUNS.c.idempotency_key == key))
    return first.one(), False


def _pushed_contacts(org_id: str, connection_id: str, since: datetime) -> list[Any]:
    return [
        LINKS.c.org_id == org_id, LINKS.c.connection_id == connection_id, LINKS.c.object_kind == "contact",
        LINKS.c.external_id.is_not(None), LINKS.c.deleted_in_target_at.is_(None), LINKS.c.synced_at >= since,
    ]  # fmt: skip


async def count_pushed_contacts(session: AsyncSession, org_id: str, connection_id: str, *, since: datetime) -> int:
    counted = await session.execute(select(func.count()).select_from(LINKS).where(*_pushed_contacts(org_id, connection_id, since)))
    return counted.scalar_one()


async def pushed_contacts(
    session: AsyncSession, org_id: str, connection_id: str, *, since: datetime, offset: int, limit: int
) -> list[Row]:
    """A page of the contacts written since `since` that the target still holds, in a fixed order."""
    found = await session.execute(
        select(LINKS.c.record_key, LINKS.c.object_key, LINKS.c.external_id)
        .where(*_pushed_contacts(org_id, connection_id, since))
        .order_by(LINKS.c.record_key, LINKS.c.object_key)
        .offset(offset)
        .limit(limit)
    )
    return list(found.all())


def _of_external(org_id: str, connection_id: str, object_kind: str, external_id: str) -> list[Any]:
    return [
        LINKS.c.org_id == org_id, LINKS.c.connection_id == connection_id,
        LINKS.c.object_kind == object_kind, LINKS.c.external_id == external_id,
    ]  # fmt: skip


async def links_of_external(session: AsyncSession, org_id: str, connection_id: str, object_kind: str, external_id: str) -> list[Row]:
    """The link rows of a record in the target. One shared inbox is one contact there and a row per branch here."""
    found = await session.execute(
        select(LINKS).where(*_of_external(org_id, connection_id, object_kind, external_id)).order_by(LINKS.c.record_key, LINKS.c.object_key)
    )
    return list(found.all())


async def change_links_of_external(
    session: AsyncSession, org_id: str, connection_id: str, object_kind: str, external_id: str, changes: dict[str, Any]
) -> int:
    """Set columns on those rows: where the record went, or that it is gone. Returns how many rows."""
    changed = await session.execute(
        LINKS.update().where(*_of_external(org_id, connection_id, object_kind, external_id)).values(**changes).returning(LINKS.c.record_key)
    )
    return len(changed.all())
