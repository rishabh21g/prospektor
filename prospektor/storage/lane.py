"""One task's use of its session: statements one at a time, each transaction scoped to the org.

An `AsyncSession` belongs to one task. Concurrency comes from several tasks, each with its own
session; never hand one session to two tasks. Inside a task a stage may still fan out (enrich asks
about a lead's addresses at once), so the ports queue their statements here instead of colliding.
"""

import asyncio
from collections.abc import Sequence
from typing import Any

from sqlalchemy import Executable, Result
from sqlalchemy.ext.asyncio import AsyncSession

from prospektor.db.engine import set_org


class Lane:
    """The ports never commit: the transaction is the caller's, who completes the task row in it."""

    def __init__(self, session: AsyncSession, org_id: str | None = None):
        self.session = session
        self.org_id = org_id  # None for the crawl role, which touches no tenant table
        self._lock = asyncio.Lock()
        self._scoped: object | None = None

    @classmethod
    def of(cls, db: "AsyncSession | Lane", org_id: str | None = None) -> "Lane":
        """Ports built on the same Lane share its queue; a bare session gets a Lane of its own."""
        return db if isinstance(db, Lane) else cls(db, org_id)

    async def execute(self, statement: Executable, parameters: Sequence[dict] | dict | None = None) -> Result[Any]:
        async with self._lock:
            await self._scope()
            return await self.session.execute(statement, parameters)

    async def _scope(self) -> None:
        """`set_org` lasts one transaction, so it is repeated in the first statement after each commit."""
        if self.org_id is None:
            return
        transaction = self.session.sync_session.get_transaction()
        if transaction is None or transaction is not self._scoped:
            await set_org(self.session, self.org_id)
            self._scoped = self.session.sync_session.get_transaction()
