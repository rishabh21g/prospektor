"""`searches`, `search_events`, `search_tasks`, `exports` and `idempotency_keys`."""

from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, ForeignKey, Index, SmallInteger, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import Text

from prospektor.db.base import EMPTY_OBJECT, NOW, ZERO, Base, CreatedAt, LeadIdText

_ACTIVE = "status IN ('queued','running','cancelling')"
_TERMINAL = "status IN ('done','partial','failed','cancelled')"


class Search(Base):
    __tablename__ = "searches"

    id: Mapped[str] = mapped_column(primary_key=True)
    org_id: Mapped[str] = mapped_column(ForeignKey("orgs.id"))
    created_by_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    api_key_id: Mapped[str | None] = mapped_column(ForeignKey("api_keys.id", ondelete="SET NULL"))
    origin: Mapped[str]
    status: Mapped[str] = mapped_column(server_default=text("'queued'"))
    stage: Mapped[str] = mapped_column(server_default=text("'queued'"))
    params: Mapped[dict[str, Any]] = mapped_column(JSONB)
    category_query: Mapped[str]
    region_query: Mapped[str]
    lead_limit: Mapped[int | None]
    sources: Mapped[list[str]] = mapped_column(ARRAY(Text))
    region_name: Mapped[str | None]
    center_lat: Mapped[float | None]
    center_lng: Mapped[float | None]
    radius_km: Mapped[float | None]
    bbox_west: Mapped[float | None]
    bbox_south: Mapped[float | None]
    bbox_east: Mapped[float | None]
    bbox_north: Mapped[float | None]
    countries: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    categories: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    snapshot_releases: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    found_count: Mapped[int | None]
    lead_count: Mapped[int] = mapped_column(server_default=ZERO)
    summary: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # Last search_events.seq issued; bumped under the row lock so seq is gapless.
    event_seq: Mapped[int] = mapped_column(BigInteger, server_default=ZERO)
    credits_reserved: Mapped[int] = mapped_column(server_default=ZERO)
    credits_claimed: Mapped[int] = mapped_column(server_default=ZERO)
    credits_spent: Mapped[int | None]
    credits_breakdown: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    error_code: Mapped[str | None]
    error_message: Mapped[str | None]
    idempotency_key: Mapped[str | None]
    legacy_job_id: Mapped[str | None]
    cancel_requested_at: Mapped[datetime | None]
    cancel_keep_results: Mapped[bool | None]
    deadline_at: Mapped[datetime | None]
    last_progress_at: Mapped[datetime | None]
    created_at: Mapped[CreatedAt]
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]
    expires_at: Mapped[datetime | None]


Index("searches_org_recent", Search.org_id, Search.created_at.desc())
Index("searches_org_status", Search.org_id, Search.status, Search.created_at.desc())
Index("searches_active", Search.last_progress_at, postgresql_where=text(_ACTIVE))
Index(
    "searches_unsettled",
    Search.finished_at,
    postgresql_where=text(f"credits_spent IS NULL AND {_TERMINAL}"),
)
Index("searches_expiry", Search.expires_at, postgresql_where=text("expires_at IS NOT NULL"))
Index(
    "searches_legacy",
    Search.legacy_job_id,
    unique=True,
    postgresql_where=text("legacy_job_id IS NOT NULL"),
)


class SearchEvent(Base):
    __tablename__ = "search_events"

    search_id: Mapped[str] = mapped_column(ForeignKey("searches.id", ondelete="CASCADE"), primary_key=True)
    seq: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    org_id: Mapped[str] = mapped_column(ForeignKey("orgs.id"))
    at: Mapped[datetime] = mapped_column(server_default=NOW)
    type: Mapped[str]
    stage: Mapped[str | None]
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=EMPTY_OBJECT)
    message: Mapped[str]


class SearchTask(Base):
    """One row per `(search_id, lead_id, stage)`; `lead_id` is '' for a search-level stage."""

    __tablename__ = "search_tasks"
    __table_args__ = (
        Index(
            "search_tasks_pending",
            "org_id",
            "queue",
            "release_order",
            postgresql_where=text("state = 'pending'"),
        ),
        Index("search_tasks_inflight", "org_id", "queue", postgresql_where=text("state IN ('queued','running')")),
        Index("search_tasks_open", "search_id", postgresql_where=text("state IN ('pending','queued','running')")),
        Index("search_tasks_leases", "lease_expires_at", postgresql_where=text("state = 'running'")),
        Index("search_tasks_queued", "queue", "queued_at", postgresql_where=text("state = 'queued'")),
    )

    search_id: Mapped[str] = mapped_column(ForeignKey("searches.id", ondelete="CASCADE"), primary_key=True)
    lead_id: Mapped[str] = mapped_column(LeadIdText, primary_key=True, server_default=text("''"))
    stage: Mapped[str] = mapped_column(primary_key=True)
    org_id: Mapped[str] = mapped_column(ForeignKey("orgs.id"))
    queue: Mapped[str]
    state: Mapped[str] = mapped_column(server_default=text("'pending'"))
    release_order: Mapped[int] = mapped_column(server_default=ZERO)
    # Also the fencing token: a completion must name the attempt it claimed.
    attempts: Mapped[int] = mapped_column(SmallInteger, server_default=ZERO)
    max_attempts: Mapped[int] = mapped_column(SmallInteger, server_default=text("3"))
    lease_owner: Mapped[str | None]
    lease_expires_at: Mapped[datetime | None]
    not_before: Mapped[datetime | None]
    input: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=EMPTY_OBJECT)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    error_code: Mapped[str | None]
    error_message: Mapped[str | None]
    created_at: Mapped[CreatedAt]
    queued_at: Mapped[datetime | None]
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]


class Export(Base):
    """An export file being built or built; the `export.build` task's state is this row."""

    __tablename__ = "exports"
    __table_args__ = (
        Index("exports_expiry", "expires_at", postgresql_where=text("status = 'done'")),
        Index("exports_open", "created_at", postgresql_where=text("status IN ('queued','running')")),
    )

    id: Mapped[str] = mapped_column(primary_key=True)
    org_id: Mapped[str] = mapped_column(ForeignKey("orgs.id", ondelete="CASCADE"))
    status: Mapped[str] = mapped_column(server_default=text("'queued'"))
    format: Mapped[str] = mapped_column(server_default=text("'csv'"))
    # {search_id} | {list_id} | {ids} | {filter}
    selection: Mapped[dict[str, Any]] = mapped_column(JSONB)
    columns: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    exclude_sources: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    row_count: Mapped[int | None] = mapped_column(BigInteger)
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    object_key: Mapped[str | None]
    error: Mapped[str | None]
    actor_type: Mapped[str]
    actor_id: Mapped[str | None]
    created_at: Mapped[CreatedAt]
    finished_at: Mapped[datetime | None]
    expires_at: Mapped[datetime | None]


Index("exports_org", Export.org_id, Export.id.desc())


class IdempotencyKey(Base):
    """Scoped to the org and the route, kept 24 hours. Inserted `in_progress` before the handler runs."""

    __tablename__ = "idempotency_keys"
    __table_args__ = (Index("idempotency_keys_age", "created_at"),)

    org_id: Mapped[str] = mapped_column(ForeignKey("orgs.id", ondelete="CASCADE"), primary_key=True)
    route: Mapped[str] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(primary_key=True)
    # SHA-256 of the canonical request body.
    request_hash: Mapped[bytes]
    status: Mapped[str] = mapped_column(server_default=text("'in_progress'"))
    response_code: Mapped[int | None]
    response_body: Mapped[Any | None] = mapped_column(JSONB)
    created_at: Mapped[CreatedAt]
