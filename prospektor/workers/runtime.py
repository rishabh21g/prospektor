"""What a worker process shares between its tasks: pools, clients, the Redis seams and the settings.

Built once, inside the running event loop, on the first task. Tests `configure` one made of fakes.
"""

import asyncio
import json
import logging
import os
import socket
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from functools import lru_cache, partial
from pathlib import Path
from typing import Any, Protocol

import httpx
from pydantic_settings import BaseSettings, SettingsConfigDict
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from prospektor.core.crypto import KeyRing
from prospektor.core.models import MailProfile, SiteResult
from prospektor.core.ratelimit import MemoryRateLimiter, RateLimiter, RedisRateLimiter
from prospektor.crawl import mail_infra
from prospektor.crawl.enrich import has_mx
from prospektor.crawl.fetch import Fetcher, guarded_client
from prospektor.crawl.politeness import DomainGate, TaskGate, UrlLock
from prospektor.crawl.site import crawl_site
from prospektor.crawl.ssrf import Guard
from prospektor.db import get_session_factory
from prospektor.lake.layout import Lake
from prospektor.lake.places import LakePlaces
from prospektor.pipeline.ports import AiSteps, Places
from prospektor.sources.bulk.overture import OvertureConnector
from prospektor.sources.registry import Registry, catalogue, default_registry
from prospektor.storage.protocol import ProtocolSettings, TaskKey, get_protocol_settings
from prospektor.storage.redis import Coordination, RedisCoordination, get_redis, redis_url
from prospektor.storage.scratch import KeyValue
from prospektor.verify.provider import Verifier
from prospektor.workers import dispatch

logger = logging.getLogger(__name__)

PROGRESS_TTL_S = 48 * 3600
MX_TTL_MS = 24 * 3600 * 1000
MX_UNKNOWN_TTL_MS = 5 * 60 * 1000

Sessions = async_sessionmaker[AsyncSession]
CheckMx = Callable[[str], Awaitable[bool | None]]
MailLookup = Callable[[str], Awaitable[MailProfile | None]]
Send = Callable[[Sequence[TaskKey]], Awaitable[None]]


class WorkerSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PROSPEKTOR_", extra="ignore")

    # The places lake a search reads: per-region Overture extracts and the other ingested sources.
    lake_cache_dir: Path = Path("/cache/lake")
    crawl_delay_ms: int = 1000
    crawl_timeout_s: float = 10.0
    mx_concurrency: int = 50
    search_heavy_concurrency: int = 2


@lru_cache
def get_worker_settings() -> WorkerSettings:
    return WorkerSettings()


def progress_key(search_id: str) -> str:
    return f"pk:srch:{search_id}:prog"


def events_channel(search_id: str) -> str:
    return f"pk:evt:{search_id}"


def throttle_key(search_id: str, stage: str) -> str:
    return f"pk:srch:{search_id}:evt:{stage}"


def source_off_key(search_id: str, source: str) -> str:
    return f"pk:srch:{search_id}:srcoff:{source}"


def mx_key(domain: str) -> str:
    return f"pk:mx:{domain}"


class Progress(Protocol):
    """The live counters of a search and its event channel. Safe to lose."""

    async def add(self, search_id: str, counts: Mapping[str, int]) -> dict[str, int]:
        """Bump the counters; every counter of the search as it is afterwards."""
        ...

    async def publish(self, search_id: str, payload: dict[str, Any]) -> None: ...


class RedisProgress:
    def __init__(self, redis: Redis):
        self._redis = redis

    async def add(self, search_id: str, counts: Mapping[str, int]) -> dict[str, int]:
        key = progress_key(search_id)
        async with self._redis.pipeline(transaction=False) as pipe:
            for name, amount in counts.items():
                pipe.hincrby(key, name, amount)
            pipe.expire(key, PROGRESS_TTL_S)
            pipe.hgetall(key)
            *_, stored = await pipe.execute()
        return {name: int(value) for name, value in stored.items()}

    async def publish(self, search_id: str, payload: dict[str, Any]) -> None:
        await self._redis.publish(events_channel(search_id), json.dumps(payload))


class MemoryProgress:
    def __init__(self) -> None:
        self.counters: dict[str, dict[str, int]] = {}
        self.published: list[tuple[str, dict[str, Any]]] = []

    async def add(self, search_id: str, counts: Mapping[str, int]) -> dict[str, int]:
        stored = self.counters.setdefault(search_id, {})
        for name, amount in counts.items():
            stored[name] = stored.get(name, 0) + amount
        return dict(stored)

    async def publish(self, search_id: str, payload: dict[str, Any]) -> None:
        self.published.append((search_id, payload))


class RedisKeyValue:
    """`storage.scratch.KeyValue` on Redis. Its client must not decode responses: values are bytes."""

    def __init__(self, redis: Redis):
        self._redis = redis

    async def get(self, key: str, *, ttl: int | None = None) -> bytes | None:
        if ttl is None:
            return await self._redis.get(key)
        return await self._redis.getex(key, ex=ttl)

    async def set(self, key: str, value: bytes, ttl: int) -> None:
        await self._redis.set(key, value, ex=ttl)


def cached_mx(keys: Coordination, check: CheckMx, concurrency: int) -> CheckMx:
    """MX answers shared by every enrich task: `pk:mx:{domain}` for 24 h, 5 minutes for no answer."""
    limit = asyncio.Semaphore(concurrency)
    stored = {"1": True, "0": False, "?": None}

    async def asked(domain: str) -> bool | None:
        try:
            known = await keys.get(mx_key(domain))
        except Exception:
            known = None
        if known in stored:
            return stored[known]
        async with limit:
            answer = await check(domain)
        value, ttl = ("?", MX_UNKNOWN_TTL_MS) if answer is None else ("1" if answer else "0", MX_TTL_MS)
        try:
            await keys.put(mx_key(domain), value, ttl)
        except Exception:
            logger.warning("MX answer for %s was not cached", domain, exc_info=True)
        return answer

    return asked


def mail_key(domain: str) -> str:
    return f"pk:mail:{domain}"


def cached_mail(keys: Coordination, look_up: MailLookup, concurrency: int) -> MailLookup:
    """Mail profiles shared by every enrich task: `pk:mail:{domain}` for 24 h. An unanswered lookup is not kept."""
    limit = asyncio.Semaphore(concurrency)

    async def asked(domain: str) -> MailProfile | None:
        try:
            known = await keys.get(mail_key(domain))
        except Exception:
            known = None
        if known:
            return MailProfile.model_validate_json(known)
        async with limit:
            profile = await look_up(domain)
        if profile is not None:
            try:
                await keys.put(mail_key(domain), profile.model_dump_json(), MX_TTL_MS)
            except Exception:
                logger.warning("mail profile of %s was not cached", domain, exc_info=True)
        return profile

    return asked


def worker_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"


def _none() -> None:
    return None


def lake_places(directory: Path) -> LakePlaces:
    """What a search reads: Overture, extracted per region on first use, resolved with every other
    bulk source whose newest release has been ingested whole into this directory."""
    others = [name for name in default_registry().names() if name != OvertureConnector.spec.name]
    return LakePlaces.with_overture(Lake(directory), directory, also=others)


@dataclass
class Runtime:
    sessions: Sessions
    keys: Coordination
    progress: Progress
    scratch_store: KeyValue
    places: Places
    check_mx: CheckMx
    make_fetcher: Callable[[TaskGate], Fetcher]
    gate: DomainGate
    url_lock: UrlLock
    # The crawl role's own pool: it touches `search_tasks` and `site_cache` only (ruling 8).
    crawl_sessions: Sessions | None = None
    crawl_site: Callable[..., Awaitable[SiteResult]] = crawl_site
    verifier: Callable[[], Verifier | None] = _none
    ai: Callable[[], AiSteps | None] = _none
    # The platform's email finders in the order they are asked (`workers.finders`), or one
    # `pipeline.finding.EmailFinder`. None: finding is left out.
    finder: Callable[[], Any | None] = _none
    # The providers' token buckets, and this process's gate per provider (`workers.providers.gate`).
    limiter: RateLimiter = field(default_factory=MemoryRateLimiter)
    gates: dict[str, Any] = field(default_factory=dict)
    send: Send = dispatch.send_keys
    mail_profile: MailLookup | None = None
    # The connectors a search may call, the ring that opens an org's stored key, and the client they share.
    sources: Registry = field(default_factory=Registry)
    key_ring: Callable[[], KeyRing] = lambda: KeyRing.parse(os.environ.get("PROSPEKTOR_CREDENTIALS_KEYS", ""))
    source_http: Callable[[], httpx.AsyncClient] = httpx.AsyncClient
    worker: str = field(default_factory=worker_id)
    protocol: ProtocolSettings = field(default_factory=get_protocol_settings)
    heavy_concurrency: int = 2
    retry_delay: timedelta | None = None  # None: the protocol's backoff
    url_lock_wait_s: float = 5.0
    finalize_defer: timedelta = timedelta(seconds=5)
    gate_defer: timedelta = timedelta(seconds=30)

    def __post_init__(self) -> None:
        self.crawl_sessions = self.crawl_sessions or self.sessions
        self.heavy = asyncio.Semaphore(self.heavy_concurrency)


def _platform_key(name: str) -> str | None:
    """`PROSPEKTOR_<NAME>` first, the unprefixed name as a fallback."""
    return os.environ.get(f"PROSPEKTOR_{name}") or os.environ.get(name)


@lru_cache
def _verifier() -> Verifier | None:
    from prospektor.verify.chain import build_verifier

    verifier = build_verifier()
    if verifier is None:
        logger.warning("no email verifier key: verification is skipped")
    return verifier


def _finders() -> Any | None:
    from prospektor.workers.finders import platform_finders

    return platform_finders()


@lru_cache
def _ai() -> AiSteps | None:
    from prospektor.ai.client import make_client
    from prospektor.ai.icp import score_leads
    from prospektor.ai.outreach import suggest_outreach

    client = make_client()
    if client is None:
        logger.warning("no AI provider configured: scoring and openers are skipped")
        return None
    # A rate limit or outage is retried by the task, so it does not fall back to the heuristic score.
    return AiSteps(client=client, score=partial(score_leads, transient_fallback=False), outreach=suggest_outreach)


@lru_cache
def _source_client() -> httpx.AsyncClient:
    """One client for every live source call of this process. Keys travel in headers, which httpx does not log."""
    return httpx.AsyncClient()


def default_runtime() -> Runtime:
    """The runtime of a real worker, from the environment. Call inside the running event loop."""
    settings = get_worker_settings()
    keys = RedisCoordination(get_redis())
    guard = Guard()
    client = guarded_client(guard, settings.crawl_timeout_s)

    def make_fetcher(gate: TaskGate) -> Fetcher:
        # One Fetcher per task: it remembers every page it fetched. The client is the process's.
        return Fetcher(client=client, guard=guard, timeout=settings.crawl_timeout_s, before_request=gate.wait)

    return Runtime(
        sessions=get_session_factory(),
        keys=keys,
        progress=RedisProgress(get_redis()),
        scratch_store=RedisKeyValue(Redis.from_url(redis_url())),
        places=lake_places(settings.lake_cache_dir),
        check_mx=cached_mx(keys, has_mx, settings.mx_concurrency),
        mail_profile=cached_mail(keys, mail_infra.lookup, settings.mx_concurrency),
        make_fetcher=make_fetcher,
        gate=DomainGate(keys, delay_ms=settings.crawl_delay_ms),
        url_lock=UrlLock(keys),
        verifier=_verifier,
        ai=_ai,
        finder=_finders,
        limiter=RedisRateLimiter(get_redis()),
        sources=catalogue(),
        source_http=_source_client,
        heavy_concurrency=settings.search_heavy_concurrency,
    )


_runtime: Runtime | None = None


def configure(runtime: Runtime | None) -> None:
    """Set the runtime the handlers use. Tests pass one made of fakes; None forgets it."""
    global _runtime
    _runtime = runtime


def get_runtime() -> Runtime:
    global _runtime
    if _runtime is None:
        _runtime = default_runtime()
    return _runtime
