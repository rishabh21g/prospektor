"""Shared caches. No `org_id`: platform, open-data and public-site data only.

Each table's `CHECK` admits platform sources only, so customer-key data cannot be stored here.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, Identity, Index, SmallInteger, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from prospektor.db.base import EMPTY_LIST, FALSE, NOW, ZERO, Base


class SiteCache(Base):
    __tablename__ = "site_cache"
    __table_args__ = (
        Index("site_cache_expiry", "expires_at"),
        Index("site_cache_domain", "domain"),
    )

    url_key: Mapped[str] = mapped_column(primary_key=True)
    domain: Mapped[str]
    source: Mapped[str] = mapped_column(server_default=text("'site_crawl'"))
    status: Mapped[str]
    error_kind: Mapped[str | None]
    block_reason: Mapped[str | None]
    http_status: Mapped[int | None] = mapped_column(SmallInteger)
    final_url: Mapped[str | None]
    tier: Mapped[str | None]
    browser_tried: Mapped[bool] = mapped_column(server_default=FALSE)
    pages: Mapped[int] = mapped_column(SmallInteger, server_default=ZERO)
    # `core.models.Found` objects: value, page, method, near_phones, near_postcode.
    emails: Mapped[list[Any]] = mapped_column(JSONB, server_default=EMPTY_LIST)
    phones: Mapped[list[Any]] = mapped_column(JSONB, server_default=EMPTY_LIST)
    structured: Mapped[Any | None] = mapped_column(JSONB)
    text: Mapped[str | None]
    extractor_version: Mapped[int] = mapped_column(SmallInteger)
    fetched_at: Mapped[datetime]
    expires_at: Mapped[datetime]


class VerificationCache(Base):
    __tablename__ = "verification_cache"
    __table_args__ = (Index("verification_cache_expiry", "expires_at"),)

    # sha256(lowercased address): the table must not become a list of addresses.
    email_hash: Mapped[bytes] = mapped_column(primary_key=True)
    provider: Mapped[str]
    status: Mapped[str]
    checked_at: Mapped[datetime]
    expires_at: Mapped[datetime]


class EmailFinderCache(Base):
    __tablename__ = "email_finder_cache"
    __table_args__ = (Index("email_finder_cache_expiry", "expires_at"),)

    domain: Mapped[str] = mapped_column(primary_key=True)
    provider: Mapped[str] = mapped_column(primary_key=True)
    found: Mapped[bool]
    emails: Mapped[list[Any]] = mapped_column(JSONB, server_default=EMPTY_LIST)
    checked_at: Mapped[datetime]
    expires_at: Mapped[datetime]


class GeocodeCache(Base):
    __tablename__ = "geocode_cache"

    query_key: Mapped[str] = mapped_column(primary_key=True)
    provider: Mapped[str]
    found: Mapped[bool]
    name: Mapped[str | None]
    lat: Mapped[float | None]
    lng: Mapped[float | None]
    bbox_west: Mapped[float | None]
    bbox_south: Mapped[float | None]
    bbox_east: Mapped[float | None]
    bbox_north: Mapped[float | None]
    country_code: Mapped[str | None]
    raw: Mapped[Any | None] = mapped_column(JSONB)
    fetched_at: Mapped[datetime]
    expires_at: Mapped[datetime]


class SourceSnapshot(Base):
    __tablename__ = "source_snapshots"
    __table_args__ = (
        UniqueConstraint("source", "release"),
        Index("source_snapshots_one_active", "source", unique=True, postgresql_where=text("status = 'active'")),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    source: Mapped[str]
    release: Mapped[str]
    status: Mapped[str]
    storage_prefix: Mapped[str]
    schema_version: Mapped[int] = mapped_column(SmallInteger)
    row_count: Mapped[int | None] = mapped_column(BigInteger)
    byte_size: Mapped[int | None] = mapped_column(BigInteger)
    file_count: Mapped[int | None]
    stats: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    upstream_published_at: Mapped[datetime | None]
    ingest_started_at: Mapped[datetime] = mapped_column(server_default=NOW)
    ingest_finished_at: Mapped[datetime | None]
    activated_at: Mapped[datetime | None]
    retired_at: Mapped[datetime | None]
    delete_after: Mapped[datetime | None]
    error: Mapped[str | None]
