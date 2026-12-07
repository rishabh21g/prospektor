"""The access contract of every `/api/v2` endpoint, written down apart from the code that implements it.

Each row: the group, method and path; `auth` is `none`, `S` (session only) or `S·K` (session or API key);
`role` is the lowest organisation role a session needs (None: any signed-in user); `scope` is the API key
scope (None: keys are refused); `idempotent` routes honour `Idempotency-Key`; `total` routes take
`include_total`. The tests compare the mounted routes with this table, so a route whose access changes
changes here too, on purpose.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Endpoint:
    group: str
    method: str
    path: str
    auth: str
    role: str | None = None
    scope: str | None = None
    idempotent: bool = False
    total: bool = False


ENDPOINTS: tuple[Endpoint, ...] = (
    # Auth and account
    Endpoint("Auth and account", "POST", "/auth/signup", "none"),
    Endpoint("Auth and account", "POST", "/auth/login", "none"),
    Endpoint("Auth and account", "POST", "/auth/logout", "S"),
    Endpoint("Auth and account", "POST", "/auth/logout-all", "S"),
    Endpoint("Auth and account", "GET", "/auth/session", "S"),
    Endpoint("Auth and account", "POST", "/auth/switch-org", "S"),
    Endpoint("Auth and account", "GET", "/auth/sessions", "S"),
    Endpoint("Auth and account", "DELETE", "/auth/sessions/{id}", "S"),
    Endpoint("Auth and account", "POST", "/auth/password/forgot", "none"),
    Endpoint("Auth and account", "POST", "/auth/password/reset", "none"),
    Endpoint("Auth and account", "POST", "/auth/password/change", "S"),
    Endpoint("Auth and account", "POST", "/auth/email/verify", "none"),
    Endpoint("Auth and account", "POST", "/auth/email/resend", "S"),
    Endpoint("Auth and account", "GET", "/me", "S·K", role="member", scope="read"),
    Endpoint("Auth and account", "PATCH", "/account", "S"),
    Endpoint("Auth and account", "DELETE", "/account", "S"),
    # Organisation and members
    Endpoint("Organisation and members", "POST", "/orgs", "S", idempotent=True),
    Endpoint("Organisation and members", "GET", "/org", "S·K", role="member", scope="read"),
    Endpoint("Organisation and members", "PATCH", "/org", "S", role="admin"),
    Endpoint("Organisation and members", "DELETE", "/org", "S", role="owner"),
    Endpoint("Organisation and members", "GET", "/org/members", "S", role="member"),
    Endpoint("Organisation and members", "PATCH", "/org/members/{user_id}", "S", role="admin"),
    Endpoint("Organisation and members", "DELETE", "/org/members/{user_id}", "S", role="member"),
    Endpoint("Organisation and members", "GET", "/org/invitations", "S", role="admin"),
    Endpoint("Organisation and members", "POST", "/org/invitations", "S", role="admin", idempotent=True),
    Endpoint("Organisation and members", "DELETE", "/org/invitations/{id}", "S", role="admin"),
    Endpoint("Organisation and members", "POST", "/invitations/lookup", "none"),
    Endpoint("Organisation and members", "POST", "/invitations/accept", "S"),
    Endpoint("Organisation and members", "GET", "/org/audit-log", "S", role="admin"),
    # API keys
    Endpoint("API keys", "GET", "/api-keys", "S", role="admin"),
    Endpoint("API keys", "POST", "/api-keys", "S", role="admin", idempotent=True),
    Endpoint("API keys", "PATCH", "/api-keys/{id}", "S", role="admin"),
    Endpoint("API keys", "DELETE", "/api-keys/{id}", "S", role="admin"),
    # Searches
    Endpoint("Searches", "POST", "/searches/estimate", "S·K", role="member", scope="read"),
    Endpoint("Searches", "POST", "/searches", "S·K", role="member", scope="write", idempotent=True),
    Endpoint("Searches", "GET", "/searches", "S·K", role="member", scope="read", total=True),
    Endpoint("Searches", "GET", "/searches/{id}", "S·K", role="member", scope="read"),
    Endpoint("Searches", "POST", "/searches/{id}/cancel", "S·K", role="member", scope="write"),
    Endpoint("Searches", "DELETE", "/searches/{id}", "S·K", role="member", scope="write"),
    Endpoint("Searches", "GET", "/searches/{id}/events", "S·K", role="member", scope="read"),
    Endpoint("Searches", "GET", "/searches/{id}/leads", "S·K", role="member", scope="read", total=True),
    Endpoint("Searches", "GET", "/searches/{id}/export.csv", "S·K", role="member", scope="read"),
    # Leads
    Endpoint("Leads", "GET", "/leads", "S·K", role="member", scope="read", total=True),
    Endpoint("Leads", "GET", "/leads/{id}", "S·K", role="member", scope="read"),
    Endpoint("Leads", "DELETE", "/leads/{id}", "S·K", role="member", scope="write"),
    Endpoint("Leads", "POST", "/leads/bulk", "S·K", role="member", scope="write", idempotent=True),
    # Lists
    Endpoint("Lists", "GET", "/lists", "S·K", role="member", scope="read"),
    Endpoint("Lists", "POST", "/lists", "S·K", role="member", scope="write", idempotent=True),
    Endpoint("Lists", "GET", "/lists/{id}", "S·K", role="member", scope="read"),
    Endpoint("Lists", "PATCH", "/lists/{id}", "S·K", role="member", scope="write"),
    Endpoint("Lists", "DELETE", "/lists/{id}", "S·K", role="member", scope="write"),
    Endpoint("Lists", "POST", "/lists/{id}/leads", "S·K", role="member", scope="write"),
    Endpoint("Lists", "POST", "/lists/{id}/leads/remove", "S·K", role="member", scope="write"),
    # Exports
    Endpoint("Exports", "POST", "/exports", "S·K", role="member", scope="write", idempotent=True),
    Endpoint("Exports", "GET", "/exports", "S·K", role="member", scope="read"),
    Endpoint("Exports", "GET", "/exports/{id}", "S·K", role="member", scope="read"),
    Endpoint("Exports", "GET", "/exports/{id}/download", "S·K", role="member", scope="read"),
    Endpoint("Exports", "DELETE", "/exports/{id}", "S·K", role="member", scope="write"),
    # Categories and regions
    Endpoint("Categories and regions", "GET", "/categories", "S·K", role="member", scope="read"),
    Endpoint("Categories and regions", "GET", "/categories/tree", "S·K", role="member", scope="read"),
    Endpoint("Categories and regions", "GET", "/categories/{id}", "S·K", role="member", scope="read"),
    Endpoint("Categories and regions", "GET", "/regions/resolve", "S·K", role="member", scope="read"),
    # Sources
    Endpoint("Sources", "GET", "/sources", "S·K", role="member", scope="read"),
    Endpoint("Sources", "GET", "/sources/{name}", "S·K", role="member", scope="read"),
    Endpoint("Sources", "PATCH", "/sources/{name}", "S", role="admin"),
    Endpoint("Sources", "PUT", "/sources/{name}/credentials", "S", role="admin"),
    Endpoint("Sources", "DELETE", "/sources/{name}/credentials", "S", role="admin"),
    Endpoint("Sources", "POST", "/sources/{name}/test", "S", role="admin"),
    Endpoint("Sources", "POST", "/sources/{name}/acknowledge", "S", role="owner"),
    Endpoint("Sources", "GET", "/sources/{name}/purge", "S·K", role="member", scope="read"),
    Endpoint("Sources", "POST", "/sources/{name}/purge", "S", role="admin", idempotent=True),
    # Integrations
    Endpoint("Integrations", "GET", "/integrations", "S·K", role="member", scope="read"),
    Endpoint("Integrations", "GET", "/integrations/{provider}/oauth/start", "S", role="admin"),
    Endpoint("Integrations", "GET", "/integrations/{provider}/oauth/callback", "S", role="admin"),
    Endpoint("Integrations", "GET", "/connections", "S·K", role="member", scope="read"),
    Endpoint("Integrations", "POST", "/connections", "S", role="admin", idempotent=True),
    Endpoint("Integrations", "GET", "/connections/{id}", "S·K", role="member", scope="read"),
    Endpoint("Integrations", "PATCH", "/connections/{id}", "S", role="admin"),
    Endpoint("Integrations", "DELETE", "/connections/{id}", "S", role="admin"),
    Endpoint("Integrations", "POST", "/connections/{id}/test", "S", role="admin"),
    Endpoint("Integrations", "GET", "/connections/{id}/fields", "S", role="admin"),
    Endpoint("Integrations", "GET", "/connections/{id}/mappings", "S·K", role="member", scope="read"),
    Endpoint("Integrations", "PUT", "/connections/{id}/mappings", "S", role="admin"),
    Endpoint("Integrations", "POST", "/connections/{id}/mappings/reset", "S", role="admin"),
    Endpoint("Integrations", "POST", "/connections/{id}/pushes/preview", "S·K", role="member", scope="read"),
    Endpoint("Integrations", "POST", "/connections/{id}/pushes", "S·K", role="member", scope="write", idempotent=True),
    Endpoint("Integrations", "GET", "/sync-runs", "S·K", role="member", scope="read", total=True),
    Endpoint("Integrations", "GET", "/sync-runs/{id}", "S·K", role="member", scope="read"),
    Endpoint("Integrations", "GET", "/sync-runs/{id}/items", "S·K", role="member", scope="read"),
    Endpoint("Integrations", "POST", "/sync-runs/{id}/retry", "S·K", role="member", scope="write", idempotent=True),
    Endpoint("Integrations", "POST", "/sync-runs/{id}/cancel", "S·K", role="member", scope="write"),
    Endpoint("Integrations", "POST", "/webhooks/{provider}", "none"),
    # Suppression
    Endpoint("Suppression", "GET", "/suppression", "S·K", role="member", scope="read", total=True),
    Endpoint("Suppression", "POST", "/suppression", "S·K", role="member", scope="write"),
    Endpoint("Suppression", "DELETE", "/suppression/{id}", "S", role="admin"),
    Endpoint("Suppression", "POST", "/suppression/import", "S", role="admin"),
    Endpoint("Suppression", "POST", "/suppression/check", "S·K", role="member", scope="read"),
    Endpoint("Suppression", "POST", "/public/removal-requests", "none"),
    Endpoint("Suppression", "POST", "/public/removal-requests/confirm", "none"),
    # System
    Endpoint("System", "GET", "/health", "none"),
    Endpoint("System", "GET", "/ready", "none"),
    Endpoint("System", "GET", "/meta", "none"),
    # Credits and usage
    Endpoint("Credits and usage", "GET", "/credits", "S·K", role="member", scope="read"),
    Endpoint("Credits and usage", "GET", "/credits/ledger", "S·K", role="member", scope="read"),
    Endpoint("Credits and usage", "GET", "/usage", "S·K", role="member", scope="read"),
    Endpoint("Credits and usage", "GET", "/limits", "S·K", role="member", scope="read"),
    # Enrichment
    Endpoint("Enrichment", "POST", "/enrich/company", "S·K", role="member", scope="enrich"),
    Endpoint("Enrichment", "GET", "/enrich/company", "S·K", role="member", scope="enrich"),
    # Platform administration
    Endpoint("Platform administration", "GET", "/admin/users", "S"),
    Endpoint("Platform administration", "GET", "/admin/orgs", "S"),
    Endpoint("Platform administration", "POST", "/admin/users/{id}/disable", "S"),
    Endpoint("Platform administration", "POST", "/admin/users/{id}/enable", "S"),
    Endpoint("Platform administration", "POST", "/admin/users/{id}/reset-link", "S"),
    Endpoint("Platform administration", "POST", "/admin/orgs/{id}/credits", "S"),
    # Share links
    Endpoint("Share links", "POST", "/share-links", "S·K", role="member", scope="write"),
    Endpoint("Share links", "GET", "/share-links", "S·K", role="member", scope="read"),
    Endpoint("Share links", "DELETE", "/share-links/{id}", "S·K", role="member", scope="write"),
    Endpoint("Share links", "POST", "/public/share-links/read", "none"),
    # AI
    Endpoint("AI", "POST", "/ai/icp-from-site", "S·K", role="member", scope="write", idempotent=True),
    Endpoint("AI", "GET", "/ai/icp-from-site/{id}", "S·K", role="member", scope="read"),
    Endpoint("AI", "POST", "/leads/{id}/draft", "S·K", role="member", scope="write", idempotent=True),
)
