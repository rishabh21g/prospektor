"""`org_sources`: which sources an org has enabled, their settings and acknowledgements.

It holds no credential: `connection_id` names the `connections` row that does.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import ForeignKey, Index, text
from sqlalchemy.dialects.postgresql import INET, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from prospektor.db.base import EMPTY_OBJECT, NOW, Base, CreatedAt


class OrgSource(Base):
    """No row means the connector's `default_enabled` applies."""

    __tablename__ = "org_sources"
    __table_args__ = (
        Index("org_sources_connection", "connection_id", postgresql_where=text("connection_id IS NOT NULL")),
    )

    org_id: Mapped[str] = mapped_column(ForeignKey("orgs.id", ondelete="CASCADE"), primary_key=True)
    source: Mapped[str] = mapped_column(primary_key=True)
    enabled: Mapped[bool]
    connection_id: Mapped[str | None] = mapped_column(ForeignKey("connections.id", ondelete="SET NULL"))
    settings: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=EMPTY_OBJECT)
    # Only an organisation owner may acknowledge (ruling 17); the audit log keeps the id if the user goes.
    acknowledged_by: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    acknowledged_at: Mapped[datetime | None]
    acknowledgement_version: Mapped[str | None]
    acknowledged_ip: Mapped[str | None] = mapped_column(INET)
    # The org's latest purge of this source: id, status, times and counts.
    last_purge: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[CreatedAt]
    updated_at: Mapped[datetime] = mapped_column(server_default=NOW)
