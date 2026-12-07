"""The suppression entries that apply to an org, loaded once and matched as the local list is."""

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from prospektor.core.suppression import Suppression
from prospektor.db import models
from prospektor.db.engine import set_org

ENTRIES = models.SuppressionEntry.__table__


class LoadedSuppression(Suppression):
    """The local list's matching (`blocks_email`, `blocks_site`, parent domains) over entries held in memory.

    `value_hash` is the SHA-256 of the normalised value, the bytes of the hex digest the local list keeps.
    """

    def __init__(self, entries: set[tuple[str, str]]):
        self._entries = entries

    def add(self, value: str) -> tuple[str, bool]:
        raise TypeError("A loaded suppression list is read-only.")

    def remove(self, value: str) -> tuple[str, bool]:
        raise TypeError("A loaded suppression list is read-only.")


async def load_suppression(session: AsyncSession, org_id: str) -> LoadedSuppression:
    """The org's entries plus the global list (`org_id IS NULL`), as they are at this moment."""
    await set_org(session, org_id)
    rows = await session.execute(
        select(ENTRIES.c.kind, ENTRIES.c.value_hash).where(or_(ENTRIES.c.org_id == org_id, ENTRIES.c.org_id.is_(None)))
    )
    return LoadedSuppression({(row.kind, row.value_hash.hex()) for row in rows})
