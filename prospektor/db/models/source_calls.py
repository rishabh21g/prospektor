"""`search_source_calls`: what one search has asked of one customer-key source."""

from datetime import datetime

from sqlalchemy import CheckConstraint, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column

from prospektor.db.base import NOW, ZERO, Base


class SearchSourceCalls(Base):
    """The count the per-search cap is held against. Its tasks run side by side, so it is one row
    they all add to, not a sum of their results."""

    __tablename__ = "search_source_calls"
    __table_args__ = (CheckConstraint("calls >= 0", name="search_source_calls_calls_check"),)

    search_id: Mapped[str] = mapped_column(ForeignKey("searches.id", ondelete="CASCADE"), primary_key=True)
    source: Mapped[str] = mapped_column(primary_key=True)
    org_id: Mapped[str] = mapped_column(ForeignKey("orgs.id", ondelete="CASCADE"))
    calls: Mapped[int] = mapped_column(server_default=ZERO)
    updated_at: Mapped[datetime] = mapped_column(server_default=NOW)
