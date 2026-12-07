"""The v2 API skeleton: settings, the error envelope, each middleware's contract and their order.

No network and no services: `create_app()` gets `Resources` made of fakes, over `httpx.ASGITransport`.
"""

import asyncio
import base64
import json
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from ipaddress import ip_network
from typing import Annotated, Any

import httpx
import pytest
import pytest_asyncio
from fastapi import APIRouter, BackgroundTasks, Depends, FastAPI, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError, OperationalError, ProgrammingError
from sqlalchemy.exc import TimeoutError as PoolTimeout

from prospektor.core import ids
from prospektor.core.audit import Actor, audit
from prospektor.core.crypto import generate_key
from prospektor.core.principal import Principal
from prospektor.core.ratelimit import MemoryRateLimiter
from prospektor.db import models
from prospektor.db.engine import create_engine, create_session_factory, set_org
from prospektor.interfaces.api_v2 import app as app_module
from prospektor.interfaces.api_v2.app import MIDDLEWARE, create_app
from prospektor.interfaces.api_v2.deps import (
    Access,
    AuditActor,
    CurrentPrincipal,
    DbSession,
    Org,
    access_of,
    require_access,
    require_role,
    require_scope,
    require_session,
)
from prospektor.interfaces.api_v2.errors import ApiError, is_outage
from prospektor.interfaces.api_v2.limits import LimitsError, load_limits
from prospektor.interfaces.api_v2.middleware.client_addr import (
    client_address,
    rate_subject,
)
from prospektor.interfaces.api_v2.middleware.csrf import csrf_token
from prospektor.interfaces.api_v2.middleware.idempotency import request_hash
from prospektor.interfaces.api_v2.pagination import (
    PageParams,
    binding_of,
    counted_page_params,
    cut,
    decode_cursor,
    encode_cursor,
    page_params,
)
from prospektor.interfaces.api_v2.policy import API_PREFIX, route_policy
from prospektor.interfaces.api_v2.resources import Resources, deployment_of
from prospektor.interfaces.api_v2.settings import (
    ApiSettings,
    SettingsError,
    load_settings,
)
from prospektor.interfaces.api_v2.sse import (
    KEEP_ALIVE,
    RETRY_HINT,
    MemoryChannel,
    StreamSlots,
    StreamTimings,
    events_channel,
    frame,
    last_event_id,
    search_events,
    sse_response,
)
from prospektor.storage.idempotency import (
    IN_PROGRESS,
    MISMATCH,
    STARTED,
    MemoryIdempotencyStore,
    PgIdempotencyStore,
)

pytestmark = pytest.mark.asyncio

ORIGIN = "https://app.test"
SECRET = base64.b64encode(bytes(range(32))).decode()
CLIENT = ("203.0.113.9", 4321)

MEMBER = Principal(kind="user", org_id="org_a", user_id="usr_m", role="member", session_id="sess_m")
ADMIN = Principal(kind="user", org_id="org_a", user_id="usr_a", role="admin", session_id="sess_a")
ORGLESS = Principal(kind="user", user_id="usr_n", session_id="sess_n")
KEY_RW = Principal(kind="api_key", org_id="org_a", key_id="key_rw", scopes=frozenset({"read", "write"}))
KEY_RO = Principal(kind="api_key", org_id="org_a", key_id="key_ro", scopes=frozenset({"read"}))
KEY_B = Principal(kind="api_key", org_id="org_b", key_id="key_b", scopes=frozenset({"read", "write"}))


def make_settings(**overrides: Any) -> ApiSettings:
    values: dict[str, Any] = {
        "env": "test",
        "database_url": "postgresql://unused",
        "redis_url": "redis://unused",
        "secret_key": SECRET,
        "credentials_keys": f"k1:{generate_key()}",
        "public_origin": ORIGIN,
    }
    return ApiSettings(_env_file=None, **(values | overrides))


class FakeAuthenticator:
    def __init__(self) -> None:
        self.cookies = {"cookie-member": MEMBER, "cookie-admin": ADMIN, "cookie-orgless": ORGLESS}
        self.keys = {"pk_live_rw": KEY_RW, "pk_live_ro": KEY_RO, "pk_live_b": KEY_B}
        self.calls: list[tuple[str, str]] = []

    async def session(self, cookie_value: str) -> Principal | None:
        self.calls.append(("session", cookie_value))
        return self.cookies.get(cookie_value)

    async def api_key(self, token: str) -> Principal | None:
        self.calls.append(("api_key", token))
        return self.keys.get(token)


class RecordingLimiter(MemoryRateLimiter):
    def __init__(self) -> None:
        super().__init__()
        self.taken: list[str] = []

    async def take(self, buckets, cost=1):
        self.taken += [bucket.key for bucket in buckets]
        return await super().take(buckets, cost)


class FakeSession:
    def __init__(self, log: list[tuple[int, str]], number: int):
        self._log = log
        self.number = number

    async def execute(self, statement: Any, parameters: Any = None) -> None:
        self._log.append((self.number, f"execute {parameters}"))

    @asynccontextmanager
    async def begin(self) -> AsyncIterator[None]:
        self._log.append((self.number, "begin"))
        try:
            yield
        except BaseException:
            self._log.append((self.number, "rollback"))
            raise
        self._log.append((self.number, "commit"))


class FakeSessions:
    """Stands in for an `async_sessionmaker`: each call is a new session with its own number."""

    def __init__(self) -> None:
        self.log: list[tuple[int, str]] = []
        self.opened = 0

    @asynccontextmanager
    async def __call__(self) -> AsyncIterator[FakeSession]:
        self.opened += 1
        yield FakeSession(self.log, self.opened)


class Thing(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    size: int = 1


class Harness:
    def __init__(self, **settings: Any):
        self.authenticator = FakeAuthenticator()
        self.limiter = RecordingLimiter()
        self.idempotency = MemoryIdempotencyStore()
        self.sessions = FakeSessions()
        self.resources = Resources(
            settings=make_settings(**settings),
            sessions=self.sessions,
            authenticator=self.authenticator,
            limiter=self.limiter,
            idempotency=self.idempotency,
        )
        self.created: list[str] = []
        self.actors: list[Actor] = []
        self.gate: asyncio.Event | None = None
        self.delay = 0.0
        self.app = create_app(resources=self.resources)
        self.app.include_router(self._routes(), prefix=API_PREFIX)

    def _routes(self) -> APIRouter:
        router = APIRouter()
        harness = self

        @router.get("/t/open")
        async def open_route(request: Request) -> dict[str, Any]:
            return {"addr": request.state.client_addr, "request_id": request.state.request_id}

        @router.get("/t/me")
        async def me(principal: Annotated[Principal, Depends(require_scope("read"))]) -> dict[str, Any]:
            return {"kind": principal.kind, "actor": principal.actor_id}

        @router.post("/t/things", status_code=201)
        @route_policy(idempotent=True)
        async def create_thing(
            thing: Thing, principal: Annotated[Principal, Depends(require_scope("write"))]
        ) -> dict[str, Any]:
            if harness.gate is not None:
                await harness.gate.wait()
            if thing.name == "boom":
                raise RuntimeError("database fell over: password=hunter2")
            harness.created.append(thing.name)
            return {"id": len(harness.created), "name": thing.name}

        @router.post("/t/plain", status_code=201)
        async def plain(thing: Thing, principal: Annotated[Principal, Depends(require_scope("write"))]) -> dict:
            harness.created.append(thing.name)
            return {"id": len(harness.created)}

        @router.post("/t/in-transaction", status_code=202)
        @route_policy(idempotent=True, rate_class="search_submit")
        async def in_transaction(request: Request, session: DbSession, org: Org) -> dict[str, Any]:
            harness.created.append("submitted")
            body = {"id": "srch_1", "org": org.org_id}
            await request.state.idempotency.complete(session, 202, body)
            return body

        @router.post("/t/admin")
        async def admin(principal: Annotated[Principal, Depends(require_role("admin"))]) -> dict[str, str]:
            return {"ok": "admin"}

        @router.post("/t/any-session")
        async def any_session(principal: Annotated[Principal, Depends(require_session())]) -> dict[str, str]:
            return {"ok": "session"}

        @router.post("/t/login")
        @route_policy(rate_class="auth", origin_check=True)
        async def login(thing: Thing) -> dict[str, str]:
            return {"ok": "login"}

        @router.post("/t/webhook")
        @route_policy(rate_class="webhook")
        async def webhook(request: Request) -> dict[str, int]:
            return {"bytes": len(await request.body())}

        @router.post("/t/upload")
        @route_policy(upload=True)
        async def upload(request: Request, principal: CurrentPrincipal) -> dict[str, int]:
            return {"bytes": len(await request.body())}

        @router.get("/t/db")
        async def db(session: DbSession, org: Org) -> dict[str, Any]:
            await asyncio.sleep(0)
            harness.sessions.log.append((session.number, "handler"))
            return {"org": org.org_id, "actor": org.actor_id, "session": session.number}

        @router.post("/t/db-fails")
        async def db_fails(session: DbSession, org: Org) -> dict[str, Any]:
            raise ApiError(409, "conflict", "No.")

        @router.post("/t/audited")
        async def audited(session: DbSession, actor: AuditActor) -> dict[str, Any]:
            harness.actors.append(actor)
            return {}

        @router.get("/t/boom")
        async def boom() -> None:
            raise RuntimeError("secret stack detail")

        @router.get("/t/outage")
        async def outage(session: DbSession) -> None:
            raise OperationalError("SELECT 1", {}, ConnectionRefusedError("postgres://api:hunter2@db is down"))

        @router.get("/t/slow")
        async def slow(session: DbSession) -> dict[str, str]:
            await asyncio.sleep(harness.delay)
            return {"ok": "slow"}

        @router.get("/t/slow-stream")
        @route_policy(streaming=True)
        async def slow_stream() -> dict[str, str]:
            await asyncio.sleep(harness.delay)
            return {"ok": "stream"}

        @router.post("/t/late-work")
        async def late_work(background: BackgroundTasks) -> dict[str, str]:
            async def after_the_response() -> None:
                await asyncio.sleep(harness.delay)
                harness.created.append("sent after the response")

            background.add_task(after_the_response)
            return {"ok": "answered"}

        return router

    def client(self, peer: tuple[str, int] = CLIENT) -> httpx.AsyncClient:
        transport = httpx.ASGITransport(app=self.app, client=peer)
        return httpx.AsyncClient(transport=transport, base_url=ORIGIN)

    def session_headers(self, principal: Principal = MEMBER, cookie: str = "cookie-member") -> dict[str, str]:
        token = csrf_token(self.resources.settings.secret_bytes, principal.session_id or "")
        return {"Cookie": f"__Host-pk_session={cookie}", "Origin": ORIGIN, "X-CSRF-Token": token}


def key(token: str = "pk_live_rw") -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def error_of(response: httpx.Response) -> dict[str, Any]:
    body = response.json()
    assert set(body) == {"error"}
    assert body["error"]["request_id"] == response.headers["X-Request-Id"]
    return body["error"]


@pytest.fixture
def harness() -> Harness:
    return Harness()


# Settings


async def test_settings_refuse_to_start_naming_each_missing_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("DATABASE_URL", "REDIS_URL", "SECRET_KEY", "CREDENTIALS_KEYS", "ENV", "PUBLIC_ORIGIN"):
        monkeypatch.delenv(f"PROSPEKTOR_{name}", raising=False)

    with pytest.raises(SettingsError) as raised:
        load_settings()

    message = str(raised.value)
    for name in ("DATABASE_URL", "REDIS_URL", "SECRET_KEY", "CREDENTIALS_KEYS"):
        assert f"PROSPEKTOR_{name}: is required" in message


async def test_settings_load_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PROSPEKTOR_DATABASE_URL", "postgresql://api@db/prospektor")
    monkeypatch.setenv("PROSPEKTOR_REDIS_URL", "redis://redis:6379/0")
    monkeypatch.setenv("PROSPEKTOR_SECRET_KEY", SECRET)
    monkeypatch.setenv("PROSPEKTOR_CREDENTIALS_KEYS", f"k2:{generate_key()},k1:{generate_key()}")
    monkeypatch.setenv("PROSPEKTOR_TRUSTED_PROXIES", "10.0.0.0/8, 172.16.0.0/12")
    monkeypatch.setenv("PROSPEKTOR_FEATURES", "scoring,browser_crawl")
    monkeypatch.setenv("PROSPEKTOR_ENV", "dev")
    monkeypatch.delenv("PROSPEKTOR_PUBLIC_ORIGIN", raising=False)

    settings = load_settings()

    assert settings.proxy_networks == (ip_network("10.0.0.0/8"), ip_network("172.16.0.0/12"))
    assert settings.features == ("scoring", "browser_crawl")
    assert settings.key_ring().primary_id == "k2"
    assert settings.origin == "http://localhost:3220"
    assert settings.session_cookie_name == "__Host-pk_session"
    assert (settings.api_host, settings.api_port) == ("127.0.0.1", 8220)
    assert SECRET not in repr(settings)


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"env": "prod", "public_origin": None}, "PROSPEKTOR_PUBLIC_ORIGIN is required"),
        ({"env": "prod", "email_mode": "log"}, "PROSPEKTOR_EMAIL_MODE=log is refused"),
        ({"secret_key": "short"}, "at least 32 random bytes"),
        ({"credentials_keys": "k1:nope"}, "not 32 bytes"),
        ({"trusted_proxies": "10.0.0.0/33"}, "does not appear to be"),
        ({"features": "scoring,telepathy"}, "unknown features"),
    ],
)
async def test_settings_refuse_malformed_values(overrides: dict[str, Any], expected: str) -> None:
    with pytest.raises(ValueError, match=expected):
        make_settings(**overrides)


async def test_main_exits_with_the_message_instead_of_a_trace(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("DATABASE_URL", "REDIS_URL", "SECRET_KEY", "CREDENTIALS_KEYS"):
        monkeypatch.delenv(f"PROSPEKTOR_{name}", raising=False)
    monkeypatch.setattr(app_module.uvicorn, "run", lambda *a, **k: pytest.fail("must not start"))

    with pytest.raises(SystemExit) as raised:
        app_module.main()

    assert "PROSPEKTOR_DATABASE_URL: is required" in str(raised.value)


async def test_limit_overrides_come_from_the_environment() -> None:
    limits = load_limits({"PROSPEKTOR_RL_READ_KEY": "30/3", "PROSPEKTOR_RL_SEARCH_SUBMIT_ORG": "2/1"})

    assert limits.rate("read", "key").minute_limit == 30
    assert limits.rate("read", "user").minute_limit == 600
    assert limits.rate("search_submit", "org").burst == 1
    assert limits.rate("read", "ip") is None
    assert limits.rate("public", "ip").burst == 5
    with pytest.raises(LimitsError, match="PROSPEKTOR_RL_WRITE_ORG"):
        load_limits({"PROSPEKTOR_RL_WRITE_ORG": "fast"})


# System endpoints


async def test_health_meta_and_the_root_probe(harness: Harness) -> None:
    harness.resources.settings = make_settings(features="scoring", signup_credits=500)
    async with harness.client() as client:
        health, root, meta = await asyncio.gather(
            client.get("/api/v2/health"), client.get("/health"), client.get("/api/v2/meta")
        )

    assert health.status_code == root.status_code == 200
    assert health.json() == root.json() == {"status": "ok"}
    body = meta.json()
    assert body["env"] == "test"
    assert body["features"] == {
        "scoring": True,
        "verification": False,
        "email_finding": False,
        "browser_crawl": False,
    }
    assert body["limits"] == {"export_sync_rows": 10_000, "bulk_selection": 10_000}
    assert (body["signup_mode"], body["signup_credits"], body["email_mode"]) == ("open", 500, "off")
    assert body["email_verification_required"] is False
    assert body["version"]
    # Exempt from limits: nothing was taken and no limit headers were sent.
    assert harness.limiter.taken == []
    assert "X-RateLimit-Limit" not in health.headers


async def test_ready_reports_each_failed_check(harness: Harness) -> None:
    async def up() -> bool:
        return True

    async def down() -> bool:
        raise ConnectionError("refused")

    harness.resources.ready_checks = {"postgres": up, "redis": up, "queue": up}
    async with harness.client() as client:
        ready = await client.get("/api/v2/ready")
        harness.resources.ready_checks = {"postgres": up, "redis": down, "queue": down}
        degraded = await client.get("/api/v2/ready")

    assert (ready.status_code, ready.json()) == (200, {"status": "ok"})
    assert degraded.status_code == 503
    assert degraded.json() == {"status": "degraded", "checks": {"postgres": True, "redis": False, "queue": False}}


async def test_docs_are_off_in_production() -> None:
    async with Harness().client() as client:
        assert (await client.get("/api/v2/docs")).status_code == 200
        paths = (await client.get("/api/v2/openapi.json")).json()["paths"]
    assert "/api/v2/meta" in paths and "/health" not in paths

    async with Harness(env="prod").client() as client:
        assert (await client.get("/api/v2/docs")).status_code == 404


# Request id, error envelope, security headers


async def test_request_id_is_made_echoed_or_replaced(harness: Harness) -> None:
    async with harness.client() as client:
        made = await client.get("/api/v2/t/open")
        echoed = await client.get("/api/v2/t/open", headers={"X-Request-Id": "trace-abc_123.x"})
        replaced = await client.get("/api/v2/t/open", headers={"X-Request-Id": "bad id\twith spaces"})

    assert made.headers["X-Request-Id"].startswith("req_")
    assert made.json()["request_id"] == made.headers["X-Request-Id"]
    assert echoed.headers["X-Request-Id"] == "trace-abc_123.x"
    assert replaced.headers["X-Request-Id"].startswith("req_")


async def test_every_failure_uses_the_one_envelope(harness: Harness) -> None:
    async with harness.client() as client:
        missing = await client.get("/api/v2/nowhere", headers=key())
        method = await client.delete("/api/v2/t/me", headers=key())
        invalid = await client.post("/api/v2/t/things", headers=key(), json={"size": "big", "extra": 1})
        malformed = await client.post(
            "/api/v2/t/things", headers=key() | {"Content-Type": "application/json"}, content=b"{not json"
        )
        crashed = await client.get("/api/v2/t/boom", headers=key())

    assert (missing.status_code, error_of(missing)["code"]) == (404, "not_found")
    assert (method.status_code, error_of(method)["code"]) == (405, "method_not_allowed")
    assert invalid.status_code == 422
    failed = error_of(invalid)
    assert failed["code"] == "validation_failed"
    assert set(failed["fields"]) == {"name", "size", "extra"}
    assert (malformed.status_code, error_of(malformed)["code"]) == (400, "bad_request")
    assert crashed.status_code == 500
    internal = error_of(crashed)
    assert internal["code"] == "internal"
    assert "secret stack detail" not in crashed.text and "Traceback" not in crashed.text
    assert set(internal) == {"code", "message", "request_id"}


async def test_security_headers(harness: Harness) -> None:
    async with harness.client() as client:
        anonymous = await client.get("/api/v2/t/open")
        authenticated = await client.get("/api/v2/t/me", headers=key())

    for response in (anonymous, authenticated):
        assert response.headers["X-Content-Type-Options"] == "nosniff"
        assert response.headers["X-Frame-Options"] == "DENY"
        assert "Strict-Transport-Security" not in response.headers
    assert "Cache-Control" not in anonymous.headers
    assert authenticated.headers["Cache-Control"] == "no-store"

    async with Harness(env="prod").client() as client:
        assert "max-age=" in (await client.get("/api/v2/health")).headers["Strict-Transport-Security"]


# Client address

PROXIES = (ip_network("10.0.0.0/8"), ip_network("fd00::/8"))


@pytest.mark.parametrize(
    ("peer", "forwarded", "expected"),
    [
        # An untrusted peer's header is ignored: it could say anything.
        ("203.0.113.9", "1.2.3.4", "203.0.113.9"),
        ("203.0.113.9", None, "203.0.113.9"),
        ("10.0.0.2", "198.51.100.7", "198.51.100.7"),
        # The client wrote the left part itself; only what our proxy appended counts.
        ("10.0.0.2", "1.1.1.1, 198.51.100.7", "198.51.100.7"),
        ("10.0.0.2", "198.51.100.7, 10.0.0.9", "198.51.100.7"),
        ("10.0.0.2", "10.0.0.8, 10.0.0.9", "10.0.0.8"),
        ("10.0.0.2", None, "10.0.0.2"),
        ("10.0.0.2", "", "10.0.0.2"),
        ("10.0.0.2", "garbage", "10.0.0.2"),
        ("10.0.0.2", "198.51.100.7, garbage, 10.0.0.9", "10.0.0.9"),
        ("fd00::2", "2001:db8::1", "2001:db8::1"),
        ("10.0.0.2", "[2001:db8::1]", "2001:db8::1"),
        ("::ffff:10.0.0.2", "198.51.100.7", "198.51.100.7"),
        (None, "198.51.100.7", "unknown"),
        ("testclient", "198.51.100.7", "testclient"),
    ],
)
async def test_trusted_proxy_address_parsing(peer: str | None, forwarded: str | None, expected: str) -> None:
    assert client_address(peer, forwarded, PROXIES) == expected


async def test_ipv6_addresses_are_limited_by_their_64() -> None:
    assert rate_subject("2001:db8:1:2:aaaa::1") == rate_subject("2001:db8:1:2:bbbb::2") == "2001:db8:1:2::/64"
    assert rate_subject("2001:db8:1:3::1") != rate_subject("2001:db8:1:2::1")
    assert rate_subject("198.51.100.7") == "198.51.100.7"
    assert rate_subject("unknown") == "unknown"


async def test_forwarded_for_is_believed_only_from_a_trusted_proxy() -> None:
    harness = Harness(trusted_proxies="10.0.0.0/8")
    forwarded = {"X-Forwarded-For": "198.51.100.7"}
    async with harness.client(peer=("10.0.0.2", 1)) as via_proxy, harness.client(peer=("203.0.113.9", 1)) as direct:
        proxied = await via_proxy.get("/api/v2/t/open", headers=forwarded)
        spoofed = await direct.get("/api/v2/t/open", headers=forwarded)

    assert proxied.json()["addr"] == "198.51.100.7"
    assert spoofed.json()["addr"] == "203.0.113.9"


# Body limit


async def test_body_limit_by_declared_length_runs_before_authentication() -> None:
    harness = Harness(json_body_max_bytes=64, upload_body_max_bytes=256)
    async with harness.client() as client:
        refused = await client.post("/api/v2/t/things", headers=key(), content=b"x" * 65)
        upload = await client.post("/api/v2/t/upload", headers=key(), content=b"x" * 200)
        too_big_upload = await client.post("/api/v2/t/upload", headers=key(), content=b"x" * 257)

    assert refused.status_code == 413
    assert error_of(refused)["code"] == "payload_too_large"
    assert error_of(refused)["details"] == {"max_bytes": 64}
    assert (upload.status_code, upload.json()) == (200, {"bytes": 200})
    assert too_big_upload.status_code == 413
    # Rejected before any authentication work: only the upload that fitted was looked up.
    assert harness.authenticator.calls == [("api_key", "pk_live_rw")]


async def test_body_limit_counts_a_chunked_body() -> None:
    harness = Harness(json_body_max_bytes=64)

    async def chunks() -> AsyncIterator[bytes]:
        for _ in range(10):
            yield b"y" * 10

    async with harness.client() as client:
        through_handler = await client.post("/api/v2/t/webhook", content=chunks())
        through_idempotency = await client.post(
            "/api/v2/t/things", headers=key() | {"Idempotency-Key": "k-1"}, content=chunks()
        )
        through_validation = await client.post(
            "/api/v2/t/plain", headers=key() | {"Content-Type": "application/json"}, content=chunks()
        )

    for response in (through_handler, through_idempotency, through_validation):
        assert response.status_code == 413
        assert error_of(response)["code"] == "payload_too_large"
    assert harness.created == []
    assert harness.idempotency._rows == {}


# Authentication


async def test_a_key_authenticates_by_either_header(harness: Harness) -> None:
    async with harness.client() as client:
        bearer = await client.get("/api/v2/t/me", headers=key())
        clay = await client.get("/api/v2/t/me", headers={"X-API-Key": "pk_live_ro"})

    assert bearer.json() == {"kind": "api_key", "actor": "key_rw"}
    assert clay.json() == {"kind": "api_key", "actor": "key_ro"}


async def test_a_bad_key_is_401_and_then_throttled_by_address(harness: Harness) -> None:
    async with harness.client() as client:
        first = await client.get("/api/v2/t/me", headers=key("pk_live_guess"))
        answers = [await client.get("/api/v2/t/me", headers=key(f"pk_live_{n}")) for n in range(30)]
    async with harness.client(peer=("198.51.100.1", 1)) as elsewhere:
        other_address = await elsewhere.get("/api/v2/t/me", headers=key("pk_live_guess"))

    assert first.status_code == 401
    assert first.headers["WWW-Authenticate"] == "Bearer"
    assert error_of(first)["code"] == "unauthenticated"
    # Burst 30 for the address: the 31st guess is refused before it is answered.
    assert [r.status_code for r in answers] == [401] * 29 + [429]
    throttled = error_of(answers[-1])
    assert throttled["code"] == "rate_limited"
    assert throttled["details"]["class"] == "unauthenticated" and throttled["details"]["scope"] == "ip"
    assert int(answers[-1].headers["Retry-After"]) >= 1
    assert other_address.status_code == 401


async def test_session_cookie_and_a_stale_cookie(harness: Harness) -> None:
    async with harness.client() as client:
        member = await client.get("/api/v2/t/me", headers={"Cookie": "__Host-pk_session=cookie-member"})
        stale_protected = await client.get("/api/v2/t/me", headers={"Cookie": "__Host-pk_session=gone"})
        # A stale cookie must not block a route that needs no session, such as signing in again.
        stale_open = await client.get("/api/v2/t/open", headers={"Cookie": "__Host-pk_session=gone"})
        none = await client.get("/api/v2/t/me")
        other_cookie = await client.get("/api/v2/t/me", headers={"Cookie": "pk_session=cookie-member"})

    assert member.json() == {"kind": "user", "actor": "usr_m"}
    assert (stale_protected.status_code, error_of(stale_protected)["code"]) == (401, "unauthenticated")
    assert "WWW-Authenticate" not in stale_protected.headers
    assert stale_open.status_code == 200
    assert none.status_code == other_cookie.status_code == 401


async def test_when_both_are_sent_the_key_is_used(harness: Harness) -> None:
    async with harness.client() as client:
        both = await client.get("/api/v2/t/me", headers=key() | {"Cookie": "__Host-pk_session=cookie-member"})
        # The cookie is ignored outright, so a bad key is not rescued by a good cookie.
        bad_key = await client.get(
            "/api/v2/t/me", headers=key("pk_live_x") | {"Cookie": "__Host-pk_session=cookie-member"}
        )

    assert both.json()["kind"] == "api_key"
    assert bad_key.status_code == 401
    assert ("session", "cookie-member") not in harness.authenticator.calls


# Roles and scopes


async def test_access_rules(harness: Harness) -> None:
    member, admin = harness.session_headers(), harness.session_headers(ADMIN, "cookie-admin")
    orgless = harness.session_headers(ORGLESS, "cookie-orgless")
    async with harness.client() as client:
        low_role = await client.post("/api/v2/t/admin", headers=member)
        high_role = await client.post("/api/v2/t/admin", headers=admin)
        key_on_session_route = await client.post("/api/v2/t/admin", headers=key())
        key_on_any_session = await client.post("/api/v2/t/any-session", headers=key())
        no_scope = await client.post("/api/v2/t/things", headers=key("pk_live_ro"), json={"name": "a"})
        no_org = await client.get("/api/v2/t/me", headers=orgless)
        no_org_any = await client.post("/api/v2/t/any-session", headers=orgless)
        no_org_context = await client.get("/api/v2/t/db", headers=orgless)

    assert (low_role.status_code, error_of(low_role)["code"]) == (403, "forbidden")
    assert high_role.status_code == 200
    assert (key_on_session_route.status_code, error_of(key_on_session_route)["code"]) == (403, "session_required")
    assert error_of(key_on_any_session)["code"] == "session_required"
    assert (no_scope.status_code, error_of(no_scope)["code"]) == (403, "insufficient_scope")
    assert error_of(no_scope)["details"] == {"required": "write"}
    assert (no_org.status_code, error_of(no_org)["code"]) == (403, "no_active_org")
    assert no_org_any.status_code == 200
    assert error_of(no_org_context)["code"] == "no_active_org"


async def test_the_access_rule_is_readable_from_the_dependency() -> None:
    assert access_of(require_role("admin")) == Access(role="admin")
    assert access_of(require_role("admin")).session_only
    assert access_of(require_scope("enrich")) == Access(role="member", scope="enrich")
    assert access_of(require_access("owner", "write")) == Access(role="owner", scope="write")
    assert access_of(require_session()) == Access()
    assert access_of(len) is None


# CSRF


async def test_csrf_checks_origin_token_and_content_type(harness: Harness) -> None:
    good = harness.session_headers(ADMIN, "cookie-admin")
    cases = {
        "ok": good,
        "origin": good | {"Origin": "https://evil.test"},
        "same-site": {k: v for k, v in good.items() if k != "Origin"} | {"Sec-Fetch-Site": "same-site"},
        "no-origin": {k: v for k, v in good.items() if k != "Origin"},
        "same-origin": {k: v for k, v in good.items() if k != "Origin"} | {"Sec-Fetch-Site": "same-origin"},
        "token": good | {"X-CSRF-Token": "wrong"},
        "no-token": {k: v for k, v in good.items() if k != "X-CSRF-Token"},
        # Another session's token is not this session's.
        "other-token": good | {"X-CSRF-Token": harness.session_headers()["X-CSRF-Token"]},
    }
    async with harness.client() as client:
        results = {name: await client.post("/api/v2/t/admin", headers=headers) for name, headers in cases.items()}
        form = await client.post("/api/v2/t/admin", headers=good, data={"a": "b"})
        by_key = await client.post("/api/v2/t/things", headers=key(), json={"name": "a"})
        read = await client.get("/api/v2/t/me", headers={"Cookie": "__Host-pk_session=cookie-admin"})

    assert results["ok"].status_code == results["same-origin"].status_code == 200
    reasons = {name: error_of(r)["details"]["reason"] for name, r in results.items() if r.status_code == 403}
    assert reasons == {
        "origin": "origin",
        "same-site": "origin",
        "no-origin": "origin",
        "token": "token",
        "no-token": "token",
        "other-token": "token",
    }
    assert all(error_of(r)["code"] == "csrf_failed" for name, r in results.items() if name in reasons)
    assert (form.status_code, error_of(form)["details"]["reason"]) == (403, "content_type")
    # A key is never sent by a browser on its own; a read changes nothing.
    assert by_key.status_code == 201
    assert read.status_code == 200


async def test_a_write_before_a_session_exists_gets_the_origin_and_content_type_checks(harness: Harness) -> None:
    async with harness.client() as client:
        ours = await client.post("/api/v2/t/login", headers={"Origin": ORIGIN}, json={"name": "a"})
        forged = await client.post("/api/v2/t/login", headers={"Origin": "https://evil.test"}, json={"name": "a"})
        form = await client.post("/api/v2/t/login", headers={"Origin": ORIGIN}, data={"name": "a"})
        # A provider's webhook has no Origin and is not a browser: its route does not ask for the check.
        webhook = await client.post("/api/v2/t/webhook", content=b"{}")

    assert ours.status_code == 200
    assert (forged.status_code, error_of(forged)["code"]) == (403, "csrf_failed")
    assert error_of(form)["details"]["reason"] == "content_type"
    assert webhook.status_code == 200


async def test_a_request_refused_by_csrf_is_not_counted_against_the_org(harness: Harness) -> None:
    headers = harness.session_headers() | {"Origin": "https://evil.test", "Idempotency-Key": "k-1"}
    async with harness.client() as client:
        refused = await client.post("/api/v2/t/things", headers=headers, json={"name": "a"})

    assert refused.status_code == 403
    assert harness.limiter.taken == []
    assert harness.idempotency._rows == {}
    assert harness.created == []


# Rate limiting


async def test_limit_headers_come_from_the_tightest_bucket(harness: Harness) -> None:
    async with harness.client() as client:
        response = await client.get("/api/v2/t/me", headers=key())

    # read: key 300/100, org 1500/500. The key bucket has fewer tokens left.
    assert response.headers["X-RateLimit-Limit"] == "300"
    assert response.headers["X-RateLimit-Remaining"] == "99"
    assert response.headers["X-RateLimit-Reset"] == "1"
    assert harness.limiter.taken == ["pk:rl:api:read:key:key_rw", "pk:rl:api:read:org:org_a"]


async def test_429_with_retry_after_and_nothing_else_consumed() -> None:
    harness = Harness()
    harness.resources.limits = load_limits({"PROSPEKTOR_RL_WRITE_KEY": "6/2"})
    headers = key() | {"Idempotency-Key": "k-1"}
    async with harness.client() as client:
        allowed = [await client.post("/api/v2/t/things", headers=key(), json={"name": f"n{i}"}) for i in range(2)]
        refused = await client.post("/api/v2/t/things", headers=headers, json={"name": "late"})

    assert [r.status_code for r in allowed] == [201, 201]
    assert refused.status_code == 429
    error = error_of(refused)
    assert error["code"] == "rate_limited"
    assert error["details"] == {"class": "write", "scope": "key", "retry_after": 10}
    assert error["message"] == "Too many requests. Try again in 10 seconds."
    assert refused.headers["Retry-After"] == "10"
    assert refused.headers["X-RateLimit-Limit"] == "6"
    assert refused.headers["X-RateLimit-Remaining"] == "0"
    # A refused request runs nothing and leaves no idempotency record.
    assert harness.created == ["n0", "n1"]
    assert harness.idempotency._rows == {}
    # Nor did it take from the org bucket: the two allowed requests are all it has seen.
    assert 98 <= harness.limiter._buckets["pk:rl:api:write:org:org_a"][0] < 98.5


async def test_two_keys_of_one_org_share_the_org_bucket() -> None:
    harness = Harness()
    harness.resources.limits = load_limits({"PROSPEKTOR_RL_READ_ORG": "6/3"})
    async with harness.client() as client:
        answers = [
            await client.get("/api/v2/t/me", headers=key(token))
            for token in ("pk_live_rw", "pk_live_ro", "pk_live_rw", "pk_live_ro")
        ]
        other_org = await client.get("/api/v2/t/me", headers=key("pk_live_b"))

    assert [r.status_code for r in answers] == [200, 200, 200, 429]
    assert error_of(answers[-1])["details"]["scope"] == "org"
    assert other_org.status_code == 200


async def test_anonymous_requests_are_counted_by_address(harness: Harness) -> None:
    async with harness.client() as client:
        await client.get("/api/v2/t/me")  # will be 401: the unauthenticated class
        await client.post("/api/v2/t/login", headers={"Origin": ORIGIN}, json={"name": "a"})
        await client.post("/api/v2/t/webhook", content=b"{}")
    async with harness.client(peer=("2001:db8:1:2:abcd::9", 1)) as v6:
        await v6.get("/api/v2/t/me")

    assert harness.limiter.taken == [
        "pk:rl:api:unauthenticated:ip:203.0.113.9",
        "pk:rl:api:auth:ip:203.0.113.9",
        "pk:rl:api:webhook:ip:203.0.113.9",
        "pk:rl:api:unauthenticated:ip:2001:db8:1:2::/64",
    ]


async def test_the_master_switch_turns_inbound_limits_off() -> None:
    harness = Harness(rl_enabled=False)
    async with harness.client() as client:
        response = await client.get("/api/v2/t/me", headers=key())
        bad = await client.get("/api/v2/t/me", headers=key("pk_live_x"))

    assert response.status_code == 200 and bad.status_code == 401
    assert "X-RateLimit-Limit" not in response.headers
    assert harness.limiter.taken == []


async def test_concurrent_requests_never_exceed_the_bucket() -> None:
    harness = Harness()
    harness.resources.limits = load_limits({"PROSPEKTOR_RL_READ_KEY": "1/5"})
    async with harness.client() as client:
        answers = await asyncio.gather(*(client.get("/api/v2/t/me", headers=key()) for _ in range(40)))

    assert sorted(r.status_code for r in answers) == [200] * 5 + [429] * 35


# Idempotency


async def test_replay_returns_the_stored_response_and_runs_nothing(harness: Harness) -> None:
    headers = key() | {"Idempotency-Key": "k-1"}
    async with harness.client() as client:
        first = await client.post("/api/v2/t/things", headers=headers, json={"name": "a", "size": 2})
        # The same JSON with another key order and spacing is the same request.
        again = await client.post(
            "/api/v2/t/things",
            headers=headers | {"Content-Type": "application/json"},
            content=b'{ "size": 2, "name": "a" }',
        )
        different = await client.post("/api/v2/t/things", headers=headers, json={"name": "b"})
        other_key = await client.post("/api/v2/t/things", headers=key() | {"Idempotency-Key": "k-2"}, json={"name": "a"})
        other_org = await client.post(
            "/api/v2/t/things", headers=key("pk_live_b") | {"Idempotency-Key": "k-1"}, json={"name": "a", "size": 2}
        )

    assert (first.status_code, first.json()) == (201, {"id": 1, "name": "a"})
    assert "Idempotent-Replayed" not in first.headers
    assert (again.status_code, again.json()) == (201, {"id": 1, "name": "a"})
    assert again.headers["Idempotent-Replayed"] == "true"
    assert (different.status_code, error_of(different)["code"]) == (422, "idempotency_key_reuse")
    assert other_key.json()["id"] == 2
    # The key is scoped to the organisation: another org's same key is its own request.
    assert other_org.json()["id"] == 3
    assert harness.created == ["a", "a", "a"]
    assert ("org_a", "POST /t/things", "k-1") in harness.idempotency._rows


async def test_a_concurrent_duplicate_does_not_run_the_handler_twice(harness: Harness) -> None:
    harness.gate = asyncio.Event()
    headers = key() | {"Idempotency-Key": "race"}
    async with harness.client() as client:
        requests = [
            asyncio.create_task(client.post("/api/v2/t/things", headers=headers, json={"name": "once"}))
            for _ in range(25)
        ]
        # Every duplicate has arrived while the first is still inside the handler.
        done, pending = await asyncio.wait(requests, timeout=0.2)
        assert len(pending) == 1
        harness.gate.set()
        answers = await asyncio.gather(*requests)
        after = await client.post("/api/v2/t/things", headers=headers, json={"name": "once"})

    assert harness.created == ["once"]
    assert sorted(r.status_code for r in answers) == [201] + [409] * 24
    assert {error_of(r)["code"] for r in answers if r.status_code == 409} == {"idempotency_in_progress"}
    assert (after.status_code, after.headers["Idempotent-Replayed"]) == (201, "true")


async def test_a_5xx_is_not_stored_so_the_retry_runs_again(harness: Harness) -> None:
    headers = key() | {"Idempotency-Key": "k-5xx"}
    async with harness.client() as client:
        crashed = await client.post("/api/v2/t/things", headers=headers, json={"name": "boom"})
        assert harness.idempotency._rows == {}
        retried = await client.post("/api/v2/t/things", headers=headers, json={"name": "boom"})
        # A stored 4xx replays: the request was understood and refused.
        refused = await client.post("/api/v2/t/things", headers=key() | {"Idempotency-Key": "k-4xx"}, json={})
        refused_again = await client.post("/api/v2/t/things", headers=key() | {"Idempotency-Key": "k-4xx"}, json={})

    assert crashed.status_code == retried.status_code == 500
    assert "hunter2" not in crashed.text
    assert "Idempotent-Replayed" not in retried.headers
    assert refused.status_code == refused_again.status_code == 422
    assert refused_again.headers["Idempotent-Replayed"] == "true"


async def test_the_key_is_validated_and_ignored_where_it_is_not_honoured(harness: Harness) -> None:
    async with harness.client() as client:
        too_long = await client.post("/api/v2/t/things", headers=key() | {"Idempotency-Key": "x" * 129}, json={"name": "a"})
        spaced = await client.post("/api/v2/t/things", headers=key() | {"Idempotency-Key": "a b"}, json={"name": "a"})
        plain = [
            await client.post("/api/v2/t/plain", headers=key() | {"Idempotency-Key": "k-1"}, json={"name": "a"})
            for _ in range(2)
        ]

    for response in (too_long, spaced):
        assert response.status_code == 422
        assert "Idempotency-Key" in error_of(response)["fields"]
    assert [r.json()["id"] for r in plain] == [1, 2]
    assert harness.idempotency._rows == {}


async def test_a_handler_can_store_its_response_inside_its_own_transaction(harness: Harness) -> None:
    headers = key() | {"Idempotency-Key": "submit-1"}
    finished: list[Any] = []
    original = harness.idempotency.finish

    async def finish(org_id, route, key_, code, body, session=None):
        finished.append((code, session.number if session else None))
        await original(org_id, route, key_, code, body, session=session)

    harness.idempotency.finish = finish  # type: ignore[method-assign]
    async with harness.client() as client:
        first = await client.post("/api/v2/t/in-transaction", headers=headers)
        again = await client.post("/api/v2/t/in-transaction", headers=headers)

    assert (first.status_code, again.status_code) == (202, 202)
    assert again.json() == {"id": "srch_1", "org": "org_a"}
    assert harness.created == ["submitted"]
    # Stored once, in the handler's session; the middleware did not store it a second time.
    assert finished == [(202, 1)]
    assert harness.limiter.taken[:2] == ["pk:rl:api:search_submit:key:key_rw", "pk:rl:api:search_submit:org:org_a"]


async def test_request_hash_is_canonical() -> None:
    assert request_hash(b'{"a":1,"b":[1,2]}') == request_hash(b'{ "b": [1, 2], "a": 1 }')
    assert request_hash(b'{"a":1}') != request_hash(b'{"a":2}')
    assert request_hash(b"not json") != request_hash(b"not  json")
    assert len(request_hash(b"")) == 32


# Order


async def test_middleware_order_is_the_design_order() -> None:
    assert [middleware.__name__ for middleware in MIDDLEWARE] == [
        "RequestIdMiddleware",
        "SecurityHeadersMiddleware",
        "RequestTimeoutMiddleware",
        "ClientAddressMiddleware",
        "BodyLimitMiddleware",
        "AuthenticationMiddleware",
        "CsrfMiddleware",
        "RateLimitMiddleware",
        "IdempotencyMiddleware",
    ]
    app = create_app(resources=Resources(settings=make_settings()))
    assert [entry.cls for entry in app.user_middleware] == list(MIDDLEWARE)


# Outages and the request timeout


async def test_a_database_outage_is_503_unavailable_and_says_nothing_about_the_database(harness: Harness, caplog) -> None:
    async with harness.client() as client:
        down = await client.get("/api/v2/t/outage", headers=key())
        crashed = await client.get("/api/v2/t/boom", headers=key())

    assert (down.status_code, error_of(down)["code"], down.headers["Retry-After"]) == (503, "unavailable", "1")
    assert "hunter2" not in down.text and "postgres" not in down.text.lower()
    assert "hunter2" not in caplog.text  # the log names the kind of failure, not the connection string
    # A fault in the code is still `500 internal`.
    assert (crashed.status_code, error_of(crashed)["code"]) == (500, "internal")


async def test_what_counts_as_an_outage() -> None:
    lost = DBAPIError("SELECT 1", {}, Exception("server closed the connection"), connection_invalidated=True)
    assert is_outage(OperationalError("SELECT 1", {}, Exception("timeout")))
    assert is_outage(PoolTimeout("QueuePool limit reached")) and is_outage(lost)
    # A constraint the code broke, or a statement it wrote wrong, is the code's fault.
    assert not is_outage(IntegrityError("INSERT", {}, Exception("duplicate key")))
    assert not is_outage(ProgrammingError("SELEC", {}, Exception("syntax error")))
    assert not is_outage(RuntimeError("anything else"))


async def test_a_request_that_does_not_answer_in_time_is_503_and_its_transaction_rolls_back() -> None:
    harness = Harness(request_timeout_seconds=0.05)
    harness.delay = 5
    async with harness.client() as client:
        started = time.monotonic()
        late = await client.get("/api/v2/t/slow", headers=key())
        took = time.monotonic() - started
        harness.delay = 0
        in_time = await client.get("/api/v2/t/slow", headers=key())

    assert (late.status_code, error_of(late)["code"]) == (503, "unavailable")
    assert took < 2
    # The cancelled handler's transaction rolled back; the next request's committed.
    assert [entry for _, entry in harness.sessions.log if entry in ("commit", "rollback")] == ["rollback", "commit"]
    assert in_time.json() == {"ok": "slow"}


async def test_a_stream_is_not_cut_by_the_request_timeout_and_zero_turns_it_off() -> None:
    harness = Harness(request_timeout_seconds=0.02)
    harness.delay = 0.2
    async with harness.client() as client:
        stream = await client.get("/api/v2/t/slow-stream")
    assert stream.json() == {"ok": "stream"}
    declared = {entry.template: entry.policy.streaming for entry in harness.app.state.pk_route_table}
    assert {path for path, streaming in declared.items() if streaming} == {
        "/searches/{search_id}/events",
        "/searches/{search_id}/export.csv",
        "/exports/{export_id}/download",
        "/objects/{key:path}",
        "/t/slow-stream",
    }

    off = Harness(request_timeout_seconds=0)
    off.delay = 0.1
    async with off.client() as client:
        assert (await client.get("/api/v2/t/slow", headers=key())).status_code == 200


async def test_the_clock_stops_when_the_response_starts_so_work_queued_behind_it_still_runs() -> None:
    harness = Harness(request_timeout_seconds=0.05)
    harness.delay = 0.2
    async with harness.client() as client:
        answered = await client.post("/api/v2/t/late-work", headers=key())
    assert answered.status_code == 200
    assert harness.created == ["sent after the response"]


async def test_a_timed_out_request_gives_up_its_idempotency_key_so_the_retry_runs() -> None:
    harness = Harness(request_timeout_seconds=0.05)
    harness.gate = asyncio.Event()  # never set: the first request hangs
    headers = key() | {"Idempotency-Key": "slow-then-retry"}
    async with harness.client() as client:
        hung = await client.post("/api/v2/t/things", headers=headers, json={"name": "once"})
        assert (hung.status_code, error_of(hung)["code"]) == (503, "unavailable")
        assert harness.idempotency._rows == {} and harness.created == []
        harness.gate.set()
        retried = await client.post("/api/v2/t/things", headers=headers, json={"name": "once"})
        replayed = await client.post("/api/v2/t/things", headers=headers, json={"name": "once"})

    assert retried.status_code == 201 and "Idempotent-Replayed" not in retried.headers
    assert replayed.headers["Idempotent-Replayed"] == "true" and harness.created == ["once"]


async def test_meta_and_the_account_services_agree_on_email_verification() -> None:
    for mode, asked, expected in (
        ("off", True, False),  # no link can be sent, so none can be required
        ("off", None, False),
        ("log", None, False),
        ("log", True, True),
        ("smtp", None, True),
        ("smtp", False, False),
    ):
        settings = make_settings(email_mode=mode, require_email_verification=asked)
        harness = Harness(email_mode=mode, require_email_verification=asked)
        async with harness.client() as client:
            reported = (await client.get("/api/v2/meta")).json()["email_verification_required"]
        assert reported is expected, (mode, asked)
        assert deployment_of(settings).verification_required is reported, (mode, asked)


# Database session


async def test_the_session_is_scoped_to_the_org_and_commits_before_the_response(harness: Harness) -> None:
    async with harness.client() as client:
        response = await client.get("/api/v2/t/db", headers=key("pk_live_b"))

    assert response.json() == {"org": "org_b", "actor": "key_b", "session": 1}
    assert harness.sessions.log == [
        (1, "begin"),
        (1, "execute {'org_id': 'org_b'}"),
        (1, "handler"),
        (1, "commit"),
    ]


async def test_the_transaction_rolls_back_when_the_handler_refuses(harness: Harness) -> None:
    async with harness.client() as client:
        response = await client.post("/api/v2/t/db-fails", headers=key())

    assert (response.status_code, error_of(response)["code"]) == (409, "conflict")
    assert [step for _, step in harness.sessions.log] == ["begin", "execute {'org_id': 'org_a'}", "rollback"]


async def test_concurrent_requests_never_share_a_session(harness: Harness) -> None:
    async with harness.client() as client:
        answers = await asyncio.gather(
            *(client.get("/api/v2/t/db", headers=key(token)) for token in ["pk_live_rw", "pk_live_b"] * 10)
        )

    assert sorted(r.json()["session"] for r in answers) == list(range(1, 21))
    # Each session was scoped once, to its own request's org, and saw only its own steps.
    by_session: dict[int, list[str]] = {}
    for number, step in harness.sessions.log:
        by_session.setdefault(number, []).append(step)
    for answer in answers:
        steps = by_session[answer.json()["session"]]
        assert steps == ["begin", f"execute {{'org_id': '{answer.json()['org']}'}}", "handler", "commit"]


# Pagination

CURSOR_SECRET = bytes(range(32))


async def test_cursor_round_trip() -> None:
    binding = binding_of(search_id="srch_1", sort="-score", has_email=True)
    cursor = encode_cursor(CURSOR_SECRET, {"score": 0.91, "id": "lead_9"}, binding)

    assert decode_cursor(CURSOR_SECRET, cursor, binding) == {"score": 0.91, "id": "lead_9"}
    assert binding_of(sort="-score", has_email=True, search_id="srch_1") == binding
    assert "lead_9" not in cursor


async def test_cursor_tamper_is_refused() -> None:
    binding = binding_of(sort="-score")
    cursor = encode_cursor(CURSOR_SECRET, {"score": 0.5, "id": "lead_1"}, binding)
    payload, signature = cursor.split(".")
    forged = base64.urlsafe_b64encode(json.dumps({"score": 0.5, "id": "lead_2"}).encode()).rstrip(b"=").decode()
    attempts = [
        f"{forged}.{signature}",  # another position under the old signature
        f"{payload}.{signature[:-2]}xx",
        payload,
        "",
        "!!!.???",
        f"{payload}.{signature}.extra",
    ]

    for attempt in attempts:
        with pytest.raises(ApiError) as raised:
            decode_cursor(CURSOR_SECRET, attempt, binding)
        assert (raised.value.status, raised.value.code) == (422, "validation_failed")
        assert "cursor" in raised.value.fields
    # Valid only with the same filters and sort, and only under our key.
    with pytest.raises(ApiError):
        decode_cursor(CURSOR_SECRET, cursor, binding_of(sort="name"))
    with pytest.raises(ApiError):
        decode_cursor(bytes(32), cursor, binding)


async def test_page_params_and_cut() -> None:
    app = FastAPI()

    @app.get("/list")
    async def listing(page: Annotated[PageParams, Depends(counted_page_params)]) -> PageParams:
        return page

    @app.get("/uncounted")
    async def uncounted(page: Annotated[PageParams, Depends(page_params)]) -> PageParams:
        return page

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN) as client:
        default = await client.get("/list")
        custom = await client.get("/list", params={"limit": 200, "cursor": "abc", "include_total": "true"})
        statuses = [(await client.get("/list", params={"limit": n})).status_code for n in (0, 201)]
        plain = await client.get("/uncounted", params={"limit": 7, "include_total": "true"})

    assert default.json() == {"limit": 50, "cursor": None, "include_total": False}
    assert custom.json() == {"limit": 200, "cursor": "abc", "include_total": True}
    assert statuses == [422, 422]
    # Only the endpoints marked (T) take `include_total`.
    assert plain.json() == {"limit": 7, "cursor": None, "include_total": False}
    assert cut([1, 2, 3], 2) == ([1, 2], True)
    assert cut([1, 2], 2) == ([1, 2], False)


# Server-sent events

FAST = StreamTimings(keepalive_s=5, repoll_s=5, fallback_poll_s=0.01, recheck_s=5, max_s=5, progress_min_s=0.05)


def stored(seq: int, type: str = "stage.progress") -> dict[str, Any]:
    return {"seq": seq, "type": type, "stage": "crawl", "at": "2026-10-04T10:00:00+00:00", "data": {}, "message": f"e{seq}"}


class FakeFeed:
    def __init__(self, events: list[dict[str, Any]] | None = None):
        self.events = events or []
        self.ended: dict[str, Any] | None = None
        self.ok = True
        self.snapshot: dict[str, Any] | None = None
        self.reads: list[int] = []
        self.after_read: Any = None

    async def events_after(self, seq: int) -> list[dict[str, Any]]:
        self.reads.append(seq)
        found = [event for event in self.events if event["seq"] > seq]
        if self.after_read is not None:
            hook, self.after_read = self.after_read, None
            await hook()
        return found

    async def progress(self) -> dict[str, Any] | None:
        return self.snapshot

    async def final(self) -> dict[str, Any] | None:
        return self.ended

    async def allowed(self) -> bool:
        return self.ok


class Stream:
    """Runs a stream in its own task and collects the frames, as the HTTP response would."""

    def __init__(self, feed: FakeFeed, channel: Any, after: int = 0, timings: StreamTimings = FAST):
        self.frames: list[str] = []
        self._task = asyncio.create_task(self._run(search_events(feed, channel, "srch_1", after, timings)))

    async def _run(self, frames: AsyncIterator[str]) -> None:
        async for line in frames:
            self.frames.append(line)

    async def until(self, count: int) -> list[str]:
        async with asyncio.timeout(2):
            while len(self.frames) < count and not self._task.done():
                await asyncio.sleep(0.001)
        return self.frames

    async def closed(self) -> list[str]:
        await asyncio.wait_for(self._task, 2)
        return self.frames

    @property
    def ids(self) -> list[int]:
        return [int(line.split("\n")[0].removeprefix("id: ")) for line in self.frames if line.startswith("id: ")]


async def test_stream_replays_after_last_event_id_then_ends() -> None:
    feed = FakeFeed([stored(1), stored(2), stored(3, "search.finished")])
    feed.ended = {"id": "srch_1", "status": "done"}
    feed.snapshot = {"leads": 3}

    frames = await Stream(feed, MemoryChannel(), after=1).closed()

    assert frames == [
        frame("status", stored(2), 2),
        frame("status", stored(3, "search.finished"), 3),
        frame("progress", {"leads": 3}),
        frame("end", {"id": "srch_1", "status": "done"}),
    ]
    assert frames[0] == (
        'id: 2\nevent: status\ndata: {"seq":2,"type":"stage.progress","stage":"crawl",'
        '"at":"2026-10-04T10:00:00+00:00","data":{},"message":"e2"}\n\n'
    )


async def test_no_event_falls_between_the_replay_and_the_follow() -> None:
    channel = MemoryChannel()
    feed = FakeFeed([stored(1), stored(2)])

    async def committed_during_the_replay() -> None:
        # The replay query has already read 1 and 2 when 3 commits and is published.
        assert channel.listeners("srch_1") == 1  # subscribed before the replay began
        feed.events.append(stored(3))
        await channel.publish("srch_1", stored(3))

    feed.after_read = committed_during_the_replay
    stream = Stream(feed, channel)
    await stream.until(3)
    # A copy of something already sent, then the next event, then the end.
    await channel.publish("srch_1", stored(2))
    feed.events.append(stored(4, "search.finished"))
    feed.ended = {"id": "srch_1", "status": "done"}
    await channel.publish("srch_1", stored(4, "search.finished"))
    await stream.closed()

    assert stream.ids == [1, 2, 3, 4]
    assert stream.frames[-1].startswith("event: end")
    assert channel.listeners("srch_1") == 0


async def test_a_gap_in_the_channel_is_filled_from_postgres_in_order() -> None:
    channel = MemoryChannel()
    feed = FakeFeed([stored(1)])
    stream = Stream(feed, channel)
    await stream.until(1)

    # Event 2's message was lost; 3 arrives. Both are stored.
    feed.events += [stored(2), stored(3)]
    await channel.publish("srch_1", stored(3))
    await stream.until(3)
    feed.ended = {"id": "srch_1", "status": "done"}
    feed.events.append(stored(4, "search.finished"))
    await channel.publish("srch_1", stored(4, "search.finished"))
    await stream.closed()

    assert stream.ids == [1, 2, 3, 4]


async def test_events_committed_just_before_the_end_are_not_lost() -> None:
    feed = FakeFeed([stored(1)])
    stream = Stream(feed, MemoryChannel(), timings=StreamTimings(repoll_s=0.01, keepalive_s=5))
    await stream.until(1)

    # The search ends with no channel message at all: the timer's re-read finds both.
    feed.events.append(stored(2, "search.finished"))
    feed.ended = {"id": "srch_1", "status": "partial"}
    frames = await stream.closed()

    assert stream.ids == [1, 2]
    assert frames[-1] == frame("end", {"id": "srch_1", "status": "partial"})


async def test_without_a_channel_the_stream_polls_postgres() -> None:
    @asynccontextmanager
    async def broken(search_id: str) -> AsyncIterator[Any]:
        raise ConnectionError("redis is down")
        yield

    feed = FakeFeed([stored(1)])
    stream = Stream(feed, broken)
    await stream.until(1)
    feed.events.append(stored(2))
    await stream.until(2)
    feed.ended = {"id": "srch_1", "status": "done"}
    await stream.closed()

    assert stream.ids == [1, 2]


async def test_a_channel_lost_midway_falls_back_to_polling() -> None:
    class Dying:
        async def get(self, timeout: float) -> None:
            raise ConnectionError("connection reset")

    @asynccontextmanager
    async def dying(search_id: str) -> AsyncIterator[Any]:
        yield Dying()

    feed = FakeFeed([stored(1)])
    stream = Stream(feed, dying)
    await stream.until(1)
    feed.events.append(stored(2))
    feed.ended = {"id": "srch_1", "status": "done"}
    await stream.closed()

    assert stream.ids == [1, 2]


async def test_stream_rechecks_the_caller_and_closes_with_an_error_event() -> None:
    feed = FakeFeed([stored(1)])
    stream = Stream(feed, MemoryChannel(), timings=StreamTimings(recheck_s=0.02))
    await stream.until(1)
    feed.ok = False

    frames = await stream.closed()

    assert frames[-1] == frame("error", {"code": "unauthenticated"})


async def test_keep_alive_on_silence_and_a_retry_hint_at_the_time_limit() -> None:
    stream = Stream(FakeFeed(), MemoryChannel(), timings=StreamTimings(keepalive_s=0.02, max_s=0.07))

    frames = await stream.closed()

    assert frames[-1] == RETRY_HINT == "retry: 1000\n\n"
    assert 1 <= frames.count(KEEP_ALIVE) <= 3
    assert set(frames) == {KEEP_ALIVE, RETRY_HINT}


async def test_a_client_slower_than_the_search_is_closed_to_resume_later() -> None:
    channel = MemoryChannel(buffer=2)
    feed = FakeFeed()
    gate = asyncio.Event()
    feed.after_read = gate.wait  # the stream is stuck in its replay while events pour in

    stream = Stream(feed, channel)
    while channel.listeners("srch_1") == 0:
        await asyncio.sleep(0)
    for seq in range(1, 6):
        await channel.publish("srch_1", stored(seq))
    gate.set()
    frames = await stream.closed()

    assert frames[-1] == RETRY_HINT
    assert channel.listeners("srch_1") == 0


async def test_ticks_become_progress_at_most_once_per_interval() -> None:
    channel = MemoryChannel()
    feed = FakeFeed()
    feed.snapshot = {"crawl_done": 0}
    stream = Stream(feed, channel)
    await stream.until(1)

    for done in range(1, 21):
        feed.snapshot = {"crawl_done": done}
        await channel.publish("srch_1", {"type": "tick", "stage": "crawl", "done": done})
    await asyncio.sleep(0.12)
    feed.ended = {"id": "srch_1", "status": "done"}
    await channel.publish("srch_1", stored(1, "search.finished"))
    feed.events.append(stored(1, "search.finished"))
    frames = await stream.closed()

    progress = [line for line in frames if line.startswith("event: progress")]
    # The snapshot on opening, then one for twenty ticks: the latest counters, not one per tick.
    assert progress == [frame("progress", {"crawl_done": 0}), frame("progress", {"crawl_done": 20})]


async def test_a_stored_event_is_followed_by_a_fresh_snapshot() -> None:
    channel = MemoryChannel()
    feed = FakeFeed()
    feed.snapshot = {"stage": "queued"}
    stream = Stream(feed, channel)
    await stream.until(1)

    # The search left the queue: the stage in the snapshot moves with the event, without a tick.
    feed.snapshot = {"stage": "discovering"}
    feed.events.append(stored(1, "search.started"))
    await channel.publish("srch_1", stored(1, "search.started"))
    frames = await stream.until(3)

    assert frames == [
        frame("progress", {"stage": "queued"}),
        frame("status", stored(1, "search.started"), 1),
        frame("progress", {"stage": "discovering"}),
    ]
    feed.ended = {"id": "srch_1", "status": "done"}
    await channel.publish("srch_1", stored(2, "search.finished"))
    await stream.closed()


async def test_the_channel_is_the_one_the_workers_publish_on() -> None:
    from prospektor.pipeline.events import StageProgress, Tick
    from prospektor.workers import runtime, stage

    assert events_channel("srch_1") == runtime.events_channel("srch_1") == "pk:evt:srch_1"
    # What the workers put on the channel is what the stream reads: `seq` or a tick.
    persisted = stage._payload(7, StageProgress(stage="crawl", done=1, total=2, failed=0))
    assert set(persisted) == {"seq", "type", "stage", "at", "data", "message"}
    assert frame("status", persisted, persisted["seq"]).startswith("id: 7\nevent: status\n")
    assert "seq" not in stage._payload(None, Tick(stage="crawl", done=1, total=2))


async def test_stream_response_headers_resume_point_and_slots() -> None:
    async def frames() -> AsyncIterator[str]:
        yield KEEP_ALIVE

    response = sse_response(frames())
    assert response.media_type == "text/event-stream"
    assert response.headers["Cache-Control"] == "no-cache, no-transform"
    assert response.headers["X-Accel-Buffering"] == "no"
    assert [last_event_id("7", None), last_event_id("7", 3), last_event_id("x", None), last_event_id(None, None)] == [7, 3, 0, 0]

    slots = StreamSlots(1)
    async with slots.hold():
        with pytest.raises(ApiError) as raised:
            async with slots.hold():
                pass
        assert raised.value.status == 429
    assert slots.open == 0


# Idempotency_keys in Postgres


@pytest_asyncio.fixture
async def pg_store(pk_migrated_database_url: str) -> AsyncIterator[tuple[PgIdempotencyStore, Any, str]]:
    owner = create_engine(pk_migrated_database_url)
    async with owner.connect() as connection:
        exists = (await connection.execute(text("SELECT to_regclass('idempotency_keys')"))).scalar_one()
    if exists is None:
        await owner.dispose()
        pytest.skip("idempotency_keys is not in the schema yet.")
    org_id = ids.new_id("org")
    owner_sessions = create_session_factory(owner)
    async with owner_sessions() as session, session.begin():
        session.add(models.Org(id=org_id, name="Idempotency"))
    # As the API's own role, so the row-level-security policy is what the store really meets.
    # A small pool bounds the concurrent tests below to four connections.
    api = create_engine(pk_migrated_database_url, role="prospektor_api", pool_size=4, max_overflow=0)
    yield PgIdempotencyStore(create_session_factory(api)), owner_sessions, org_id
    await asyncio.gather(api.dispose(), owner.dispose())


HASH_A, HASH_B = request_hash(b'{"a":1}'), request_hash(b'{"a":2}')
ROUTE = "POST /searches"


async def test_pg_idempotency_begin_replay_mismatch_and_abandon(pg_store) -> None:
    store, _, org_id = pg_store

    assert await store.begin(org_id, ROUTE, "k1", HASH_A) == STARTED
    assert await store.begin(org_id, ROUTE, "k1", HASH_A) == IN_PROGRESS
    assert await store.begin(org_id, ROUTE, "k1", HASH_B) == MISMATCH
    # Another route with the same key is another request.
    assert await store.begin(org_id, "POST /exports", "k1", HASH_A) == STARTED

    await store.finish(org_id, ROUTE, "k1", 202, {"id": "srch_1", "n": [1, 2]})
    replay = await store.begin(org_id, ROUTE, "k1", HASH_A)
    assert (replay.outcome, replay.response_code, replay.response_body) == ("replay", 202, {"id": "srch_1", "n": [1, 2]})
    assert await store.begin(org_id, ROUTE, "k1", HASH_B) == MISMATCH
    # A stored response is not abandoned; an unfinished request is, and its retry starts again.
    await store.abandon(org_id, ROUTE, "k1")
    assert (await store.begin(org_id, ROUTE, "k1", HASH_A)).outcome == "replay"
    await store.abandon(org_id, "POST /exports", "k1")
    assert await store.begin(org_id, "POST /exports", "k1", HASH_B) == STARTED

    await store.finish(org_id, "POST /exports", "k1", 204, None)
    empty = await store.begin(org_id, "POST /exports", "k1", HASH_B)
    assert (empty.outcome, empty.response_code, empty.response_body) == ("replay", 204, None)


async def test_pg_idempotency_only_one_of_many_concurrent_requests_starts(pg_store) -> None:
    store, _, org_id = pg_store

    # Each begin is its own session and transaction; the primary key decides the one winner.
    begun = await asyncio.gather(*(store.begin(org_id, ROUTE, "race", HASH_A) for _ in range(20)))

    assert sorted(result.outcome for result in begun) == ["in_progress"] * 19 + ["started"]


async def test_pg_idempotency_takes_over_an_abandoned_or_expired_row(pg_store) -> None:
    store, owner_sessions, org_id = pg_store

    async def age(key: str, interval: str) -> None:
        async with owner_sessions() as session, session.begin():
            await session.execute(
                text(f"UPDATE idempotency_keys SET created_at = now() - interval '{interval}' WHERE org_id = :o AND key = :k"),
                {"o": org_id, "k": key},
            )

    assert await store.begin(org_id, ROUTE, "stuck", HASH_A) == STARTED
    await age("stuck", "4 minutes")
    assert await store.begin(org_id, ROUTE, "stuck", HASH_A) == IN_PROGRESS
    await age("stuck", "6 minutes")
    # The process that held it died: of the retries that arrive together, one runs.
    retries = await asyncio.gather(*(store.begin(org_id, ROUTE, "stuck", HASH_B) for _ in range(10)))
    assert sorted(result.outcome for result in retries) == ["in_progress"] * 9 + ["started"]

    assert await store.begin(org_id, ROUTE, "old", HASH_A) == STARTED
    await store.finish(org_id, ROUTE, "old", 201, {"id": 1})
    await age("old", "23 hours")
    assert (await store.begin(org_id, ROUTE, "old", HASH_A)).outcome == "replay"
    await age("old", "25 hours")
    assert await store.begin(org_id, ROUTE, "old", HASH_B) == STARTED


async def test_pg_idempotency_rows_are_invisible_to_another_org(pg_store) -> None:
    store, owner_sessions, org_id = pg_store
    other = ids.new_id("org")
    async with owner_sessions() as session, session.begin():
        session.add(models.Org(id=other, name="Other"))

    assert await store.begin(org_id, ROUTE, "shared", HASH_A) == STARTED
    await store.finish(org_id, ROUTE, "shared", 201, {"secret": "of org one"})

    # The same key in another org is that org's own request, not a replay of this one.
    assert await store.begin(other, ROUTE, "shared", HASH_A) == STARTED


async def test_pg_idempotency_finish_joins_the_callers_transaction(pg_store) -> None:
    store, _, org_id = pg_store
    assert await store.begin(org_id, ROUTE, "txn", HASH_A) == STARTED

    async with store._sessions() as session, session.begin():
        await set_org(session, org_id)
        await store.finish(org_id, ROUTE, "txn", 202, {"id": "srch_1"}, session=session)
        await session.rollback()
    # The handler's transaction rolled back, so the stored response went with it.
    assert await store.begin(org_id, ROUTE, "txn", HASH_A) == IN_PROGRESS

    async with store._sessions() as session, session.begin():
        await set_org(session, org_id)
        await store.finish(org_id, ROUTE, "txn", 202, {"id": "srch_1"}, session=session)
    assert (await store.begin(org_id, ROUTE, "txn", HASH_A)).outcome == "replay"


async def test_memory_idempotency_store_expires_like_postgres() -> None:
    now = [0.0]
    store = MemoryIdempotencyStore(clock=lambda: now[0])

    assert await store.begin("org", ROUTE, "k", HASH_A) == STARTED
    now[0] = 299
    assert await store.begin("org", ROUTE, "k", HASH_A) == IN_PROGRESS
    now[0] = 301
    assert await store.begin("org", ROUTE, "k", HASH_B) == STARTED
    await store.finish("org", ROUTE, "k", 201, {"id": 1})
    now[0] = 301 + 23 * 3600
    assert (await store.begin("org", ROUTE, "k", HASH_B)).outcome == "replay"
    assert await store.begin("org", ROUTE, "k", HASH_A) == MISMATCH
    now[0] = 301 + 25 * 3600
    assert await store.begin("org", ROUTE, "k", HASH_A) == STARTED


# Audit


async def test_the_audit_actor_is_taken_from_the_request() -> None:
    harness = Harness(trusted_proxies="10.0.0.0/8")
    headers = key() | {"User-Agent": "clay/1.0", "X-Request-Id": "trace-12345678", "X-Forwarded-For": "198.51.100.7"}
    async with harness.client(peer=("10.0.0.2", 1)) as client:
        await client.post("/api/v2/t/audited", headers=headers)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=harness.app), base_url=ORIGIN) as no_peer:
        await no_peer.post("/api/v2/t/audited", headers={"Origin": ORIGIN})

    assert harness.actors[0] == Actor(
        actor_type="api_key",
        actor_id="key_rw",
        org_id="org_a",
        ip="198.51.100.7",
        user_agent="clay/1.0",
        request_id="trace-12345678",
    )
    # No session yet, and an address that is not one: the row is still writable.
    anonymous = harness.actors[1]
    assert (anonymous.actor_type, anonymous.actor_id, anonymous.org_id) == ("system", None, None)


async def test_audit_writes_one_row_in_the_callers_session_and_refuses_secrets() -> None:
    class Recording:
        def __init__(self) -> None:
            self.statements: list[Any] = []

        async def execute(self, statement: Any) -> None:
            self.statements.append(statement)

    session = Recording()
    actor = Actor("user", "usr_1", "org_1", "198.51.100.7", "browser", "req_1")

    await audit(session, actor, "api_key.revoked", target_type="api_key", target_id="key_9", meta={"count": 1})

    values = session.statements[0].compile().params
    assert values == {
        "org_id": "org_1",
        "actor_type": "user",
        "actor_id": "usr_1",
        "action": "api_key.revoked",
        "target_type": "api_key",
        "target_id": "key_9",
        "ip": "198.51.100.7",
        "user_agent": "browser",
        "request_id": "req_1",
        "meta": {"count": 1},
    }
    for forbidden in ("password", "reset_token", "api_key", "Authorization"):
        with pytest.raises(ValueError, match="must not carry secrets"):
            await audit(session, actor, "auth.login", meta={forbidden: "x"})
    assert len(session.statements) == 1


async def test_pg_audit_row_commits_and_rolls_back_with_its_transaction(pg_store) -> None:
    store, owner_sessions, org_id = pg_store
    actor = Actor("api_key", "key_1", org_id, "2001:db8::1", None, "req_1")

    async with store._sessions() as session:
        async with session.begin():
            await set_org(session, org_id)
            await audit(session, actor, "search.deleted", target_type="search", target_id="srch_1")
            await session.rollback()
        async with session.begin():
            await set_org(session, org_id)
            await audit(session, actor, "export.created", target_type="export", target_id="exp_1", meta={"rows": 3})

    async with owner_sessions() as session:
        rows = (
            await session.execute(
                text("SELECT action, host(ip) AS ip, meta, request_id FROM audit_log WHERE org_id = :o"), {"o": org_id}
            )
        ).all()
    assert [tuple(row) for row in rows] == [("export.created", "2001:db8::1", {"rows": 3}, "req_1")]
