"""One module per group of API v2. A new router is added to `ROUTERS`; `app.py` mounts each under `/api/v2`."""

from fastapi import APIRouter

from prospektor.interfaces.api_v2.routers import (
    account,
    admin,
    ai,
    api_keys,
    auth,
    categories,
    credits,
    enrich,
    exports,
    integrations,
    leads,
    lists,
    org,
    searches,
    share_links,
    sources,
    suppression,
    system,
)

ROUTERS: tuple[APIRouter, ...] = (
    system.router,
    auth.router,
    account.router,
    org.router,
    api_keys.router,
    lists.router,
    suppression.router,
    exports.router,
    searches.router,
    leads.router,
    categories.router,
    credits.router,
    integrations.router,
    sources.router,
    enrich.router,
    admin.router,
    share_links.router,
    ai.router,
)
