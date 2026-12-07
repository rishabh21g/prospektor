"""Connections and their credentials: connect, open, refresh. The only code that opens a blob.

A refresh is stored before the new token is used, under a lock on the connection's row, so a vendor
that rotates its refresh token on every use cannot strand the connection.
"""

import json
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import Row
from sqlalchemy.exc import IntegrityError

from prospektor.core import ids
from prospektor.core.crypto import KeyRing, Sealed, row_binding
from prospektor.db.engine import OrgSessions
from prospektor.integrations.provider import Credentials, Ctx, Provider, ProviderError, pasted_auth
from prospektor.storage import integrations as store

REFRESH_MARGIN = timedelta(minutes=5)
DEFAULT_CONTACT_POLICY = "role_contact"


class AlreadyConnected(Exception):
    """This org already holds a connection to that account."""

    def __init__(self, connection_id: str) -> None:
        super().__init__(connection_id)
        self.connection_id = connection_id


class DifferentAccount(Exception):
    """A new secret for a connection must open the account the connection already names."""


class NotConnected(Exception):
    """The connection is gone, disconnected, or waiting for its owner to reconnect."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def seal(ring: KeyRing, connection_id: str, org_id: str, provider: str, creds: Credentials) -> Sealed:
    return ring.encrypt(json.dumps(creds.sealed()).encode(), row_binding(connection_id, org_id, provider))


def open_credentials(ring: KeyRing, row: Row) -> Credentials:
    plain = ring.decrypt(Sealed(row.credentials_key_id, bytes(row.credentials_enc)), row_binding(row.id, row.org_id, row.provider))
    return Credentials(**json.loads(plain), expires_at=row.access_expires_at)


async def connect(
    sessions: OrgSessions, ring: KeyRing, provider: Provider, creds: Credentials, *, user_id: str | None
) -> tuple[Row, bool]:
    """Store a validated credential. The same account connected again keeps its row, its mapping and
    its links. Returns the connection, and whether it is new."""
    account = await provider.validate(creds)
    org_id = sessions.org_id
    async with sessions() as session, session.begin():
        existing = await store.live_connection_of(session, org_id, provider.name, account.id)
        if existing is not None:
            sealed = seal(ring, existing.id, org_id, provider.name, creds)
            await store.reconnect(session, org_id, existing.id, sealed, creds.expires_at, account.scopes)
            return await store.get_connection(session, org_id, existing.id), False
        connection_id = ids.new_id("conn")
        row = await store.add_connection(
            session, org_id, connection_id,
            provider=provider.name, label=account.name or provider.name, auth_kind=provider.auth.kind,
            capabilities=sorted(provider.capabilities), account_id=account.id, account_name=account.name,
            scopes=account.scopes, sealed=seal(ring, connection_id, org_id, provider.name, creds),
            expires_at=creds.expires_at, settings={"contact_policy": DEFAULT_CONTACT_POLICY}, created_by=user_id,
        )  # fmt: skip
        await store.replace_mappings(session, org_id, connection_id, provider.default_mapping(), is_default=True)
        return row, True


def default_settings(provider: Provider) -> dict[str, Any]:
    """What a new connection starts with: the framework's contact policy, then the provider's own defaults."""
    return {"contact_policy": DEFAULT_CONTACT_POLICY} | dict(getattr(provider, "default_settings", {}))


def hint_of(creds: Credentials) -> str | None:
    """The last four characters of a pasted secret: what the API may show of it."""
    secret = creds.api_key or creds.webhook_url
    return secret[-4:] if secret else None


async def connect_pasted(
    sessions: OrgSessions,
    ring: KeyRing,
    provider: Provider,
    creds: Credentials,
    *,
    label: str,
    settings: dict[str, Any],
    acknowledgement: dict[str, Any] | None,
    user_id: str | None,
) -> Row:
    """Store a pasted key or URL the provider has just accepted. Raises ProviderError, AlreadyConnected."""
    account = await provider.validate(creds)
    org_id = sessions.org_id
    connection_id = ids.new_id("conn")
    try:
        async with sessions() as session, session.begin():
            existing = await store.live_connection_of(session, org_id, provider.name, account.id)
            if existing is not None:
                raise AlreadyConnected(existing.id)
            row = await store.add_connection(
                session, org_id, connection_id,
                provider=provider.name, label=label, auth_kind=getattr(pasted_auth(provider), "kind", provider.auth.kind),
                capabilities=sorted(provider.capabilities), account_id=account.id, account_name=account.name,
                scopes=account.scopes, sealed=seal(ring, connection_id, org_id, provider.name, creds),
                expires_at=None, settings=default_settings(provider) | settings, created_by=user_id,
                hint=hint_of(creds), acknowledgement=acknowledgement,
            )  # fmt: skip
            await store.replace_mappings(session, org_id, connection_id, provider.default_mapping(), is_default=True)
            return row
    except IntegrityError:
        # Two requests pasted the same account at once: the unique index let one through.
        raise AlreadyConnected("") from None


async def replace_secret(sessions: OrgSessions, ring: KeyRing, provider: Provider, connection_id: str, creds: Credentials) -> Row | None:
    """Validate a new pasted secret and put it on the same row. Raises ProviderError, DifferentAccount,
    AlreadyConnected.

    Where the secret is itself the account (a webhook URL), a new one moves the connection to it,
    with a fresh count of what it has been sent."""
    account = await provider.validate(creds)
    org_id = sessions.org_id
    async with sessions() as session, session.begin():
        row = await store.get_connection(session, org_id, connection_id, lock=True)
        if row is None or row.status == "disconnected":
            return None
        if account.id != row.external_account_id:
            if not getattr(provider, "secret_is_account", False):
                raise DifferentAccount
            taken = await store.live_connection_of(session, org_id, provider.name, account.id)
            if taken is not None:
                raise AlreadyConnected(taken.id)
            await store.move_account(session, org_id, connection_id, account.id)
        sealed = seal(ring, connection_id, org_id, provider.name, creds)
        await store.reconnect(session, org_id, connection_id, sealed, None, account.scopes, hint=hint_of(creds))
        return await store.get_connection(session, org_id, connection_id)


async def fresh(
    sessions: OrgSessions, ring: KeyRing, provider: Provider, connection_id: str, now: datetime
) -> tuple[Row, Credentials]:
    """The connection with credentials good for the next call. Raises NotConnected."""
    org_id = sessions.org_id
    async with sessions() as session, session.begin():
        row = await store.get_connection(session, org_id, connection_id)
    if row is None or row.status != "active":
        raise NotConnected(row.last_error_code or row.status if row is not None else "not_found")
    if row.access_expires_at is None or row.access_expires_at - now > REFRESH_MARGIN:
        return row, open_credentials(ring, row)
    return await refresh(sessions, ring, provider, connection_id)


async def refresh(sessions: OrgSessions, ring: KeyRing, provider: Provider, connection_id: str) -> tuple[Row, Credentials]:
    """Refresh under the row's lock. Whoever waited for the lock finds the new token already stored."""
    org_id = sessions.org_id
    async with sessions() as session, session.begin():
        row = await store.get_connection(session, org_id, connection_id, lock=True)
        if row is None or row.status != "active":
            raise NotConnected(row.status if row is not None else "not_found")
        current = open_credentials(ring, row)
        try:
            renewed = await provider.refresh(current)
        except ProviderError as error:
            if error.code != "auth_expired":
                raise
            await store.needs_reauth(session, org_id, connection_id, error.code)
            renewed = None
        if renewed is not None:
            sealed = seal(ring, connection_id, org_id, provider.name, renewed)
            await store.set_credentials(session, org_id, connection_id, sealed, renewed.expires_at, version=row.credentials_version)
            return await store.get_connection(session, org_id, connection_id), renewed
    # The transaction that marked the connection is committed before the caller hears of it.
    raise NotConnected("auth_expired")


def context(provider: Provider, row: Row, creds: Credentials) -> Ctx:
    return Ctx(http=provider.client(creds), account_id=row.external_account_id, settings=dict(row.settings or {}))
