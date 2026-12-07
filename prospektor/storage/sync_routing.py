"""The two reads of the inbound direction that cross orgs: never imported by the API.

A webhook names a vendor account, and the scheduler polls every org's connections. Everything
that follows either read runs in a session scoped to one org.
"""

from collections.abc import Sequence

from sqlalchemy import Row, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from prospektor.db import models

CONNECTIONS = models.Connection.__table__

_INBOUND = text("SELECT org_id, connection_id FROM inbound_connections(:provider, :account_id)")


async def inbound_connections(session: AsyncSession, provider: str, account_id: str) -> list[tuple[str, str]]:
    """`(org_id, connection_id)` of the active connections to this account, through the function of migration 0007."""
    found = await session.execute(_INBOUND, {"provider": provider, "account_id": account_id})
    return [(row.org_id, row.connection_id) for row in found]


async def active_connections(session: AsyncSession, providers: Sequence[str]) -> list[Row]:
    """Every org's active connections to these providers. For the scheduler, as `prospektor_admin`."""
    if not providers:
        return []
    found = await session.execute(
        select(CONNECTIONS.c.org_id, CONNECTIONS.c.id, CONNECTIONS.c.provider, CONNECTIONS.c.scopes)
        .where(CONNECTIONS.c.provider.in_(providers), CONNECTIONS.c.status == "active")
        .order_by(CONNECTIONS.c.id)
    )
    return list(found.all())
