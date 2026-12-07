"""`exports` rows and the leads an export file is written from.

The state of an `export.build` task is its `exports` row. The API inserts and reads rows; the worker
claims, builds and finishes one; the scheduler re-sends builds that stalled and expires old files.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import Row, func, literal, select, text, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from prospektor.core import ids
from prospektor.core.export_file import ExportContact, ExportLead, ExportSource
from prospektor.db import models
from prospektor.storage.lead_selection import CONTACTS, LEADS, SOURCES, Selection, selection_conditions
from prospektor.storage.leads import mail_of

EXPORTS = models.Export.__table__
SEARCHES = models.Search.__table__
USERS = models.User.__table__

OPEN = ("queued", "running")
FILE_TTL = timedelta(days=7)
_LAST_POSITION = 2**31 - 1
_SAME_NAMED = (
    "id", "search_id", "place_key", "name", "category", "address", "locality", "postcode", "region", "country",
    "lat", "lng", "website", "domain", "confidence", "crawl_status", "icp_score", "icp_reasons", "icp_signals",
    "outreach_angle", "outreach_opener", "created_at", "core_source",
)  # fmt: skip

# Held to the end of the build's transaction; a worker that dies releases it with its connection.
_BUILD_LOCK = text("SELECT pg_try_advisory_xact_lock(hashtextextended('export.build:' || CAST(:export_id AS text), 0))")


def _mine(org_id: str, export_id: str) -> list[Any]:
    return [EXPORTS.c.id == export_id, EXPORTS.c.org_id == org_id]


async def create(
    session: AsyncSession,
    org_id: str,
    *,
    selection: Selection,
    file_format: str,
    columns: Sequence[str] | None,
    exclude_sources: Sequence[str],
    actor_type: str,
    actor_id: str | None,
) -> Row:
    created = await session.execute(
        insert(EXPORTS)
        .values(
            id=ids.new_id("exp"),
            org_id=org_id,
            format=file_format,
            selection=selection.stored(),
            columns=list(columns) if columns else None,
            exclude_sources=list(exclude_sources),
            actor_type=actor_type,
            actor_id=actor_id,
        )
        .returning(EXPORTS)
    )
    return created.one()


async def get(session: AsyncSession, org_id: str, export_id: str) -> Row | None:
    return (await session.execute(select(EXPORTS).where(*_mine(org_id, export_id)))).one_or_none()


async def page(
    session: AsyncSession,
    org_id: str,
    *,
    search_id: str | None = None,
    list_id: str | None = None,
    before_id: str | None = None,
    limit: int,
) -> list[Row]:
    """Newest first: an `exp_` id sorts by its time."""
    conditions = [EXPORTS.c.org_id == org_id]
    if search_id is not None:
        conditions.append(EXPORTS.c.selection["search_id"].astext == search_id)
    if list_id is not None:
        conditions.append(EXPORTS.c.selection["list_id"].astext == list_id)
    if before_id is not None:
        conditions.append(EXPORTS.c.id < before_id)
    found = await session.execute(select(EXPORTS).where(*conditions).order_by(EXPORTS.c.id.desc()).limit(limit))
    return list(found.all())


async def delete(session: AsyncSession, org_id: str, export_id: str) -> bool:
    deleted = await session.execute(EXPORTS.delete().where(*_mine(org_id, export_id)).returning(EXPORTS.c.id))
    return deleted.first() is not None


async def search_status(session: AsyncSession, org_id: str, search_id: str) -> str | None:
    found = await session.execute(
        select(SEARCHES.c.status).where(SEARCHES.c.id == search_id, SEARCHES.c.org_id == org_id)
    )
    return found.scalar_one_or_none()


async def email_verified(session: AsyncSession, user_id: str) -> bool:
    found = await session.execute(select(USERS.c.email_verified_at).where(USERS.c.id == user_id))
    return found.scalar_one_or_none() is not None


async def claim(session: AsyncSession, org_id: str, export_id: str) -> Row | None:
    """Mark the export `running`. None when it is finished, failed, expired or gone: nothing to build."""
    claimed = await session.execute(
        EXPORTS.update()
        .where(*_mine(org_id, export_id), EXPORTS.c.status.in_(OPEN))
        .values(status="running")
        .returning(EXPORTS)
    )
    return claimed.one_or_none()


async def lock_build(session: AsyncSession, org_id: str, export_id: str) -> bool:
    """The one builder of this export for the rest of the transaction.

    False when another delivery of the message is building it now, or finished it since the claim.
    """
    if not (await session.execute(_BUILD_LOCK, {"export_id": export_id})).scalar_one():
        return False
    status = await session.execute(select(EXPORTS.c.status).where(*_mine(org_id, export_id)))
    return status.scalar_one_or_none() == "running"


async def finish(
    session: AsyncSession, org_id: str, export_id: str, *, row_count: int, size_bytes: int, object_key: str, now: datetime
) -> bool:
    """False when the row was deleted while the file was written: the caller removes the file."""
    finished = await session.execute(
        EXPORTS.update()
        .where(*_mine(org_id, export_id), EXPORTS.c.status == "running")
        .values(
            status="done",
            row_count=row_count,
            size_bytes=size_bytes,
            object_key=object_key,
            error=None,
            finished_at=now,
            expires_at=now + FILE_TTL,
        )
        .returning(EXPORTS.c.id)
    )
    return finished.first() is not None


async def fail(session: AsyncSession, org_id: str, export_id: str, error: str, now: datetime) -> None:
    await session.execute(
        EXPORTS.update()
        .where(*_mine(org_id, export_id), EXPORTS.c.status.in_(OPEN))
        .values(status="failed", error=error[:500], finished_at=now)
    )


@dataclass(frozen=True)
class Stalled:
    resend: list[tuple[str, str]]  # (org_id, export_id)
    failed: int


async def sweep_open(session: AsyncSession, now: datetime, *, resend_after: timedelta, fail_after: timedelta) -> Stalled:
    """The scheduler's `resend_exports`, across orgs: fail builds open too long, name the rest to re-send."""
    failed = await session.execute(
        EXPORTS.update()
        .where(EXPORTS.c.status.in_(OPEN), EXPORTS.c.created_at < now - fail_after)
        .values(status="failed", error="The export did not finish in time.", finished_at=now)
        .returning(EXPORTS.c.id)
    )
    stalled = await session.execute(
        select(EXPORTS.c.org_id, EXPORTS.c.id)
        .where(EXPORTS.c.status.in_(OPEN), EXPORTS.c.created_at < now - resend_after)
        .order_by(EXPORTS.c.created_at)
    )
    return Stalled(resend=[(row.org_id, row.id) for row in stalled], failed=len(failed.all()))


async def due_for_expiry(session: AsyncSession, now: datetime, limit: int) -> list[Row]:
    found = await session.execute(
        select(EXPORTS.c.org_id, EXPORTS.c.id)
        .where(EXPORTS.c.status == "done", EXPORTS.c.expires_at < now)
        .order_by(EXPORTS.c.expires_at)
        .limit(limit)
    )
    return list(found.all())


async def mark_expired(session: AsyncSession, export_ids: Sequence[str], now: datetime) -> int:
    if not export_ids:
        return 0
    expired = await session.execute(
        EXPORTS.update()
        .where(EXPORTS.c.id.in_(export_ids), EXPORTS.c.status == "done", EXPORTS.c.expires_at < now)
        .values(status="expired", object_key=None)
        .returning(EXPORTS.c.id)
    )
    return len(expired.all())


Position = tuple[int, str]


def _contact(row: Row) -> ExportContact:
    return ExportContact(
        value=row.value,
        source=row.source,
        page=row.page_url,
        confirmed=row.confirmed_on_site,
        kind=row.email_kind,
        mx=row.mx,
        verification=row.verification,
        fetched_at=row.fetched_at,
        key_owner=row.key_scope,
        verified_at=row.verified_at,
        via_source=row.via_source,
    )


def _lead(row: Row, contacts: list[Row], sources: list[Row]) -> ExportLead:
    by_kind: dict[str, list[Row]] = {"phone": [], "email": [], "social": []}
    for contact in contacts:
        by_kind.setdefault(contact.kind, []).append(contact)
    restricted = [r.source for r in (*contacts, *sources) if r.key_scope == "customer"]
    return ExportLead(
        **{name: getattr(row, name) for name in _SAME_NAMED},
        phones=[_contact(contact) for contact in by_kind["phone"]],
        emails=[_contact(contact) for contact in by_kind["email"]],
        socials=list(dict.fromkeys(contact.value for contact in by_kind["social"])),
        sources=[
            ExportSource(source=s.source, source_id=s.source_record_id, fetched_at=s.fetched_at, key_owner=s.key_scope)
            for s in sources
        ],
        data_tags=sorted(set(restricted)),
        mail=mail_of(getattr(row, "attributes", None)),
    )


async def read_leads(
    session: AsyncSession, org_id: str, selection: Selection, *, after: Position | None, limit: int
) -> tuple[list[ExportLead], Position | None]:
    """One batch of the selection's leads with their contacts and sources, and where the next batch starts.

    Suppression is not applied here: pass the batch through `suppression_store.visible_leads`.
    """
    # A single search is exported in its own order (best first); anything else by lead id.
    ranked = selection.one_search is not None
    rank = func.coalesce(LEADS.c.position, _LAST_POSITION) if ranked else literal(0)
    conditions = selection_conditions(org_id, selection)
    if after is not None and ranked:
        conditions.append(tuple_(rank, LEADS.c.id) > tuple_(*after))
    elif after is not None:
        conditions.append(LEADS.c.id > after[1])
    order = (rank, LEADS.c.id) if ranked else (LEADS.c.id,)
    found = await session.execute(
        select(LEADS, rank.label("export_rank")).where(*conditions).order_by(*order).limit(limit)
    )
    rows = found.all()
    if not rows:
        return [], None
    lead_ids = [row.id for row in rows]
    contacts: dict[str, list[Row]] = {lead_id: [] for lead_id in lead_ids}
    for contact in await session.execute(
        select(CONTACTS)
        .where(CONTACTS.c.org_id == org_id, CONTACTS.c.lead_id.in_(lead_ids))
        .order_by(CONTACTS.c.lead_id, CONTACTS.c.kind, CONTACTS.c.rank, CONTACTS.c.source)
    ):
        contacts[contact.lead_id].append(contact)
    sources: dict[str, list[Row]] = {lead_id: [] for lead_id in lead_ids}
    for source in await session.execute(
        select(SOURCES)
        .where(SOURCES.c.org_id == org_id, SOURCES.c.lead_id.in_(lead_ids))
        .order_by(SOURCES.c.lead_id, SOURCES.c.source, SOURCES.c.source_record_id)
    ):
        sources[source.lead_id].append(source)
    leads = [_lead(row, contacts[row.id], sources[row.id]) for row in rows]
    return leads, (rows[-1].export_rank, rows[-1].id)
