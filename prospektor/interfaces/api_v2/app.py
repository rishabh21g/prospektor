"""`create_app()`: settings, the resources' lifespan, the middleware in order, the routers under `/api/v2`."""

import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI
from starlette.middleware.cors import CORSMiddleware

from prospektor.interfaces.api_v2.errors import COMMON_RESPONSES, install_error_handlers
from prospektor.interfaces.api_v2.limits import EXEMPT
from prospektor.interfaces.api_v2.middleware.authn import AuthenticationMiddleware
from prospektor.interfaces.api_v2.middleware.body_limit import BodyLimitMiddleware
from prospektor.interfaces.api_v2.middleware.client_addr import ClientAddressMiddleware
from prospektor.interfaces.api_v2.middleware.csrf import CsrfMiddleware
from prospektor.interfaces.api_v2.middleware.idempotency import IdempotencyMiddleware
from prospektor.interfaces.api_v2.middleware.ratelimit import RateLimitMiddleware
from prospektor.interfaces.api_v2.middleware.request_id import RequestIdMiddleware
from prospektor.interfaces.api_v2.middleware.security_headers import (
    SecurityHeadersMiddleware,
)
from prospektor.interfaces.api_v2.middleware.timeout import RequestTimeoutMiddleware
from prospektor.interfaces.api_v2.policy import API_PREFIX, route_policy
from prospektor.interfaces.api_v2.resources import Resources, open_resources
from prospektor.interfaces.api_v2.routers import ROUTERS
from prospektor.interfaces.api_v2.routers.system import version
from prospektor.interfaces.api_v2.schemas.system import Health
from prospektor.interfaces.api_v2.settings import (
    ApiSettings,
    SettingsError,
    load_settings,
)

# Outermost first. Authentication precedes the limits so they can be keyed by org, key and user.
MIDDLEWARE = (
    RequestIdMiddleware,
    SecurityHeadersMiddleware,
    RequestTimeoutMiddleware,
    ClientAddressMiddleware,
    BodyLimitMiddleware,
    AuthenticationMiddleware,
    CsrfMiddleware,
    RateLimitMiddleware,
    IdempotencyMiddleware,
)


def create_app(settings: ApiSettings | None = None, resources: Resources | None = None) -> FastAPI:
    """Tests pass `resources` made of fakes; without them the lifespan opens Postgres and Redis."""
    settings = settings or (resources.settings if resources else load_settings())

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if resources is not None:
            yield
            return
        # Nothing here assumes this process is the only one: no migrations, no clean-up of others' work.
        opened = await open_resources(settings)
        app.state.resources = opened
        try:
            yield
        finally:
            await opened.close()

    app = FastAPI(
        title="Prospektor API",
        version=version(),
        lifespan=lifespan,
        openapi_url=f"{API_PREFIX}/openapi.json",
        docs_url=None if settings.env == "prod" else f"{API_PREFIX}/docs",
        redoc_url=None,
        responses=COMMON_RESPONSES,
        # `submit`, not `submit_api_v2_searches_post`: the web client's function names are generated from these.
        generate_unique_id_function=lambda route: route.name,
    )
    if resources is not None:
        app.state.resources = resources
    install_error_handlers(app)
    # Starlette wraps in reverse: the last one added is the outermost.
    for middleware in reversed(MIDDLEWARE):
        app.add_middleware(middleware)
    if settings.cors_origins:
        # Credentials stay off, so cookies are never usable cross-origin.
        app.add_middleware(
            CORSMiddleware, allow_origins=list(settings.cors_origins), allow_credentials=False, allow_methods=["*"]
        )
    for router in ROUTERS:
        app.include_router(router, prefix=API_PREFIX)

    # For container probes; not under `/api`, so the reverse proxy does not route to it.
    @app.get("/health", include_in_schema=False)
    @route_policy(rate_class=EXEMPT)
    async def root_health() -> Health:
        return Health()

    return app


def main() -> None:
    try:
        settings = load_settings()
    except SettingsError as error:
        sys.exit(str(error))
    uvicorn.run(
        "prospektor.interfaces.api_v2.app:create_app",
        factory=True,
        host=settings.api_host,
        port=settings.api_port,
        workers=settings.api_workers,
    )


if __name__ == "__main__":
    main()
