"""A transaction of the handler's own, for work that must be committed before something else happens."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy.ext.asyncio import AsyncSession

from prospektor.db.engine import set_org
from prospektor.interfaces.api_v2.resources import Resources


@asynccontextmanager
async def org_transaction(resources: Resources, org_id: str) -> AsyncIterator[AsyncSession]:
    """One session, one transaction, scoped to the org; committed when the block ends, rolled back when it raises.

    `app.org_id` is transaction-local, so it is set here, at the start of each one.
    """
    async with resources.sessions() as session, session.begin():
        await set_org(session, org_id)
        yield session
