"""`prospektor.storage.org_sources` in memory, for the source routes without Postgres."""

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

from prospektor.storage import org_sources


class MemoryOrgSources:
    """The same functions over two dicts. A row or a connection of another org is never returned."""

    state_of = staticmethod(org_sources.state_of)

    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], SimpleNamespace] = {}
        self.held: dict[str, SimpleNamespace] = {}
        self.tagged_counts: dict[tuple[str, str], tuple[int, int]] = {}

    async def get(self, session: Any, org_id: str, source: str):
        return self.rows.get((org_id, source))

    async def listed(self, session: Any, org_id: str):
        return {source: row for (org, source), row in self.rows.items() if org == org_id}

    async def connection(self, session: Any, org_id: str, connection_id: str | None):
        found = self.held.get(connection_id or "")
        return found if found is not None and found.org_id == org_id else None

    async def connections(self, session: Any, org_id: str):
        rows = await self.listed(session, org_id)
        found = {source: await self.connection(session, org_id, row.connection_id) for source, row in rows.items()}
        return {source: held for source, held in found.items() if held is not None}

    async def state(self, session: Any, org_id: str, source: str):
        row = await self.get(session, org_id, source)
        return self.state_of(row, await self.connection(session, org_id, row.connection_id if row else None))

    async def save(self, session: Any, org_id: str, source: str, *, default_enabled: bool, **changes: Any):
        row = self.rows.setdefault(
            (org_id, source),
            SimpleNamespace(
                org_id=org_id, source=source, enabled=default_enabled, connection_id=None, settings={},
                acknowledged_by=None, acknowledged_at=None, acknowledgement_version=None, acknowledged_ip=None,
                last_purge=None,
            ),  # fmt: skip
        )
        vars(row).update(changes)
        return row

    async def acknowledge(self, session: Any, org_id: str, source: str, *, default_enabled, user_id, version, ip, now):
        return await self.save(
            session, org_id, source, default_enabled=default_enabled,
            acknowledged_by=user_id, acknowledged_at=now, acknowledgement_version=version, acknowledged_ip=ip,
        )  # fmt: skip

    async def key_connection(self, session: Any, org_id: str, source: str):
        live = [c for c in self.held.values() if (c.org_id, c.provider) == (org_id, source) and c.status != "disconnected"]
        return live[0] if live else None

    async def add_key(self, session: Any, org_id: str, source: str, connection_id: str, sealed, *, hint, label, user_id):
        self.held[connection_id] = SimpleNamespace(
            id=connection_id, org_id=org_id, provider=source, status="active", credentials_hint=hint, label=label,
            credentials_enc=sealed.blob, credentials_key_id=sealed.key_id, access_expires_at=None, created_by=user_id,
            updated_at=datetime.now(UTC), last_error_code=None,
        )  # fmt: skip

    async def replace_key(self, session: Any, org_id: str, connection_id: str, sealed, *, hint):
        held = self.held[connection_id]
        assert held.org_id == org_id
        vars(held).update(credentials_enc=sealed.blob, credentials_key_id=sealed.key_id, credentials_hint=hint, status="active")

    async def checked(self, session: Any, org_id: str, connection_id: str, *, error_code: str | None):
        held = self.held[connection_id]
        assert held.org_id == org_id
        vars(held).update(status="active" if error_code is None else "needs_reauth", last_error_code=error_code)

    async def disconnect(self, session: Any, org_id: str, connection_id: str) -> bool:
        held = self.held[connection_id]
        assert held.org_id == org_id
        vars(held).update(status="disconnected", credentials_enc=None, credentials_key_id=None, credentials_hint=None)
        return True

    async def begin_purge(self, session: Any, org_id: str, source: str, purge, *, default_enabled, stale_before) -> bool:
        row = await self.save(session, org_id, source, default_enabled=default_enabled)
        last = row.last_purge
        if last and last["status"] in org_sources.PURGE_OPEN and last["started_at"] >= stale_before.isoformat():
            return False
        row.last_purge = purge
        return True

    async def tagged(self, session: Any, org_id: str, source: str) -> tuple[int, int]:
        return self.tagged_counts.get((org_id, source), (0, 0))
