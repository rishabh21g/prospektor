"""`leads`, `lead_contacts`, `lead_sources`, `lists`, `list_leads` and `suppression_entries`.

The three lead tables are range-partitioned by month on the lead id; see `db/partitions.py`.
`connection_id` becomes a foreign key when `connections` exists.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    REAL,
    BigInteger,
    ForeignKey,
    Identity,
    Index,
    SmallInteger,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import Text

from prospektor.db.base import (
    EMPTY_OBJECT,
    FALSE,
    NOW,
    ZERO,
    Base,
    CreatedAt,
    LeadIdText,
)

_CUSTOMER_SOURCES = "('google_places','foursquare_api','apollo','prospeo')"


class Lead(Base):
    __tablename__ = "leads"
    __table_args__ = (
        Index("leads_search_position", "search_id", "position"),
        Index("leads_org_domain", "org_id", "domain", postgresql_where=text("domain IS NOT NULL")),
        Index("leads_org_place", "org_id", "place_key"),
        Index(
            "leads_org_registry",
            "org_id",
            "registry_scheme",
            "registry_id",
            postgresql_where=text("registry_id IS NOT NULL"),
        ),
        Index(
            "leads_customer_core",
            "org_id",
            "core_source",
            postgresql_where=text(f"core_source IN {_CUSTOMER_SOURCES}"),
        ),
        {"postgresql_partition_by": "RANGE (id)"},
    )

    # Deterministic: time part from the search, random part from (search_id, place_key).
    id: Mapped[str] = mapped_column(LeadIdText, primary_key=True)
    org_id: Mapped[str] = mapped_column(ForeignKey("orgs.id"))
    search_id: Mapped[str] = mapped_column(ForeignKey("searches.id", ondelete="CASCADE"))
    place_key: Mapped[str]
    position: Mapped[int | None]
    name: Mapped[str]
    category: Mapped[str | None]
    category_ids: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    chain_key: Mapped[str | None]
    legal: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    registry_scheme: Mapped[str | None]
    registry_id: Mapped[str | None]
    address: Mapped[str | None]
    locality: Mapped[str | None]
    postcode: Mapped[str | None]
    region: Mapped[str | None]
    country: Mapped[str | None]
    lat: Mapped[float]
    lng: Mapped[float]
    website: Mapped[str | None]
    domain: Mapped[str | None]
    confidence: Mapped[float] = mapped_column(REAL, server_default=ZERO)
    core_source: Mapped[str]
    crawl_status: Mapped[str | None]
    # Denormalised from lead_contacts; recomputed in the transaction that changes the contacts.
    has_website: Mapped[bool] = mapped_column(server_default=FALSE)
    has_phone: Mapped[bool] = mapped_column(server_default=FALSE)
    has_email: Mapped[bool] = mapped_column(server_default=FALSE)
    has_verified_email: Mapped[bool] = mapped_column(server_default=FALSE)
    icp_score: Mapped[int | None] = mapped_column(SmallInteger)
    icp_reasons: Mapped[Any | None] = mapped_column(JSONB)
    icp_signals: Mapped[Any | None] = mapped_column(JSONB)
    outreach_angle: Mapped[str | None]
    outreach_opener: Mapped[str | None]
    ai_model: Mapped[str | None]
    attributes: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=EMPTY_OBJECT)
    created_at: Mapped[CreatedAt]
    updated_at: Mapped[datetime] = mapped_column(server_default=NOW)


Index("leads_search_score", Lead.search_id, Lead.icp_score.desc().nulls_last())
Index("leads_org_recent", Lead.org_id, Lead.id.desc())


class LeadContact(Base):
    """One observation of a value: the same email from two sources is two rows."""

    __tablename__ = "lead_contacts"
    __table_args__ = (
        Index("lead_contacts_search", "search_id", "kind"),
        Index("lead_contacts_customer", "org_id", "source", postgresql_where=text("key_scope = 'customer'")),
        Index("lead_contacts_via", "org_id", "via_source", postgresql_where=text("via_source IS NOT NULL")),
        {"postgresql_partition_by": "RANGE (lead_id)"},
    )

    lead_id: Mapped[str] = mapped_column(LeadIdText, ForeignKey("leads.id", ondelete="CASCADE"), primary_key=True)
    kind: Mapped[str] = mapped_column(primary_key=True)
    value: Mapped[str] = mapped_column(primary_key=True)
    source: Mapped[str] = mapped_column(primary_key=True)
    org_id: Mapped[str] = mapped_column(ForeignKey("orgs.id"))
    search_id: Mapped[str]
    # Forced by a CHECK from the source name: 'customer' for an org-key source, else 'platform'.
    key_scope: Mapped[str]
    connection_id: Mapped[str | None]
    page_url: Mapped[str | None]
    method: Mapped[str | None]
    fetched_at: Mapped[datetime]
    source_release: Mapped[str | None]
    confirmed_on_site: Mapped[bool] = mapped_column(server_default=FALSE)
    unconfirmed: Mapped[bool] = mapped_column(server_default=FALSE)
    dead: Mapped[bool] = mapped_column(server_default=FALSE)
    domain_mismatch: Mapped[bool] = mapped_column(server_default=FALSE)
    shared_across_chain: Mapped[bool] = mapped_column(server_default=FALSE)
    via_source: Mapped[str | None]
    rank: Mapped[int] = mapped_column(SmallInteger, server_default=ZERO)
    email_kind: Mapped[str | None]
    mx: Mapped[bool | None]
    verification: Mapped[str | None]
    verified_at: Mapped[datetime | None]
    verified_by: Mapped[str | None]


class LeadSource(Base):
    """One source record merged into a lead, with the rule and score that joined it."""

    __tablename__ = "lead_sources"
    __table_args__ = (
        Index("lead_sources_customer", "org_id", "source", postgresql_where=text("key_scope = 'customer'")),
        Index("lead_sources_via", "org_id", "via_source", postgresql_where=text("via_source IS NOT NULL")),
        Index("lead_sources_record", "source", "source_record_id"),
        {"postgresql_partition_by": "RANGE (lead_id)"},
    )

    lead_id: Mapped[str] = mapped_column(LeadIdText, ForeignKey("leads.id", ondelete="CASCADE"), primary_key=True)
    source: Mapped[str] = mapped_column(primary_key=True)
    source_record_id: Mapped[str] = mapped_column(primary_key=True)
    org_id: Mapped[str] = mapped_column(ForeignKey("orgs.id"))
    search_id: Mapped[str]
    key_scope: Mapped[str]
    connection_id: Mapped[str | None]
    source_release: Mapped[str | None]
    fetched_at: Mapped[datetime]
    via_source: Mapped[str | None]
    match_rule: Mapped[str | None]
    match_score: Mapped[float | None] = mapped_column(REAL)
    attributes: Mapped[dict[str, Any] | None] = mapped_column(JSONB)


class SuppressionEntry(Base):
    """An opt-out, stored as a hash only. `org_id` NULL is the global list."""

    __tablename__ = "suppression_entries"
    __table_args__ = (
        Index(
            "suppression_unique",
            "org_id",
            "kind",
            "value_hash",
            unique=True,
            postgresql_nulls_not_distinct=True,
        ),
        Index("suppression_lookup", "kind", "value_hash"),
        Index(
            "suppression_by_ref",
            "org_id",
            "source",
            "source_ref",
            postgresql_where=text("source_ref IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    org_id: Mapped[str | None] = mapped_column(ForeignKey("orgs.id"))
    kind: Mapped[str]
    # SHA-256 of the normalised value, the scheme of core/suppression.py, so v1 entries import as is.
    value_hash: Mapped[bytes]
    source: Mapped[str] = mapped_column(server_default=text("'manual'"))
    source_ref: Mapped[str | None]
    reason: Mapped[str | None]
    created_by_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[CreatedAt]


class LeadList(Base):
    """A named list of leads (`lists`). A lead in any list is exempt from retention."""

    __tablename__ = "lists"

    id: Mapped[str] = mapped_column(primary_key=True)
    org_id: Mapped[str] = mapped_column(ForeignKey("orgs.id"))
    name: Mapped[str]
    description: Mapped[str | None]
    created_by_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    lead_count: Mapped[int] = mapped_column(server_default=ZERO)
    created_at: Mapped[CreatedAt]
    updated_at: Mapped[datetime] = mapped_column(server_default=NOW)
    archived_at: Mapped[datetime | None]


# One live list per name in an org, whatever its letter case.
Index(
    "lists_org_name",
    LeadList.org_id,
    func.lower(LeadList.name),
    unique=True,
    postgresql_where=text("archived_at IS NULL"),
)


class ListLead(Base):
    __tablename__ = "list_leads"
    __table_args__ = (Index("list_leads_lead", "lead_id"),)

    list_id: Mapped[str] = mapped_column(ForeignKey("lists.id", ondelete="CASCADE"), primary_key=True)
    lead_id: Mapped[str] = mapped_column(LeadIdText, ForeignKey("leads.id", ondelete="CASCADE"), primary_key=True)
    org_id: Mapped[str] = mapped_column(ForeignKey("orgs.id"))
    added_by_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    added_at: Mapped[datetime] = mapped_column(server_default=NOW)
