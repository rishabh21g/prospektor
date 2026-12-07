"""What the app holds between requests: pools, clients and the seams tests replace with fakes."""

import asyncio
import os
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from prospektor.core.crypto import KeyRing
from prospektor.core.identity import Deployment, Identity
from prospektor.core.principal import Authenticator, Principal
from prospektor.core.ratelimit import (
    FallbackRateLimiter,
    MemoryRateLimiter,
    RateLimiter,
    RedisRateLimiter,
)
from prospektor.db.engine import create_engine, create_session_factory
from prospektor.interfaces.api_v2.limits import Limits, load_limits
from prospektor.interfaces.api_v2.settings import ApiSettings
from prospektor.storage.idempotency import (
    IdempotencyStore,
    MemoryIdempotencyStore,
    PgIdempotencyStore,
)

ReadyCheck = Callable[[], Awaitable[bool]]
READY_TIMEOUT_S = 2.0


class NoAuthenticator:
    """For resources built without a database: no credential is valid."""

    async def session(self, cookie_value: str) -> Principal | None:
        return None

    async def api_key(self, token: str) -> Principal | None:
        return None


@dataclass
class Resources:
    settings: ApiSettings
    # An `async_sessionmaker`; each request and each background step opens its own session from it.
    sessions: Any = None
    redis: Redis | None = None
    authenticator: Authenticator = field(default_factory=NoAuthenticator)
    # The account services (`core/identity`); None only where a test builds resources without them.
    identity: Identity | None = None
    limiter: RateLimiter = field(default_factory=MemoryRateLimiter)
    limits: Limits = field(default_factory=load_limits)
    idempotency: IdempotencyStore = field(default_factory=MemoryIdempotencyStore)
    key_ring: KeyRing | None = None
    ready_checks: Mapping[str, ReadyCheck] = field(default_factory=dict)
    engine: AsyncEngine | None = None

    async def close(self) -> None:
        closing: list[Awaitable[Any]] = []
        if self.redis is not None:
            closing.append(self.redis.aclose())
        if self.engine is not None:
            closing.append(self.engine.dispose())
        await asyncio.gather(*closing)


def deployment_of(settings: ApiSettings) -> Deployment:
    """The switches the account services share with `GET /meta`, so both report one value."""
    return Deployment(
        origin=settings.origin,
        signup_mode=settings.signup_mode,
        signup_credits=settings.signup_credits,
        email_mode=settings.email_mode,
        verification_required=settings.email_verification_required,
    )


async def open_resources(settings: ApiSettings) -> Resources:
    """The production wiring, built inside the running event loop. Refuses to start on a broken limiter."""
    engine = create_engine(
        settings.database_url,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        statement_timeout_ms=settings.db_statement_timeout_ms,
    )
    sessions = create_session_factory(engine)
    redis = Redis.from_url(settings.redis_url, decode_responses=True)
    scripts = RedisRateLimiter(redis)
    if settings.rl_enabled:
        await scripts.self_check()

    async def postgres_ready() -> bool:
        async with sessions() as session:
            await session.execute(text("SELECT 1"))
        return True

    async def redis_ready() -> bool:
        return bool(await redis.ping())

    limiter = FallbackRateLimiter(scripts)
    identity = Identity(sessions, limiter, deployment=deployment_of(settings))
    return Resources(
        settings=settings,
        sessions=sessions,
        redis=redis,
        engine=engine,
        authenticator=identity.authenticator,
        identity=identity,
        limiter=limiter,
        limits=load_limits(os.environ),
        idempotency=PgIdempotencyStore(sessions),
        key_ring=settings.key_ring(),
        # The queue is Redis streams on the same instance, so it is reachable when Redis is.
        ready_checks={"postgres": postgres_ready, "redis": redis_ready, "queue": redis_ready},
    )
