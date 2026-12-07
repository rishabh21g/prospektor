"""The integration tables: connections, the history of a push, the link to a target's record, and the field mapping.

`credentials_enc` is `nonce ‖ ciphertext ‖ tag`, opened only by `prospektor/integrations/connections.py`.
"""

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import BigInteger, ForeignKey, Identity, Index, LargeBinary, Numeric, SmallInteger, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import Text

from prospektor.db.base import EMPTY_LIST, EMPTY_OBJECT, FALSE, NOW, ZERO, Base, CreatedAt, LeadIdText

_EMPTY_ARRAY = text("'{}'")
_TRUE = text("true")
_LIVE = text("status <> 'disconnected'")


def _org() -> Mapped[str]:
    return mapped_column(ForeignKey("orgs.id", ondelete="CASCADE"))


def _connection(**options: Any) -> Mapped[str]:
    return mapped_column(ForeignKey("connections.id", ondelete="CASCADE"), **options)


class Connection(Base):
    """One connected account of one provider. A disconnected row stays as a tombstone, without credentials."""

    __tablename__ = "connections"
    __table_args__ = (
        Index("connections_account_uq", "org_id", "provider", "external_account_id", unique=True, postgresql_where=_LIVE),
        Index("connections_org_idx", "org_id", "provider", postgresql_where=_LIVE),
        Index("connections_inbound_idx", "provider", "external_account_id", postgresql_where=text("status = 'active'")),
        Index(
            "connections_expiry_idx",
            "access_expires_at",
            postgresql_where=text("status = 'active' AND auth_kind = 'oauth2'"),
        ),
    )

    id: Mapped[str] = mapped_column(primary_key=True)
    org_id: Mapped[str] = _org()
    provider: Mapped[str]
    label: Mapped[str]
    auth_kind: Mapped[str]
    status: Mapped[str] = mapped_column(server_default=text("'active'"))
    capabilities: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=_EMPTY_ARRAY)
    external_account_id: Mapped[str | None]
    external_account_name: Mapped[str | None]
    scopes: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=_EMPTY_ARRAY)
    credentials_enc: Mapped[bytes | None] = mapped_column(LargeBinary)
    credentials_key_id: Mapped[str | None]
    credentials_version: Mapped[int] = mapped_column(server_default=text("1"))
    credentials_hint: Mapped[str | None]
    access_expires_at: Mapped[datetime | None]
    settings: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=EMPTY_OBJECT)
    acknowledgement: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    last_validated_at: Mapped[datetime | None]
    last_used_at: Mapped[datetime | None]
    last_error_code: Mapped[str | None]
    last_error_at: Mapped[datetime | None]
    consecutive_failures: Mapped[int] = mapped_column(server_default=ZERO)
    created_by: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[CreatedAt]
    updated_at: Mapped[datetime] = mapped_column(server_default=NOW)
    disconnected_at: Mapped[datetime | None]


class SyncRun(Base):
    """One push, enrichment or pull. The mapping is snapshotted so an edit mid-run changes nothing."""

    __tablename__ = "sync_runs"
    __table_args__ = (
        Index("sync_runs_idem_uq", "org_id", "idempotency_key", unique=True, postgresql_where=text("idempotency_key IS NOT NULL")),
        Index("sync_runs_org_idx", "org_id", text("created_at DESC")),
        Index("sync_runs_connection_idx", "connection_id", text("created_at DESC")),
        Index("sync_runs_search_idx", "search_id", postgresql_where=text("search_id IS NOT NULL")),
        Index(
            "sync_runs_live_idx",
            "status",
            "heartbeat_at",
            postgresql_where=text("status IN ('queued','running','paused')"),
        ),
    )

    id: Mapped[str] = mapped_column(primary_key=True)
    org_id: Mapped[str] = _org()
    connection_id: Mapped[str] = _connection()
    kind: Mapped[str]
    trigger: Mapped[str]
    status: Mapped[str] = mapped_column(server_default=text("'queued'"))
    search_id: Mapped[str | None] = mapped_column(ForeignKey("searches.id", ondelete="SET NULL"))
    list_id: Mapped[str | None] = mapped_column(ForeignKey("lists.id", ondelete="SET NULL"))
    selection: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=EMPTY_OBJECT)
    options: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=EMPTY_OBJECT)
    mapping_snapshot: Mapped[list[Any]] = mapped_column(JSONB, server_default=EMPTY_LIST)
    parent_run_id: Mapped[str | None] = mapped_column(ForeignKey("sync_runs.id", ondelete="SET NULL"))
    idempotency_key: Mapped[str | None]
    total_items: Mapped[int] = mapped_column(server_default=ZERO)
    created_count: Mapped[int] = mapped_column(server_default=ZERO)
    updated_count: Mapped[int] = mapped_column(server_default=ZERO)
    unchanged_count: Mapped[int] = mapped_column(server_default=ZERO)
    skipped_count: Mapped[int] = mapped_column(server_default=ZERO)
    failed_count: Mapped[int] = mapped_column(server_default=ZERO)
    batches_total: Mapped[int] = mapped_column(server_default=ZERO)
    batches_done: Mapped[int] = mapped_column(server_default=ZERO)
    provider_credits: Mapped[Decimal] = mapped_column(Numeric(12, 2), server_default=ZERO)
    error_code: Mapped[str | None]
    error_message: Mapped[str | None]
    heartbeat_at: Mapped[datetime | None]
    created_by: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[CreatedAt]
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]


class SyncItem(Base):
    """One object of one run: the per-record history the user sees. No foreign key to the lead, which
    may go with its partition before this row does."""

    __tablename__ = "sync_items"
    __table_args__ = (
        UniqueConstraint("run_id", "object_kind", "record_key", "object_key", name="sync_items_record_uq"),
        Index("sync_items_batch_idx", "run_id", "batch_no"),
        Index("sync_items_failed_idx", "run_id", postgresql_where=text("status IN ('failed','unknown')")),
        Index("sync_items_lead_idx", "org_id", "lead_id", postgresql_where=text("lead_id IS NOT NULL")),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("sync_runs.id", ondelete="CASCADE"))
    org_id: Mapped[str] = _org()
    connection_id: Mapped[str] = _connection()
    lead_id: Mapped[str | None] = mapped_column(LeadIdText)
    record_key: Mapped[str]
    object_kind: Mapped[str]
    object_key: Mapped[str] = mapped_column(server_default=text("''"))
    batch_no: Mapped[int] = mapped_column(server_default=ZERO)
    status: Mapped[str] = mapped_column(server_default=text("'pending'"))
    attempts: Mapped[int] = mapped_column(SmallInteger, server_default=ZERO)
    payload_hash: Mapped[bytes | None] = mapped_column(LargeBinary)
    external_id: Mapped[str | None]
    external_url: Mapped[str | None]
    error_code: Mapped[str | None]
    error_message: Mapped[str | None]
    error_detail: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    retryable: Mapped[bool | None]
    provider_credits: Mapped[Decimal] = mapped_column(Numeric(8, 2), server_default=ZERO)
    created_at: Mapped[CreatedAt]
    updated_at: Mapped[datetime] = mapped_column(server_default=NOW)


class SyncLink(Base):
    """The current link from a business to its record in a target. Deleted on disconnect."""

    __tablename__ = "sync_links"
    __table_args__ = (
        Index(
            "sync_links_external_idx",
            "connection_id",
            "object_kind",
            "external_id",
            postgresql_where=text("external_id IS NOT NULL"),
        ),
        Index("sync_links_org_idx", "org_id", "record_key"),
    )

    connection_id: Mapped[str] = _connection(primary_key=True)
    object_kind: Mapped[str] = mapped_column(primary_key=True)
    record_key: Mapped[str] = mapped_column(primary_key=True)
    object_key: Mapped[str] = mapped_column(primary_key=True, server_default=text("''"))
    org_id: Mapped[str] = _org()
    external_id: Mapped[str | None]
    external_url: Mapped[str | None]
    payload_hash: Mapped[bytes | None] = mapped_column(LargeBinary)
    last_status: Mapped[str]
    last_error_code: Mapped[str | None]
    last_run_id: Mapped[str | None] = mapped_column(ForeignKey("sync_runs.id", ondelete="SET NULL"))
    deleted_in_target_at: Mapped[datetime | None]
    created_at: Mapped[CreatedAt]
    synced_at: Mapped[datetime] = mapped_column(server_default=NOW)


class FieldMapping(Base):
    """One target field of one connection, fed by a source field or by a constant."""

    __tablename__ = "field_mappings"
    __table_args__ = (
        UniqueConstraint("connection_id", "object_kind", "target_field", name="field_mappings_target_uq"),
        Index("field_mappings_connection_idx", "connection_id", "object_kind", "position"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    org_id: Mapped[str] = _org()
    connection_id: Mapped[str] = _connection()
    object_kind: Mapped[str]
    target_field: Mapped[str]
    target_label: Mapped[str | None]
    target_type: Mapped[str | None]
    source_field: Mapped[str | None]
    constant_value: Mapped[str | None]
    transform: Mapped[str] = mapped_column(server_default=text("'none'"))
    write_policy: Mapped[str] = mapped_column(server_default=text("'always'"))
    create_in_target: Mapped[bool] = mapped_column(server_default=FALSE)
    options: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=_EMPTY_ARRAY)
    enabled: Mapped[bool] = mapped_column(server_default=_TRUE)
    is_default: Mapped[bool] = mapped_column(server_default=_TRUE)
    position: Mapped[int] = mapped_column(server_default=ZERO)
    created_at: Mapped[CreatedAt]
    updated_at: Mapped[datetime] = mapped_column(server_default=NOW)
