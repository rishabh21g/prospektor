"""SQLAlchemy models of the v2 schema. Importing this package registers every table on `Base`."""

from prospektor.db.models.accounts import (
    ApiKey,
    AuditLogEntry,
    AuthToken,
    CreditLedgerEntry,
    Membership,
    Org,
    UsageCounter,
    User,
    UserSession,
)
from prospektor.db.models.caches import (
    EmailFinderCache,
    GeocodeCache,
    SiteCache,
    SourceSnapshot,
    VerificationCache,
)
from prospektor.db.models.integrations import Connection, FieldMapping, SyncItem, SyncLink, SyncRun
from prospektor.db.models.leads import (
    Lead,
    LeadContact,
    LeadList,
    LeadSource,
    ListLead,
    SuppressionEntry,
)
from prospektor.db.models.searches import (
    Export,
    IdempotencyKey,
    Search,
    SearchEvent,
    SearchTask,
)
from prospektor.db.models.shares import ShareLink
from prospektor.db.models.source_calls import SearchSourceCalls
from prospektor.db.models.sources import OrgSource

__all__ = [
    "Connection",
    "FieldMapping",
    "SyncItem",
    "SyncLink",
    "SyncRun",
    "ApiKey",
    "AuditLogEntry",
    "AuthToken",
    "CreditLedgerEntry",
    "EmailFinderCache",
    "Export",
    "GeocodeCache",
    "IdempotencyKey",
    "Lead",
    "LeadContact",
    "LeadList",
    "LeadSource",
    "ListLead",
    "Membership",
    "Org",
    "OrgSource",
    "Search",
    "SearchEvent",
    "SearchSourceCalls",
    "SearchTask",
    "ShareLink",
    "SiteCache",
    "SourceSnapshot",
    "SuppressionEntry",
    "UsageCounter",
    "User",
    "UserSession",
    "VerificationCache",
]
