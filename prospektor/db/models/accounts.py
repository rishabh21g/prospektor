"""Accounts and credits: `orgs`, `users`, `memberships`, `sessions`, `auth_tokens`, `api_keys`,
`audit_log`, `credit_ledger`, `usage_counters`.

The account tables carry no row-level-security policy (a session, key or user is looked up before
the org is known); the two credit tables do.
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import BigInteger, Date, ForeignKey, Identity, Index, Numeric, text
from sqlalchemy.dialects.postgresql import ARRAY, CITEXT, INET, JSONB
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import Text

from prospektor.db.base import EMPTY_OBJECT, NOW, ZERO, Base, CreatedAt


class Org(Base):
    __tablename__ = "orgs"

    id: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str]
    country: Mapped[str | None]
    settings: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=EMPTY_OBJECT)
    # Running totals kept with every ledger insert; the ledger is the truth.
    credit_balance: Mapped[int] = mapped_column(BigInteger, server_default=ZERO)
    credit_reserved: Mapped[int] = mapped_column(BigInteger, server_default=ZERO)
    created_at: Mapped[CreatedAt]
    updated_at: Mapped[datetime] = mapped_column(server_default=NOW)
    deleted_at: Mapped[datetime | None]


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(primary_key=True)
    # citext: one account per address whatever its letter case.
    email: Mapped[str] = mapped_column(CITEXT, unique=True)
    name: Mapped[str] = mapped_column(server_default=text("''"))
    password_hash: Mapped[str]
    password_changed_at: Mapped[datetime] = mapped_column(server_default=NOW)
    email_verified_at: Mapped[datetime | None]
    failed_logins: Mapped[int] = mapped_column(server_default=ZERO)
    locked_until: Mapped[datetime | None]
    last_login_at: Mapped[datetime | None]
    disabled_at: Mapped[datetime | None]
    created_at: Mapped[CreatedAt]
    updated_at: Mapped[datetime] = mapped_column(server_default=NOW)


class Membership(Base):
    __tablename__ = "memberships"
    __table_args__ = (Index("memberships_user", "user_id"),)

    org_id: Mapped[str] = mapped_column(ForeignKey("orgs.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    role: Mapped[str]
    invited_by: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[CreatedAt]


class UserSession(Base):
    """A browser session (`sessions`). Only the SHA-256 of the cookie value is stored."""

    __tablename__ = "sessions"
    __table_args__ = (
        Index("sessions_user_active", "user_id", postgresql_where=text("revoked_at IS NULL")),
        Index("sessions_expiry", "expires_at"),
    )

    id: Mapped[str] = mapped_column(primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    active_org_id: Mapped[str | None] = mapped_column(ForeignKey("orgs.id", ondelete="SET NULL"))
    token_hash: Mapped[bytes] = mapped_column(unique=True)
    # Accepted until prev_valid_until: the grace window after a rotation.
    prev_token_hash: Mapped[bytes | None] = mapped_column(unique=True)
    prev_valid_until: Mapped[datetime | None]
    created_at: Mapped[CreatedAt]
    rotated_at: Mapped[datetime] = mapped_column(server_default=NOW)
    last_seen_at: Mapped[datetime] = mapped_column(server_default=NOW)
    expires_at: Mapped[datetime]
    revoked_at: Mapped[datetime | None]
    revoked_reason: Mapped[str | None]
    ip: Mapped[str | None] = mapped_column(INET)
    user_agent: Mapped[str | None]


class AuthToken(Base):
    """A single-use token: email verification, password reset, invitation or removal request."""

    __tablename__ = "auth_tokens"
    __table_args__ = (
        Index(
            "auth_tokens_pending_invites",
            "org_id",
            postgresql_where=text("purpose = 'invite' AND used_at IS NULL"),
        ),
    )

    id: Mapped[str] = mapped_column(primary_key=True)
    purpose: Mapped[str]
    token_hash: Mapped[bytes] = mapped_column(unique=True)
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    org_id: Mapped[str | None] = mapped_column(ForeignKey("orgs.id", ondelete="CASCADE"))
    email: Mapped[str] = mapped_column(CITEXT)
    role: Mapped[str | None]
    created_by: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[CreatedAt]
    expires_at: Mapped[datetime]
    used_at: Mapped[datetime | None]


class AuditLogEntry(Base):
    """Insert-only for the application roles. `org_id` has no foreign key: rows outlive the org."""

    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    at: Mapped[datetime] = mapped_column(server_default=NOW)
    org_id: Mapped[str | None]
    actor_type: Mapped[str]
    actor_id: Mapped[str | None]
    action: Mapped[str]
    target_type: Mapped[str | None]
    target_id: Mapped[str | None]
    ip: Mapped[str | None] = mapped_column(INET)
    user_agent: Mapped[str | None]
    request_id: Mapped[str | None]
    # Never holds secrets or tokens.
    meta: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=EMPTY_OBJECT)


Index("audit_log_org", AuditLogEntry.org_id, AuditLogEntry.id.desc())
Index("audit_log_actor", AuditLogEntry.actor_id, AuditLogEntry.id.desc())


class ApiKey(Base):
    __tablename__ = "api_keys"
    __table_args__ = (Index("api_keys_org", "org_id"),)

    id: Mapped[str] = mapped_column(primary_key=True)
    org_id: Mapped[str] = mapped_column(ForeignKey("orgs.id", ondelete="CASCADE"))
    hash: Mapped[str] = mapped_column(unique=True)
    hint: Mapped[str]
    label: Mapped[str] = mapped_column(server_default=text("''"))
    scopes: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{read,write}'"))
    # NULL for v1 and CLI-made keys.
    created_by: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[CreatedAt]
    last_used_at: Mapped[datetime | None]
    expires_at: Mapped[datetime | None]
    revoked_at: Mapped[datetime | None]
    revoked_by: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class CreditLedgerEntry(Base):
    __tablename__ = "credit_ledger"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    # No foreign key since migration 0005: the rows outlive the org's purge, as `audit_log` does.
    org_id: Mapped[str]
    delta: Mapped[int] = mapped_column(BigInteger)
    kind: Mapped[str]
    metric: Mapped[str | None]
    source: Mapped[str | None]
    units: Mapped[int | None] = mapped_column(BigInteger)
    unit_cost: Mapped[int | None]
    # No foreign key: a ledger row outlives its search, and an import may write 'legacy:<job id>'.
    search_id: Mapped[str | None]
    ref_type: Mapped[str | None]
    ref_id: Mapped[str | None]
    reason: Mapped[str] = mapped_column(server_default=text("''"))
    dedupe_key: Mapped[str | None]
    actor_type: Mapped[str] = mapped_column(server_default=text("'system'"))
    actor_id: Mapped[str | None]
    created_at: Mapped[CreatedAt]


Index(
    "credit_ledger_dedupe",
    CreditLedgerEntry.org_id,
    CreditLedgerEntry.dedupe_key,
    unique=True,
    postgresql_where=text("dedupe_key IS NOT NULL"),
)
Index("credit_ledger_org", CreditLedgerEntry.org_id, CreditLedgerEntry.id.desc())
Index("credit_ledger_search", CreditLedgerEntry.search_id, postgresql_where=text("search_id IS NOT NULL"))


class UsageCounter(Base):
    """Daily per-org counts for the usage page; every write is an additive upsert."""

    __tablename__ = "usage_counters"

    org_id: Mapped[str] = mapped_column(ForeignKey("orgs.id", ondelete="CASCADE"), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    metric: Mapped[str] = mapped_column(primary_key=True)
    # '' stands for "no value" in the three dimensions, so they can be part of the key.
    source: Mapped[str] = mapped_column(primary_key=True, server_default=text("''"))
    key_owner: Mapped[str] = mapped_column(primary_key=True, server_default=text("''"))
    api_key_id: Mapped[str] = mapped_column(primary_key=True, server_default=text("''"))
    value: Mapped[int] = mapped_column(BigInteger, server_default=ZERO)
    est_cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 4), server_default=ZERO)
    updated_at: Mapped[datetime] = mapped_column(server_default=NOW)
