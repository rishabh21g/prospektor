"""`org_sources`, and the `connections` row that holds a live source's key.

`org_sources` says whether an org uses a source, under which settings, and who accepted its
statement; it holds no credential. Every statement names the org.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import Row, func, literal, select
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.ext.asyncio import AsyncSession

from prospektor.core.crypto import Sealed
from prospektor.db import models
from prospektor.sources.enablement import OrgSourceState

ORG_SOURCES = models.OrgSource.__table__
CONNECTIONS = models.Connection.__table__

# One key per org and source: the connection is found again by this account id.
KEY_ACCOUNT = "key"
AUTH_KIND = "api_key"
PURGE_OPEN = ("queued", "running")


def _mine(org_id: str, source: str) -> tuple:
    return ORG_SOURCES.c.org_id == org_id, ORG_SOURCES.c.source == source


async def get(session: AsyncSession, org_id: str, source: str) -> Row | None:
    return (await session.execute(select(ORG_SOURCES).where(*_mine(org_id, source)))).one_or_none()


async def listed(session: AsyncSession, org_id: str) -> dict[str, Row]:
    found = await session.execute(select(ORG_SOURCES).where(ORG_SOURCES.c.org_id == org_id))
    return {row.source: row for row in found}


async def connection(session: AsyncSession, org_id: str, connection_id: str | None) -> Row | None:
    if connection_id is None:
        return None
    found = await session.execute(
        select(CONNECTIONS).where(CONNECTIONS.c.id == connection_id, CONNECTIONS.c.org_id == org_id)
    )
    return found.one_or_none()


async def connections(session: AsyncSession, org_id: str) -> dict[str, Row]:
    """The connection each of the org's sources points at, by source name."""
    found = await session.execute(
        select(ORG_SOURCES.c.source, CONNECTIONS)
        .join(CONNECTIONS, CONNECTIONS.c.id == ORG_SOURCES.c.connection_id)
        .where(ORG_SOURCES.c.org_id == org_id, CONNECTIONS.c.org_id == org_id)
    )
    return {row.source: row for row in found}


def state_of(row: Row | None, held: Row | None) -> OrgSourceState:
    if row is None:
        return OrgSourceState()
    return OrgSourceState(
        enabled=row.enabled,
        acknowledgement_version=row.acknowledgement_version,
        connection_id=row.connection_id,
        connection_status=held.status if held is not None else None,
        settings=dict(row.settings or {}),
    )


async def state(session: AsyncSession, org_id: str, source: str) -> OrgSourceState:
    row = await get(session, org_id, source)
    return state_of(row, await connection(session, org_id, row.connection_id if row else None))


async def save(
    session: AsyncSession, org_id: str, source: str, *, default_enabled: bool, **changes: Any
) -> Row:
    """Create the org's row for the source, or change the named columns of the one it has."""
    changes["updated_at"] = func.now()
    created = {"org_id": org_id, "source": source, "enabled": default_enabled} | changes
    stored = await session.execute(
        insert(ORG_SOURCES)
        .values(**created)
        .on_conflict_do_update(index_elements=[ORG_SOURCES.c.org_id, ORG_SOURCES.c.source], set_=changes)
        .returning(ORG_SOURCES)
    )
    return stored.one()


async def acknowledge(
    session: AsyncSession,
    org_id: str,
    source: str,
    *,
    default_enabled: bool,
    user_id: str,
    version: str,
    ip: str | None,
    now: datetime,
) -> Row:
    """Who accepted which text, when and from where. Accepting turns nothing on by itself."""
    return await save(
        session, org_id, source, default_enabled=default_enabled,
        acknowledged_by=user_id, acknowledged_at=now, acknowledgement_version=version, acknowledged_ip=ip,
    )  # fmt: skip


async def key_connection(session: AsyncSession, org_id: str, source: str) -> Row | None:
    """The live connection that holds the org's key for this source."""
    found = await session.execute(
        select(CONNECTIONS).where(
            CONNECTIONS.c.org_id == org_id,
            CONNECTIONS.c.provider == source,
            CONNECTIONS.c.external_account_id == KEY_ACCOUNT,
            CONNECTIONS.c.status != "disconnected",
        )
    )
    return found.one_or_none()


async def add_key(
    session: AsyncSession, org_id: str, source: str, connection_id: str, sealed: Sealed, *, hint: str, label: str, user_id: str | None
) -> None:
    await session.execute(
        insert(CONNECTIONS).values(
            id=connection_id, org_id=org_id, provider=source, label=label, auth_kind=AUTH_KIND,
            capabilities=["discover"], external_account_id=KEY_ACCOUNT, credentials_enc=sealed.blob,
            credentials_key_id=sealed.key_id, credentials_hint=hint, created_by=user_id, last_validated_at=func.now(),
        )  # fmt: skip
    )


async def replace_key(session: AsyncSession, org_id: str, connection_id: str, sealed: Sealed, *, hint: str) -> None:
    """A new key on the same connection: rows already tagged with its id keep pointing at it."""
    await session.execute(
        CONNECTIONS.update()
        .where(CONNECTIONS.c.id == connection_id, CONNECTIONS.c.org_id == org_id, CONNECTIONS.c.status != "disconnected")
        .values(
            credentials_enc=sealed.blob, credentials_key_id=sealed.key_id, credentials_hint=hint,
            credentials_version=CONNECTIONS.c.credentials_version + 1, status="active", last_error_code=None,
            last_error_at=None, consecutive_failures=0, last_validated_at=func.now(), updated_at=func.now(),
        )  # fmt: skip
    )


async def checked(session: AsyncSession, org_id: str, connection_id: str, *, error_code: str | None) -> None:
    """The outcome of a test call: a refused key needs attention, a working one is active again."""
    values: dict[str, Any] = {"updated_at": func.now()}
    if error_code is None:
        values |= {"status": "active", "last_validated_at": func.now(), "last_error_code": None, "consecutive_failures": 0}
    else:
        values |= {"status": "needs_reauth", "last_error_code": error_code, "last_error_at": func.now()}
    await session.execute(
        CONNECTIONS.update()
        .where(CONNECTIONS.c.id == connection_id, CONNECTIONS.c.org_id == org_id, CONNECTIONS.c.status != "disconnected")
        .values(**values)
    )


async def begin_purge(
    session: AsyncSession,
    org_id: str,
    source: str,
    purge: dict[str, Any],
    *,
    default_enabled: bool,
    stale_before: datetime,
) -> bool:
    """Record a purge as queued. False while another is queued or running: one at a time.

    One that has waited since before `stale_before` is taken to be lost, and gives way.
    """
    await save(session, org_id, source, default_enabled=default_enabled)
    last = ORG_SOURCES.c.last_purge
    waiting = last["status"].astext.in_(PURGE_OPEN) & (last["started_at"].astext >= stale_before.isoformat())
    started = await session.execute(
        ORG_SOURCES.update()
        .where(*_mine(org_id, source), last.is_(None) | ~waiting)
        .values(last_purge=purge)
        .returning(ORG_SOURCES.c.source)
    )
    return started.first() is not None


async def claim_purge(session: AsyncSession, org_id: str, source: str, purge_id: str) -> bool:
    """Take the queued purge with this id. False when it has run, is running, or was replaced."""
    last = ORG_SOURCES.c.last_purge
    taken = await session.execute(
        ORG_SOURCES.update()
        .where(*_mine(org_id, source), last["id"].astext == purge_id, last["status"].astext == "queued")
        .values(last_purge=last.op("||")(literal({"status": "running"}, JSONB)))
        .returning(ORG_SOURCES.c.source)
    )
    return taken.first() is not None


async def set_purge(session: AsyncSession, org_id: str, source: str, purge_id: str, changes: dict[str, Any]) -> bool:
    """Move the purge with this id on. False when the row names another purge by now."""
    moved = await session.execute(
        ORG_SOURCES.update()
        .where(*_mine(org_id, source), ORG_SOURCES.c.last_purge["id"].astext == purge_id)
        .values(last_purge=ORG_SOURCES.c.last_purge.op("||")(literal(changes, JSONB)))
        .returning(ORG_SOURCES.c.source)
    )
    return moved.first() is not None
