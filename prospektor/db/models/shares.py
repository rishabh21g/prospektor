"""`share_links`: a secret address to one search's or one list's results."""

from datetime import datetime

from sqlalchemy import ForeignKey, Index, text
from sqlalchemy.orm import Mapped, mapped_column

from prospektor.db.base import Base, CreatedAt


class ShareLink(Base):
    """Points at exactly one of `search_id` and `list_id`, and goes with it. Only the token's hash is kept."""

    __tablename__ = "share_links"
    __table_args__ = (
        Index("share_links_search", "search_id", postgresql_where=text("search_id IS NOT NULL")),
        Index("share_links_list", "list_id", postgresql_where=text("list_id IS NOT NULL")),
    )

    id: Mapped[str] = mapped_column(primary_key=True)
    org_id: Mapped[str] = mapped_column(ForeignKey("orgs.id", ondelete="CASCADE"))
    search_id: Mapped[str | None] = mapped_column(ForeignKey("searches.id", ondelete="CASCADE"))
    list_id: Mapped[str | None] = mapped_column(ForeignKey("lists.id", ondelete="CASCADE"))
    title: Mapped[str]
    # SHA-256 of the secret in the address, as `sessions.token_hash`.
    token_hash: Mapped[bytes] = mapped_column(unique=True)
    created_by_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[CreatedAt]
    expires_at: Mapped[datetime]
    revoked_at: Mapped[datetime | None]


Index("share_links_org_live", ShareLink.org_id, ShareLink.id.desc(), postgresql_where=text("revoked_at IS NULL"))
