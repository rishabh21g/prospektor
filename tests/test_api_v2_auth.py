"""The auth, account, organisation and API-key endpoints of API v2.

Through `create_app()` over `httpx.ASGITransport`, no network. The first part runs everywhere, over
scripted statements (`tests/identity_fakes.py`); the second part needs `PROSPEKTOR_TEST_DATABASE_URL`
and runs the same routes on Postgres as the `prospektor_api` role, including the races.
"""

import asyncio
import base64
import re
import secrets
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from http.cookies import SimpleCookie
from typing import Any

import httpx
import pytest
import pytest_asyncio
from api_v2_fixtures import reference_rows
from fastapi import FastAPI
from fastapi.dependencies.utils import get_dependant
from fastapi.routing import iter_route_contexts
from identity_fakes import ScriptedSessions, answers, fast_settings, row
from sqlalchemy import text

from prospektor.core.credits import ledger
from prospektor.core.crypto import generate_key
from prospektor.core.identity import (
    Client,
    Identity,
    MemoryMailer,
    api_keys,
    invitations,
    orgs,
    sessions,
    tokens,
    users,
)
from prospektor.core.identity import errors as refused
from prospektor.core.identity.authenticator import SessionCheck
from prospektor.core.identity.secrets_ import digest, key_hash, new_api_key
from prospektor.core.principal import Principal
from prospektor.core.ratelimit import MemoryRateLimiter
from prospektor.db import engine as db_engine
from prospektor.db.engine import create_engine, create_session_factory
from prospektor.interfaces.api_v2 import org_searches, seams
from prospektor.interfaces.api_v2.app import create_app
from prospektor.interfaces.api_v2.cookies import cleared_cookies, session_cookies
from prospektor.interfaces.api_v2.deps import Access, access_of
from prospektor.interfaces.api_v2.middleware.csrf import csrf_token
from prospektor.interfaces.api_v2.policy import API_PREFIX, DEFAULT_POLICY
from prospektor.interfaces.api_v2.resources import Resources, deployment_of
from prospektor.interfaces.api_v2.routers import account, auth, org
from prospektor.interfaces.api_v2.routers import api_keys as api_keys_router
from prospektor.interfaces.api_v2.routers._identity import STATUS, api_error
from prospektor.interfaces.api_v2.settings import ApiSettings
from prospektor.storage.idempotency import MemoryIdempotencyStore
from prospektor.workers import submit

pytestmark = pytest.mark.asyncio

ORIGIN = "https://app.test"
SECRET = base64.b64encode(bytes(range(32))).decode()
GOOD = "plum-harbour-41-kite"
NOW = datetime(2026, 10, 4, 9, 30, tzinfo=UTC)
COOKIE = "__Host-pk_session"
V2 = API_PREFIX
MINE = (auth.router, account.router, org.router, api_keys_router.router)


def make_settings(**overrides: Any) -> ApiSettings:
    values: dict[str, Any] = {
        "env": "test",
        "database_url": "postgresql://unused",
        "redis_url": "redis://unused",
        "secret_key": SECRET,
        "credentials_keys": f"k1:{generate_key()}",
        "public_origin": ORIGIN,
        # The middleware's class limits have their own tests; here the service's throttles are in play.
        "rl_enabled": False,
    }
    return ApiSettings(_env_file=None, **(values | overrides))


def build(db: Any, **overrides: Any) -> tuple[FastAPI, Identity, MemoryMailer]:
    settings, mailer = make_settings(**overrides), MemoryMailer()
    identity = Identity(db, MemoryRateLimiter(), settings=fast_settings(), deployment=deployment_of(settings), mailer=mailer)
    resources = Resources(
        settings=settings,
        sessions=db,
        authenticator=identity.authenticator,
        identity=identity,
        idempotency=MemoryIdempotencyStore(),
    )
    return create_app(resources=resources), identity, mailer


def browser(app: FastAPI, peer: str = "203.0.113.9") -> httpx.AsyncClient:
    """A client that keeps cookies and sends `Origin`, as a page of the web app does."""
    transport = httpx.ASGITransport(app=app, client=(peer, 4321))
    return httpx.AsyncClient(transport=transport, base_url=ORIGIN, headers={"Origin": ORIGIN})


def csrf(session_id: str) -> dict[str, str]:
    return {"X-CSRF-Token": csrf_token(base64.b64decode(SECRET), session_id)}


def error_of(response: httpx.Response) -> dict[str, Any]:
    body = response.json()
    assert set(body) == {"error"}
    return body["error"]


def cookies_set(response: httpx.Response) -> dict[str, Any]:
    jar: SimpleCookie = SimpleCookie()
    for value in response.headers.get_list("set-cookie"):
        jar.load(value)
    return dict(jar)


# The access contract


def contract_rows() -> dict[tuple[str, str], tuple[Access | None, bool, bool]]:
    """The auth, account, organisation and key groups of the contract: `(method, path) -> (access, idempotent, anonymous)`."""
    return {
        row.key: (row.access, "I" in row.marks, row.endpoint.auth == "none")
        for row in reference_rows("Auth and account", "Organisation and members", "API keys")
    }


def _access(endpoint: Any) -> Access | None:
    found: list[Access] = []

    def walk(dependant: Any) -> None:
        for dependency in dependant.dependencies:
            if access_of(dependency.call) is not None:
                found.append(access_of(dependency.call))
            walk(dependency)

    walk(get_dependant(path="/", call=endpoint))
    assert len(found) <= 1, f"{endpoint.__name__} declares more than one access rule"
    return found[0] if found else None


def mounted() -> dict[tuple[str, str], Any]:
    """Every route of the four account routers as mounted by `create_app()`."""
    app, _, _ = build(ScriptedSessions())
    mine = {route.endpoint for router in MINE for route in router.routes}
    routes = {}
    for route in iter_route_contexts(app.router.routes):
        if route.endpoint in mine:
            for method in route.methods - {"HEAD"}:
                routes[(method, re.sub(r"\{\w+\}", "{}", route.path.removeprefix(V2)))] = route.endpoint
    return routes


async def test_the_routes_are_exactly_the_contracts_with_its_access_rules() -> None:
    contract, routes = contract_rows(), mounted()
    assert len(contract) == 16 + 13 + 4
    assert set(routes) == set(contract)
    for key, (access, idempotent, anonymous) in sorted(contract.items()):
        policy = getattr(routes[key], "__pk_route_policy__", DEFAULT_POLICY)
        assert _access(routes[key]) == access, key
        assert policy.idempotent == idempotent, key
        # A write with no session yet gets the Origin and content-type checks.
        if anonymous:
            assert policy.origin_check and policy.rate_class == "auth", key


# What each kind of caller is answered where the access column does not let them in.
CALLERS: dict[str, Principal | None] = {
    "anonymous": None,
    "no_org": Principal(kind="user", user_id="usr_n", session_id="sess_n"),
    "member": Principal(kind="user", user_id="usr_m", session_id="sess_m", org_id="org_1", role="member"),
    "admin": Principal(kind="user", user_id="usr_a", session_id="sess_a", org_id="org_1", role="admin"),
    "key_enrich": Principal(kind="api_key", org_id="org_1", key_id="key_e", scopes=frozenset({"enrich"})),
    "key_write": Principal(kind="api_key", org_id="org_1", key_id="key_w", scopes=frozenset({"write"})),
}
RANK = {None: 0, "member": 1, "admin": 2, "owner": 3}


def expected_refusal(access: Access | None, caller: str) -> tuple[int, str] | None:
    principal = CALLERS[caller]
    if access is None:
        return None
    if principal is None:
        return 401, "unauthenticated"
    if principal.kind == "api_key":
        if access.scope is None:
            return 403, "session_required"
        return None if access.scope in principal.scopes else (403, "insufficient_scope")
    if access.role is None:
        return None
    if principal.org_id is None:
        return 403, "no_active_org"
    return None if RANK[principal.role] >= RANK[access.role] else (403, "forbidden")


class Callers:
    """An authenticator that knows the callers above by cookie value or key."""

    async def session(self, cookie_value: str) -> Principal | None:
        return CALLERS.get(cookie_value)

    async def api_key(self, token: str) -> Principal | None:
        return CALLERS.get(token.removeprefix("pk_live_"))


@pytest.mark.parametrize("caller", list(CALLERS))
async def test_every_route_refuses_whoever_its_access_rule_excludes(caller: str) -> None:
    app, _, _ = build(ScriptedSessions())
    app.state.resources.authenticator = Callers()
    principal = CALLERS[caller]
    headers: dict[str, str] = {}
    if principal is not None and principal.kind == "api_key":
        headers = {"Authorization": f"Bearer pk_live_{caller}"}
    elif principal is not None:
        headers = {"Cookie": f"{COOKIE}={caller}", **csrf(principal.session_id or "")}
    refused_somewhere = 0
    async with browser(app) as client:
        for (method, path), (access, _, _) in sorted(contract_rows().items()):
            # The two sign-out routes take a dead cookie in their stride: never 401.
            if path in ("/auth/logout", "/auth/logout-all") and principal is None:
                continue
            expected = expected_refusal(access, caller)
            if expected is None:
                continue
            body = {} if method in ("POST", "PATCH", "DELETE") else None
            response = await client.request(method, V2 + path.replace("{}", "x"), headers=headers, json=body)
            assert (response.status_code, error_of(response)["code"]) == expected, (method, path)
            refused_somewhere += 1
    assert refused_somewhere >= 3 if caller != "admin" else refused_somewhere == 1
    # Nothing was read or written for a refused request.
    assert app.state.resources.sessions.log == []


# Cookies


async def test_the_session_cookie_is_host_only_http_only_secure_and_lax() -> None:
    settings = make_settings()
    session, companion = session_cookies(settings, "the-token", "sess_1", 2592000)
    assert session == "__Host-pk_session=the-token; HttpOnly; Max-Age=2592000; Path=/; SameSite=Lax; Secure"
    # No Domain attribute: the cookie belongs to this host only.
    assert "domain" not in session.lower()
    # `pk_csrf` is readable by script on purpose and is derived from the session id, not the token.
    assert companion == f"pk_csrf={csrf_token(settings.secret_bytes, 'sess_1')}; Max-Age=2592000; Path=/; SameSite=Lax; Secure"
    cleared = cleared_cookies(settings)
    assert cleared[0].startswith('__Host-pk_session=""; HttpOnly; Max-Age=0; Path=/') and "Secure" in cleared[0]
    assert cleared[1].startswith('pk_csrf=""; Max-Age=0')


async def test_plain_http_development_uses_pk_session_without_secure() -> None:
    dev = make_settings(env="dev", cookie_secure=False, public_origin="http://localhost:3220")
    assert dev.session_cookie_name == "pk_session"
    session, companion = session_cookies(dev, "the-token", "sess_1", 60)
    assert session == "pk_session=the-token; HttpOnly; Max-Age=60; Path=/; SameSite=Lax"
    assert "Secure" not in companion

    # Anywhere but development the cookie is always Secure, and a prefixed name needs it.
    for bad, message in (
        ({"env": "prod", "cookie_secure": False}, "only when PROSPEKTOR_ENV=dev"),
        ({"env": "test", "cookie_secure": False}, "only when PROSPEKTOR_ENV=dev"),
        ({"env": "dev", "cookie_secure": False, "session_cookie_name": "__Host-pk_session"}, "use `pk_session`"),
    ):
        with pytest.raises(ValueError, match=message):
            make_settings(**bad)
    assert make_settings(env="prod").session_cookie_name == "__Host-pk_session"
    assert make_settings(env="dev").cookie_secure is True


class Rotating:
    """An authenticator whose look-up reports a rotation, a dead cookie or a plain live session."""

    def __init__(self) -> None:
        self.principal = CALLERS["member"]

    async def session(self, cookie_value: str) -> Principal | None:
        return (await self.check_session(cookie_value)).principal

    async def check_session(self, cookie_value: str) -> SessionCheck:
        if cookie_value == "due":
            return SessionCheck(principal=self.principal, fresh_token="fresh-token", seconds_left=1234)
        return SessionCheck(principal=self.principal if cookie_value == "live" else None)

    async def api_key(self, token: str) -> Principal | None:
        return None


async def test_a_rotated_token_rides_on_any_response_and_a_dead_cookie_is_cleared() -> None:
    app, _, _ = build(ScriptedSessions())
    app.state.resources.authenticator = Rotating()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN) as client:
        rotated = await client.get(f"{V2}/health", headers={"Cookie": f"{COOKIE}=due"})
        set_now = cookies_set(rotated)
        assert set_now[COOKIE].value == "fresh-token" and set_now[COOKIE]["max-age"] == "1234"
        assert set_now[COOKIE]["httponly"] and set_now[COOKIE]["secure"] and set_now[COOKIE]["samesite"] == "Lax"
        # The CSRF token is bound to the session id, so it survives the rotation unchanged.
        assert set_now["pk_csrf"].value == csrf_token(base64.b64decode(SECRET), "sess_m")

        live = await client.get(f"{V2}/health", headers={"Cookie": f"{COOKIE}=live"})
        assert "set-cookie" not in live.headers

        dead = await client.get(f"{V2}/auth/session", headers={"Cookie": f"{COOKIE}=gone"})
        assert dead.status_code == 401 and error_of(dead)["code"] == "unauthenticated"
        cleared = cookies_set(dead)
        assert cleared[COOKIE].value == "" and cleared[COOKIE]["max-age"] == "0" and cleared["pk_csrf"]["max-age"] == "0"

        none = await client.get(f"{V2}/health")
        assert "set-cookie" not in none.headers


# The flows over scripted statements


def found(session_id: str = "sess_1", **columns: Any) -> Any:
    values = {
        "id": session_id, "user_id": "usr_1", "org_id": "org_1", "role": "owner", "current": True, "revoked": False,
        "expired": False, "idle": False, "grace_over": True, "rotation_due": False, "touch_due": False,
        "disabled": False, "seconds_left": 2592000,
    }
    return row(**(values | columns))


def session_script(**columns: Any) -> dict[Any, Any]:
    """Statements behind `SessionInfo` for one signed-in owner; any cookie value is their session."""
    return {
        sessions._FIND: lambda p: [found(**columns)],
        users._GET: [row(id="usr_1", email="ada@example.com", name="Ada", email_verified=False, created_at=NOW)],
        orgs._GET: [row(id="org_1", name="Acme", country="GB", settings={"distance_unit": "mi"}, created_at=NOW)],
        orgs._MEMBERSHIPS: [row(org_id="org_1", org_name="Acme", role="owner")],
        sessions._ONE: [row(id="sess_1", created_at=NOW, last_seen_at=NOW, expires_at=NOW, ip="203.0.113.9", user_agent="x")],
        tokens._ISSUE: lambda p: [row(id=p["id"], email=p["email"], role=p["role"], created_by=p["created_by"], created_at=NOW, expires_at=NOW)],
        ledger._LOCK_ORG: [row(credit_balance=0, credit_reserved=0)],
        ledger._POST: [row(id=1)],
        ledger._BALANCE: [row(credit_balance=480, credit_reserved=20)],
    }


async def test_sign_up_answers_201_with_the_session_and_both_cookies() -> None:
    db = ScriptedSessions(session_script())
    newest = lambda: db.ran(sessions._CREATE)[-1]["id"]  # noqa: E731
    db.script[sessions._FIND] = lambda p: [found(newest())]
    db.script[sessions._ONE] = lambda p: [row(id=p["id"], created_at=NOW, last_seen_at=NOW, expires_at=NOW, ip=None, user_agent=None)]
    db.script[users._INSERT] = lambda p: [row(id="usr_1", email=p["email"], name=p["name"], email_verified=False, created_at=NOW)]
    db.script[orgs._INSERT] = lambda p: [row(id=p["id"], name=p["name"], country=p["country"], settings={}, created_at=NOW)]
    app, _, _ = build(db)
    async with browser(app) as client:
        body = {"email": "ada@example.com", "password": GOOD, "name": "Ada", "accept_terms": True}
        response = await client.post(f"{V2}/auth/signup", json=body)
        assert response.status_code == 201
        info = response.json()
        assert set(info) == {"user", "org", "role", "memberships", "session", "csrf_token", "is_platform_admin"}
        assert info["is_platform_admin"] is False
        assert info["user"] == {"id": "usr_1", "email": "ada@example.com", "name": "Ada", "email_verified": False, "created_at": "2026-10-04T09:30:00Z"}
        assert info["org"]["settings"] == {"include_personal_default": False, "lead_retention_days": 365, "max_running_searches": 3, "distance_unit": "mi"}
        assert set(info["session"]) == {"id", "created_at", "expires_at"}
        assert info["session"]["id"] == newest() and info["session"]["id"].startswith("sess_")
        assert info["csrf_token"] == csrf_token(base64.b64decode(SECRET), info["session"]["id"])
        cookies = cookies_set(response)
        token = cookies[COOKIE].value
        assert len(token) == 43 and cookies[COOKIE]["httponly"] and cookies[COOKIE]["max-age"] == "2592000"
        assert cookies["pk_csrf"].value == info["csrf_token"] and not cookies["pk_csrf"]["httponly"]
        # Neither the password nor the cookie value is in the body, and only the token's hash was stored.
        assert GOOD not in response.text and token not in response.text
        assert db.ran(sessions._CREATE)[0]["token_hash"] == digest(token)

        # The cookie alone now answers `GET /auth/session`.
        again = await client.get(f"{V2}/auth/session")
        assert again.status_code == 200 and again.json()["role"] == "owner"
        assert again.headers["cache-control"] == "no-store"


async def test_sign_up_is_validated_and_needs_our_origin() -> None:
    app, _, _ = build(ScriptedSessions())
    body = {"email": "ada@example.com", "password": GOOD, "accept_terms": True}
    async with browser(app) as client:
        for bad, field in (
            (body | {"plan": "pro"}, "plan"),
            (body | {"country": "gb"}, "country"),
            ({"email": "ada@example.com", "password": GOOD}, "accept_terms"),
            (body | {"accept_terms": False}, "accept_terms"),
            (body | {"email": "not-an-address"}, "email"),
        ):
            response = await client.post(f"{V2}/auth/signup", json=bad)
            assert response.status_code == 422 and field in error_of(response)["fields"], bad
        weak = await client.post(f"{V2}/auth/signup", json=body | {"password": "password123"})
        assert (weak.status_code, error_of(weak)["code"]) == (422, "weak_password")

        # Login CSRF: a write with no session yet still needs our Origin and a JSON body.
        for headers in ({"Origin": "https://evil.example"}, {"Origin": ORIGIN, "Content-Type": "text/plain"}):
            forged = await client.post(f"{V2}/auth/signup", content=b"{}", headers=headers)
            assert (forged.status_code, error_of(forged)["code"]) == (403, "csrf_failed")
        forged = await client.post(f"{V2}/auth/login", content=b"{}", headers={"Origin": "https://evil.example"})
        assert forged.status_code == 403
    assert app.state.resources.sessions.log == []


@pytest.mark.parametrize(("mode", "status"), [("closed", 403), ("invite_only", 403)])
async def test_sign_up_can_be_closed_by_the_operator(mode: str, status: int) -> None:
    app, _, _ = build(ScriptedSessions(), signup_mode=mode)
    async with browser(app) as client:
        response = await client.post(f"{V2}/auth/signup", json={"email": "a@example.com", "password": GOOD, "accept_terms": True})
        assert (response.status_code, error_of(response)["code"]) == (status, "signup_closed")


async def test_the_sixth_sign_up_from_one_address_in_an_hour_is_429() -> None:
    db = ScriptedSessions()  # the user insert answers nothing: `email_taken`
    app, _, _ = build(db)
    async with browser(app) as client, browser(app, peer="198.51.100.7") as elsewhere:
        body = {"email": "ada@example.com", "password": GOOD, "accept_terms": True}
        for _ in range(5):
            taken = await client.post(f"{V2}/auth/signup", json=body)
            assert (taken.status_code, error_of(taken)["code"]) == (409, "email_taken")
        throttled = await client.post(f"{V2}/auth/signup", json=body)
        assert (throttled.status_code, error_of(throttled)["code"]) == (429, "rate_limited")
        assert int(throttled.headers["retry-after"]) >= 1
        assert (await elsewhere.post(f"{V2}/auth/signup", json=body)).status_code == 409
    assert len(db.ran(users._INSERT)) == 6


async def test_wrong_password_and_unknown_email_cannot_be_told_apart() -> None:
    db = ScriptedSessions(session_script())
    app, identity, _ = build(db)
    user = row(id="usr_1", email="ada@example.com", disabled=False, locked_for=0, password_hash=await identity.passwords.hash(GOOD))
    db.script[users._CREDENTIALS] = answers({"ada@example.com": user}, "email")
    db.script[users._FAILED] = [row(failed_logins=1, locked=False)]
    async with browser(app) as client:
        wrong = await client.post(f"{V2}/auth/login", json={"email": "ada@example.com", "password": "not-the-password"})
        unknown = await client.post(f"{V2}/auth/login", json={"email": "nobody@example.com", "password": "not-the-password"})
        assert wrong.status_code == unknown.status_code == 401
        strip = lambda response: {k: v for k, v in error_of(response).items() if k != "request_id"}  # noqa: E731
        assert strip(wrong) == strip(unknown) == {"code": "invalid_credentials", "message": "The email or the password is not right."}
        assert "set-cookie" not in wrong.headers and "set-cookie" not in unknown.headers
        assert sorted(wrong.headers) == sorted(unknown.headers)

        good = await client.post(f"{V2}/auth/login", json={"email": "ada@example.com", "password": GOOD})
        assert good.status_code == 200 and cookies_set(good)[COOKIE].value
        assert good.json()["session"]["id"] == "sess_1"


async def test_a_locked_account_is_429_account_locked_with_retry_after() -> None:
    db = ScriptedSessions()
    db.script[users._CREDENTIALS] = [row(id="usr_1", email="a@example.com", disabled=False, locked_for=90, password_hash="x")]
    app, _, _ = build(db)
    async with browser(app) as client:
        locked = await client.post(f"{V2}/auth/login", json={"email": "a@example.com", "password": GOOD})
        assert (locked.status_code, error_of(locked)["code"], locked.headers["retry-after"]) == (429, "account_locked", "90")


async def test_sign_in_is_throttled_per_address() -> None:
    db = ScriptedSessions({users._FAILED: [row(failed_logins=1, locked=False)]})
    app, _, _ = build(db)
    async with browser(app) as client:
        statuses = [
            (await client.post(f"{V2}/auth/login", json={"email": "nobody@example.com", "password": "wrong-password"})).status_code
            for _ in range(12)
        ]
    assert statuses == [401] * 10 + [429] * 2


async def test_sign_out_revokes_clears_both_cookies_and_is_idempotent() -> None:
    db = ScriptedSessions(session_script())
    db.script[sessions._REVOKE] = [row(id="sess_1")]
    app, _, _ = build(db)
    async with browser(app) as client:
        client.cookies.set(COOKIE, "live-token")
        # A cookie-authenticated write needs the CSRF token.
        missing = await client.post(f"{V2}/auth/logout")
        assert (missing.status_code, error_of(missing)["code"]) == (403, "csrf_failed")
        assert db.ran(sessions._REVOKE) == []

        out = await client.post(f"{V2}/auth/logout", headers=csrf("sess_1"))
        assert out.status_code == 204 and out.content == b""
        cleared = cookies_set(out)
        assert cleared[COOKIE]["max-age"] == "0" and cleared["pk_csrf"]["max-age"] == "0"
        assert db.ran(sessions._REVOKE) == [{"id": "sess_1", "reason": "logout"}]
        assert db.audited() == ["auth.logout"]

        # The cookie is dead now: signing out again is still 204, and touches nothing.
        db.script[sessions._FIND] = []
        again = await client.post(f"{V2}/auth/logout", headers={"Cookie": f"{COOKIE}=live-token"})
        assert again.status_code == 204 and len(db.ran(sessions._REVOKE)) == 1
        everywhere = await client.post(f"{V2}/auth/logout-all", headers={"Cookie": f"{COOKIE}=live-token"})
        assert everywhere.status_code == 204
        # But not from another site.
        forged = await client.post(f"{V2}/auth/logout", headers={"Origin": "https://evil.example"})
        assert forged.status_code == 403


async def test_a_key_is_refused_on_session_routes_without_any_csrf_check() -> None:
    key = new_api_key()
    db = ScriptedSessions(session_script())
    db.script[api_keys._AUTHENTICATE] = answers(
        {key_hash(key): row(id="key_1", org_id="org_1", scopes=["read", "write"], touch_due=False)}, "hash"
    )
    app, _, _ = build(db)
    bearer = {"Authorization": f"Bearer {key}"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN) as program:
        # No Origin, no CSRF token: a key is never sent by a browser on its own.
        for method, path in (("POST", "/auth/logout-all"), ("POST", "/api-keys"), ("GET", "/api-keys"), ("PATCH", "/org"), ("POST", "/auth/logout")):
            response = await program.request(method, V2 + path, headers=bearer, json={} if method != "GET" else None)
            assert (response.status_code, error_of(response)["code"]) == (403, "session_required"), path

        me = await program.get(f"{V2}/me", headers={"X-API-Key": key})
        assert me.status_code == 200
        assert me.json() == {
            "org_id": "org_1", "org_name": "Acme", "balance": 480, "reserved": 20,
            "costs": {"per_lead": 1, "per_scored_lead": 1, "per_verified_email": 1, "per_found_email": 1, "per_enrich": 1, "per_draft": 1, "paid_calls": {}, "placeholder": True},
            "actor": {"type": "api_key", "id": "key_1", "scopes": ["read", "write"]},
        }
        assert (await program.get(f"{V2}/org", headers=bearer)).json()["name"] == "Acme"

        bad = await program.get(f"{V2}/me", headers={"Authorization": "Bearer pk_live_nope"})
        assert (bad.status_code, error_of(bad)["code"]) == (401, "unauthenticated")
        assert bad.headers["www-authenticate"] == "Bearer"


async def test_a_session_sees_itself_in_me_with_its_role() -> None:
    app, _, _ = build(ScriptedSessions(session_script()))
    async with browser(app) as client:
        me = await client.get(f"{V2}/me", headers={"Cookie": f"{COOKIE}=live"})
        assert me.json()["actor"] == {"type": "user", "id": "usr_1", "role": "owner"}


async def test_creating_a_key_shows_the_secret_once() -> None:
    db = ScriptedSessions(session_script())
    db.script[sessions._CREATED_RECENTLY] = [True]
    db.script[orgs._LOCK] = [row(id="org_1")]
    db.script[api_keys._ACTIVE] = [0]
    stored: list[Any] = []

    def insert(p: dict[str, Any]) -> list[Any]:
        stored.append(row(id=p["id"], hint=p["hint"], label=p["label"], scopes=p["scopes"], created_by=p["created_by"],
                          created_at=NOW, last_used_at=None, expires_at=None, revoked_at=None))
        return stored[-1:]

    db.script[api_keys._INSERT] = insert
    db.script[api_keys._LIST] = lambda p: stored
    app, _, _ = build(db)
    headers = {"Cookie": f"{COOKIE}=live", **csrf("sess_1")}
    async with browser(app) as client:
        created = await client.post(f"{V2}/api-keys", json={"label": "ci", "scopes": ["read"]}, headers=headers)
        assert created.status_code == 201
        key = created.json()
        secret = key.pop("secret")
        assert secret.startswith("pk_live_") and key["hint"] == secret[:12] and key["scopes"] == ["read"]
        assert set(key) == {"id", "hint", "label", "scopes", "created_by", "created_at", "last_used_at", "expires_at", "revoked_at"}

        listed = await client.get(f"{V2}/api-keys", headers=headers)
        assert listed.json() == {"data": [key]} and secret not in listed.text
        assert secret not in repr(db.log)
        assert db.audited() == ["api_key.created"]

        for bad in ({"label": "x", "scopes": ["admin"]}, {"label": "x", "scopes": []}, {"scopes": ["read"]}, {"label": "x", "expires_at": "2027-01-01T00:00:00"}):
            assert (await client.post(f"{V2}/api-keys", json=bad, headers=headers)).status_code == 422

        # A session older than 15 minutes must give the password again.
        db.script[sessions._CREATED_RECENTLY] = [False]
        db.script[users._CREDENTIALS_BY_ID] = [row(id="usr_1", email="a@example.com", password_hash="x", disabled=False, locked_for=0)]
        stale = await client.post(f"{V2}/api-keys", json={"label": "ci"}, headers=headers)
        assert stale.status_code == 422 and "current_password" in error_of(stale)["fields"]
        wrong = await client.post(f"{V2}/api-keys", json={"label": "ci", "current_password": "nope-not-it"}, headers=headers)
        assert (wrong.status_code, error_of(wrong)["code"]) == (401, "invalid_credentials")
        assert len(stored) == 1


async def test_forgot_password_always_answers_202_with_the_same_body() -> None:
    db = ScriptedSessions(session_script())
    app, identity, mailer = build(db)
    user = row(id="usr_1", email="ada@example.com", disabled=False, locked_for=0, password_hash="x")
    db.script[users._CREDENTIALS] = answers({"ada@example.com": user}, "email")
    async with browser(app) as client:
        known = await client.post(f"{V2}/auth/password/forgot", json={"email": "ada@example.com"})
        unknown = await client.post(f"{V2}/auth/password/forgot", json={"email": "nobody@example.com"})
        assert known.status_code == unknown.status_code == 202
        assert known.json() == unknown.json() == {}
        assert [mail.to for mail in mailer.sent] == ["ada@example.com"]
        # The link is on the web origin and never in a response.
        assert mailer.sent[0].link.startswith(f"{ORIGIN}/reset-password?token=")

        invalid = await client.post(f"{V2}/auth/password/reset", json={"token": "nope", "password": GOOD})
        assert (invalid.status_code, error_of(invalid)["code"]) == (422, "invalid_token")
        unverifiable = await client.post(f"{V2}/auth/email/verify", json={"token": "nope"})
        assert (unverifiable.status_code, error_of(unverifiable)["code"]) == (422, "invalid_token")
        offered = await client.post(f"{V2}/invitations/lookup", json={"token": "nope"})
        assert (offered.status_code, error_of(offered)["code"]) == (422, "invalid_token")


async def test_resend_is_503_while_email_is_off() -> None:
    app, _, _ = build(ScriptedSessions(session_script()))
    async with browser(app) as client:
        response = await client.post(f"{V2}/auth/email/resend", headers={"Cookie": f"{COOKIE}=live", **csrf("sess_1")})
        assert (response.status_code, error_of(response)["code"]) == (503, "feature_unavailable")
        assert error_of(response)["details"] == {"feature": "email"}


async def test_an_invitation_returns_its_link_once_and_lists_without_it() -> None:
    db = ScriptedSessions(session_script())
    db.script[orgs._LOCK] = [row(id="org_1")]
    db.script[invitations._IS_MEMBER] = [False]
    db.script[invitations._COUNT] = [0]
    app, _, mailer = build(db)
    headers = {"Cookie": f"{COOKIE}=live", **csrf("sess_1")}
    async with browser(app) as client:
        created = await client.post(f"{V2}/org/invitations", json={"email": "New@Example.com", "role": "admin"}, headers=headers)
        assert created.status_code == 201
        invitation = created.json()
        assert invitation["accept_url"].startswith(f"{ORIGIN}/invite?token=") and invitation["email"] == "new@example.com"
        assert [mail.link for mail in mailer.sent] == [invitation["accept_url"]]
        secret = invitation["accept_url"].rpartition("token=")[2]
        assert db.ran(tokens._ISSUE)[0]["token_hash"] == digest(secret)
        assert db.audited() == ["member.invited"]
        assert "new@example.com" not in repr(db.log[-1])

        db.script[invitations._LIST] = [row(id=invitation["id"], email="new@example.com", role="admin", invited_by="usr_1", created_at=NOW, expires_at=NOW)]
        listed = await client.get(f"{V2}/org/invitations", headers=headers)
        assert set(listed.json()["data"][0]) == {"id", "email", "role", "invited_by", "created_at", "expires_at"}
        bad = await client.post(f"{V2}/org/invitations", json={"email": "x@example.com", "role": "root"}, headers=headers)
        assert bad.status_code == 422


async def test_org_settings_accept_only_known_keys_in_range() -> None:
    db = ScriptedSessions(session_script())
    db.script[orgs._UPDATE] = lambda p: [row(id="org_1", name=p["name"] or "Acme", country="GB", settings={}, created_at=NOW)]
    app, _, _ = build(db)
    headers = {"Cookie": f"{COOKIE}=live", **csrf("sess_1")}
    async with browser(app) as client:
        ok = await client.patch(f"{V2}/org", json={"name": "Acme 2", "settings": {"lead_retention_days": 90}}, headers=headers)
        assert ok.status_code == 200 and ok.json()["name"] == "Acme 2"
        assert db.ran(orgs._UPDATE)[0]["settings"] == '{"lead_retention_days": 90}'
        for bad in (
            {"settings": {"lead_retention_days": 5}},
            {"settings": {"max_running_searches": 50}},
            {"settings": {"signup_grant_for": "usr_x"}},
            {"settings": {"acceptable_use_accepted_by": "usr_x"}},
            {"settings": {"distance_unit": "furlong"}},
            {"credit_balance": 1000000},
        ):
            assert (await client.patch(f"{V2}/org", json=bad, headers=headers)).status_code == 422, bad
    assert len(db.ran(orgs._UPDATE)) == 1


async def test_deleting_the_org_cancels_its_open_searches_and_tells_their_tasks_after_the_commit(monkeypatch) -> None:
    db = ScriptedSessions(session_script())
    db.script[orgs._LOCK] = [row(id="org_1")]
    db.script[orgs._SOFT_DELETE] = [row(deleted_at=NOW)]
    open_searches = [f"srch_{number:02d}" for number in range(20)]
    db.script[submit._OPEN_SEARCHES] = [row(id=search_id) for search_id in open_searches]
    app, identity, _ = build(db)

    async def no_check(principal, password, *, always=False) -> None:
        return None

    async def request_cancel(session, org_id, search_id, *, keep_results=True) -> submit.CancelRequest:
        # One ended between the read and its own row lock; a queued one needs no announcement.
        was = {"srch_00": None, "srch_01": "queued"}.get(search_id, "running")
        return submit.CancelRequest(was=was, keep_results=keep_results)

    told: list[tuple[str, str, bool, list[str]]] = []
    in_flight = peak = 0

    async def announce(org_id: str, search_id: str, request: submit.CancelRequest) -> None:
        nonlocal in_flight, peak
        in_flight += 1
        peak = max(peak, in_flight)
        await asyncio.sleep(0.001)
        in_flight -= 1
        told.append((org_id, search_id, request.keep_results, list(db.outcomes)))
        if search_id == "srch_05":
            raise RuntimeError("Redis is away")

    monkeypatch.setattr(identity, "confirm_password", no_check)
    monkeypatch.setattr(submit, "request_cancel", request_cancel)
    app.dependency_overrides[seams.get_announce] = lambda: announce
    headers = {"Cookie": f"{COOKIE}=live", **csrf("sess_1")}
    async with browser(app) as client:
        wrong = await client.request("DELETE", f"{V2}/org", json={"current_password": GOOD, "confirm_name": "acme"}, headers=headers)
        assert wrong.status_code == 422 and told == []
        deleted = await client.request("DELETE", f"{V2}/org", json={"current_password": GOOD, "confirm_name": "Acme"}, headers=headers)

    # A failed announcement does not fail the delete: the reaper winds that search down.
    assert deleted.status_code == 202 and set(deleted.json()) == {"purge_after"}
    assert "org.delete" in db.audited()
    # Every open search except the one that had already ended, each once, results not kept.
    assert sorted(search_id for _, search_id, _, _ in told) == open_searches[1:]
    assert all(org_id == "org_1" and keep is False for org_id, _, keep, _ in told)
    # Told only once the delete has committed, and a few at a time.
    assert all(outcomes[-1] == "commit" for _, _, _, outcomes in told)
    assert 1 < peak <= org_searches.ANNOUNCE_CONCURRENCY


async def test_deleting_the_account_cancels_the_open_searches_of_the_org_that_goes_with_it(monkeypatch) -> None:
    db = ScriptedSessions(session_script())
    # Alone in org_1, which goes with the account; a member among others in org_2, which stays.
    db.script[orgs._JOINED] = ["org_1", "org_2"]
    db.script[orgs._LOCK_MANY] = ["org_1", "org_2"]
    db.script[orgs._ROLES] = lambda p: [row(user_id="usr_1", role="owner" if p["org_id"] == "org_1" else "member")]
    db.script[orgs._COUNTS] = [row(owners=1, members=1)]
    db.script[orgs._SOFT_DELETE] = [row(deleted_at=NOW)]
    db.script[submit._OPEN_SEARCHES] = lambda p: [row(id=f"srch_{p['org_id']}_{state}") for state in ("q", "r")]
    app, identity, _ = build(db)
    asked: list[tuple[str, str, bool, str]] = []
    told: list[tuple[str, str, list[str]]] = []

    async def no_check(principal, password, *, always=False) -> None:
        return None

    async def request_cancel(session, org_id, search_id, *, keep_results=True) -> submit.CancelRequest:
        # Scoped to the org by then: the API's role may not touch its ledger otherwise.
        asked.append((org_id, search_id, keep_results, db.ran(db_engine._SET_ORG)[-1]["org_id"]))
        return submit.CancelRequest(was="queued" if search_id.endswith("q") else "running", keep_results=keep_results)

    async def announce(org_id: str, search_id: str, request: submit.CancelRequest) -> None:
        told.append((org_id, search_id, list(db.outcomes)))
        raise RuntimeError("Redis is away")

    monkeypatch.setattr(identity, "confirm_password", no_check)
    monkeypatch.setattr(submit, "request_cancel", request_cancel)
    app.dependency_overrides[seams.get_announce] = lambda: announce
    async with browser(app) as client:
        headers = {"Cookie": f"{COOKIE}=live", **csrf("sess_1")}
        gone = await client.request("DELETE", f"{V2}/account", json={"current_password": GOOD}, headers=headers)

    # A failed announcement does not fail the delete: the reaper winds that search down.
    assert gone.status_code == 204
    assert db.audited() == ["org.delete", "auth.account_deleted"]
    assert db.ran(orgs._SOFT_DELETE) == [{"id": "org_1"}]
    # Only the org that was deleted, in the transaction that deleted it, results not kept.
    assert asked == [("org_1", "srch_org_1_q", False, "org_1"), ("org_1", "srch_org_1_r", False, "org_1")]
    cancels = [index for index, (statement, _) in enumerate(db.log) if statement is submit._OPEN_SEARCHES]
    user_deleted = [index for index, (statement, _) in enumerate(db.log) if statement is users._DELETE]
    assert len(cancels) == 1 and cancels[0] < user_deleted[0]
    # Told once the delete has committed.
    assert sorted(search_id for _, search_id, _ in told) == ["srch_org_1_q", "srch_org_1_r"]
    assert all(org_id == "org_1" and outcomes[-1] == "commit" for org_id, _, outcomes in told)


async def test_an_account_deleted_without_a_hook_cancels_nothing() -> None:
    db = ScriptedSessions(session_script())
    db.script[orgs._JOINED], db.script[orgs._LOCK_MANY] = ["org_1"], ["org_1"]
    db.script[orgs._ROLES] = [row(user_id="usr_1", role="owner")]
    db.script[orgs._COUNTS] = [row(owners=1, members=1)]
    db.script[orgs._SOFT_DELETE] = [row(deleted_at=NOW)]
    _, identity, _ = build(db)

    async def no_check(principal, password, *, always=False) -> None:
        return None

    identity.confirm_password = no_check  # type: ignore[method-assign]
    principal = Principal(kind="user", org_id="org_1", user_id="usr_1", role="owner", session_id="sess_1")
    await identity.delete_account(principal, GOOD, Client(address=None, subject="x"))

    assert db.ran(submit._OPEN_SEARCHES) == [] and db.ran(db_engine._SET_ORG) == []
    assert db.audited() == ["org.delete", "auth.account_deleted"]


async def test_every_refusal_of_a_service_has_a_status_and_a_stable_code() -> None:
    cases = [
        (refused.InvalidCredentials(), 401, "invalid_credentials"),
        (refused.AccountLocked(30), 429, "account_locked"),
        (refused.Throttled(30), 429, "rate_limited"),
        (refused.EmailTaken(), 409, "email_taken"),
        (refused.OrgAlreadyClaimed(), 409, "org_already_claimed"),
        (refused.LastOwner(), 409, "last_owner"),
        (refused.Conflict("x"), 409, "conflict"),
        (refused.WeakPassword("x"), 422, "weak_password"),
        (refused.InvalidToken(), 422, "invalid_token"),
        (refused.Invalid("email", "x"), 422, "validation_failed"),
        (refused.Forbidden(), 403, "forbidden"),
        (refused.SignupClosed(), 403, "signup_closed"),
        (refused.InvitationEmailMismatch(), 403, "invitation_email_mismatch"),
        (refused.EmailNotVerified(), 403, "email_not_verified"),
        (refused.NotFound(), 404, "not_found"),
        (refused.EmailUnavailable(), 503, "feature_unavailable"),
        (refused.Busy(), 503, "busy"),
    ]
    for error, status, code in cases:
        answer = api_error(error)
        assert (answer.status, answer.code) == (status, code)
    assert api_error(refused.AccountLocked(30)).headers == {"Retry-After": "30"}
    assert api_error(refused.Invalid("email", "is taken")).fields == {"email": "is taken"}
    assert {code for _, _, code in cases} == set(STATUS)


# On Postgres, as the `prospektor_api` role
#
# Everything below needs PROSPEKTOR_TEST_DATABASE_URL. Each browser is its own client with its own
# cookie jar and address; concurrent requests each get their own database session from the app.


class Site:
    def __init__(self, app: FastAPI, identity: Identity, mailer: MemoryMailer, db: Any):
        self.app, self.identity, self.mailer, self.db = app, identity, mailer, db
        self._clients: list[httpx.AsyncClient] = []

    def browser(self) -> httpx.AsyncClient:
        client = browser(self.app, peer=f"198.51.{secrets.randbelow(250)}.{secrets.randbelow(250)}")
        self._clients.append(client)
        return client

    def program(self, key: str) -> httpx.AsyncClient:
        transport = httpx.ASGITransport(app=self.app, client=("192.0.2.10", 999))
        client = httpx.AsyncClient(transport=transport, base_url=ORIGIN, headers={"Authorization": f"Bearer {key}"})
        self._clients.append(client)
        return client

    @staticmethod
    def email(name: str = "ada") -> str:
        return f"{name}-{secrets.token_hex(4)}@corp-{secrets.token_hex(4)}.example"

    async def sign_up(self, email: str | None = None, **fields: Any) -> tuple[httpx.AsyncClient, dict[str, Any]]:
        """A new browser, signed up. Its later writes carry the CSRF token of its session."""
        client = self.browser()
        body = {"email": email or self.email(), "password": GOOD, "accept_terms": True} | fields
        response = await client.post(f"{V2}/auth/signup", json=body)
        assert response.status_code == 201, response.text
        info = response.json()
        client.headers["X-CSRF-Token"] = info["csrf_token"]
        return client, info

    async def invite(self, inviter: httpx.AsyncClient, role: str = "member") -> tuple[httpx.AsyncClient, dict[str, Any]]:
        """A new user who joins the inviter's org through an invitation link."""
        email = self.email(role)
        created = await inviter.post(f"{V2}/org/invitations", json={"email": email, "role": role})
        assert created.status_code == 201, created.text
        token = created.json()["accept_url"].rpartition("token=")[2]
        return await self.sign_up(email, invitation_token=token)

    async def scalar(self, sql: str, **params: Any) -> Any:
        async with self.db() as db:
            return (await db.execute(text(sql), params)).scalar()

    async def run(self, sql: str, **params: Any) -> None:
        async with self.db() as db, db.begin():
            await db.execute(text(sql), params)

    async def close(self) -> None:
        await asyncio.gather(*(client.aclose() for client in self._clients))


@pytest_asyncio.fixture
async def site(pk_migrated_database_url: str) -> AsyncIterator[Site]:
    engine = create_engine(pk_migrated_database_url, role="prospektor_api", pool_size=6, max_overflow=0)
    db = create_session_factory(engine)
    app, identity, mailer = build(db)
    made = Site(app, identity, mailer, db)
    yield made
    await made.close()
    await engine.dispose()


def codes(responses: list[httpx.Response]) -> list[int]:
    return sorted(response.status_code for response in responses)


async def test_pg_sign_up_then_cookie_then_me_then_sign_out(site: Site) -> None:
    email = site.email()
    client, info = await site.sign_up(email, name="Ada", org_name="Analytical Engines", country="GB")
    assert info["user"]["email"] == email and info["role"] == "owner" and info["org"]["name"] == "Analytical Engines"
    assert info["memberships"] == [{"org_id": info["org"]["id"], "org_name": "Analytical Engines", "role": "owner"}]
    assert client.cookies.get(COOKIE) and client.cookies.get("pk_csrf") == info["csrf_token"]

    session = await client.get(f"{V2}/auth/session")
    assert session.status_code == 200 and session.json() == info
    me = (await client.get(f"{V2}/me")).json()
    assert (me["org_id"], me["balance"], me["reserved"]) == (info["org"]["id"], 500, 0)
    assert me["actor"] == {"type": "user", "id": info["user"]["id"], "role": "owner"}
    renamed = await client.patch(f"{V2}/account", json={"name": "Ada L."})
    assert renamed.status_code == 200 and renamed.json()["name"] == "Ada L."

    token = client.cookies.get(COOKIE)
    out = await client.post(f"{V2}/auth/logout")
    assert out.status_code == 204 and client.cookies.get(COOKIE) is None
    # The server forgot the session: the old cookie value is nobody, at once.
    stale = await client.get(f"{V2}/auth/session", headers={"Cookie": f"{COOKIE}={token}"})
    assert (stale.status_code, error_of(stale)["code"]) == (401, "unauthenticated")
    assert await site.scalar("SELECT revoked_reason FROM sessions WHERE id = :id", id=info["session"]["id"]) == "logout"

    back = await client.post(f"{V2}/auth/login", json={"email": email, "password": GOOD})
    assert back.status_code == 200 and back.json()["session"]["id"] != info["session"]["id"]
    assert back.json()["org"]["id"] == info["org"]["id"]


async def test_pg_wrong_password_unknown_email_and_the_lock(site: Site) -> None:
    email = site.email()
    await site.sign_up(email)
    strip = lambda response: {k: v for k, v in error_of(response).items() if k != "request_id"}  # noqa: E731
    wrong = await site.browser().post(f"{V2}/auth/login", json={"email": email, "password": "not-the-password"})
    unknown = await site.browser().post(f"{V2}/auth/login", json={"email": site.email("nobody"), "password": "not-the-password"})
    assert wrong.status_code == unknown.status_code == 401 and strip(wrong) == strip(unknown)

    for _ in range(4):
        await site.browser().post(f"{V2}/auth/login", json={"email": email, "password": "not-the-password"})
    locked = await site.browser().post(f"{V2}/auth/login", json={"email": email, "password": GOOD})
    assert (locked.status_code, error_of(locked)["code"]) == (429, "account_locked")
    assert 1 <= int(locked.headers["retry-after"]) <= 60

    # One address is cut off after ten attempts a minute, whatever the account.
    hammer = site.browser()
    statuses = [(await hammer.post(f"{V2}/auth/login", json={"email": site.email("x"), "password": "wrong-password"})).status_code for _ in range(11)]
    assert statuses == [401] * 10 + [429]


async def test_pg_the_session_rotates_on_any_request_and_revocation_is_immediate(site: Site) -> None:
    email = site.email()
    client, info = await site.sign_up(email)
    first = client.cookies.get(COOKIE)
    await site.run("UPDATE sessions SET rotated_at = now() - interval '25 hours' WHERE id = :id", id=info["session"]["id"])
    response = await client.get(f"{V2}/org")
    assert response.status_code == 200
    second = client.cookies.get(COOKIE)
    assert second and second != first and cookies_set(response)[COOKIE]["httponly"]
    # The CSRF token did not change, and the previous cookie value works during the grace.
    assert (await client.patch(f"{V2}/account", json={"name": "x"})).status_code == 200
    assert (await site.browser().get(f"{V2}/auth/session", headers={"Cookie": f"{COOKIE}={first}"})).status_code == 200

    # A second browser of the same user; each can list both and revoke the other.
    other = site.browser()
    signed = (await other.post(f"{V2}/auth/login", json={"email": email, "password": GOOD})).json()
    other.headers["X-CSRF-Token"] = signed["csrf_token"]
    listed = (await client.get(f"{V2}/auth/sessions")).json()["data"]
    assert {entry["id"]: entry["current"] for entry in listed} == {info["session"]["id"]: True, signed["session"]["id"]: False}
    assert (await client.delete(f"{V2}/auth/sessions/{signed['session']['id']}")).status_code == 204
    assert (await other.get(f"{V2}/auth/session")).status_code == 401
    assert (await client.delete(f"{V2}/auth/sessions/{signed['session']['id']}")).status_code == 404

    stranger, stranger_info = await site.sign_up()
    assert (await client.delete(f"{V2}/auth/sessions/{stranger_info['session']['id']}")).status_code == 404
    assert (await stranger.get(f"{V2}/auth/session")).status_code == 200

    await other.post(f"{V2}/auth/login", json={"email": email, "password": GOOD})
    assert (await client.post(f"{V2}/auth/logout-all")).status_code == 204
    assert (await other.get(f"{V2}/auth/session")).status_code == 401
    assert (await client.get(f"{V2}/auth/session")).status_code == 401


async def test_pg_cookie_writes_need_the_csrf_token_and_key_requests_do_not(site: Site) -> None:
    client, info = await site.sign_up()
    token = client.headers.pop("X-CSRF-Token")
    for headers in ({}, {"X-CSRF-Token": "wrong"}, {"X-CSRF-Token": token, "Origin": "https://evil.example"}):
        refused_write = await client.patch(f"{V2}/account", json={"name": "Mallory"}, headers=headers)
        assert (refused_write.status_code, error_of(refused_write)["code"]) == (403, "csrf_failed")
    assert (await client.get(f"{V2}/auth/session")).json()["user"]["name"] == ""
    client.headers["X-CSRF-Token"] = token
    assert (await client.patch(f"{V2}/account", json={"name": "Ada"})).status_code == 200

    created = (await client.post(f"{V2}/api-keys", json={"label": "ci"})).json()
    program = site.program(created["secret"])
    # No Origin and no token, and the answer is about the key, not about CSRF.
    assert (await program.get(f"{V2}/me")).json()["actor"] == {"type": "api_key", "id": created["id"], "scopes": ["read", "write"]}
    management = await program.post(f"{V2}/api-keys", json={"label": "more"})
    assert (management.status_code, error_of(management)["code"]) == (403, "session_required")


async def test_pg_api_keys_secret_once_scopes_and_revocation(site: Site) -> None:
    client, info = await site.sign_up()
    created = await client.post(f"{V2}/api-keys", json={"label": "clay", "scopes": ["enrich"]})
    assert created.status_code == 201
    key = created.json()
    secret = key.pop("secret")
    listed = await client.get(f"{V2}/api-keys")
    assert listed.json() == {"data": [key | {"last_used_at": None}]} and secret not in listed.text
    assert await site.scalar("SELECT hash FROM api_keys WHERE id = :id", id=key["id"]) == key_hash(secret)

    clay = site.program(secret)
    lacking = await clay.get(f"{V2}/me")
    assert (lacking.status_code, error_of(lacking)["code"], error_of(lacking)["details"]) == (403, "insufficient_scope", {"required": "read"})
    reader = site.program((await client.post(f"{V2}/api-keys", json={"label": "ro", "scopes": ["read"]})).json()["secret"])
    assert (await reader.get(f"{V2}/org")).json()["id"] == info["org"]["id"]

    relabelled = await client.patch(f"{V2}/api-keys/{key['id']}", json={"label": "clay table"})
    assert relabelled.json()["label"] == "clay table"
    assert (await client.delete(f"{V2}/api-keys/{key['id']}")).status_code == 204
    gone = await clay.get(f"{V2}/me")
    assert (gone.status_code, error_of(gone)["code"]) == (401, "unauthenticated")
    assert (await client.delete(f"{V2}/api-keys/{key['id']}")).status_code == 404
    assert [k["id"] for k in (await client.get(f"{V2}/api-keys?include_revoked=true")).json()["data"]].count(key["id"]) == 1

    # Another organisation's key is not found, exactly as one that does not exist.
    stranger, _ = await site.sign_up()
    still = (await client.get(f"{V2}/api-keys")).json()["data"][0]["id"]
    assert (await stranger.delete(f"{V2}/api-keys/{still}")).status_code == 404
    assert (await stranger.patch(f"{V2}/api-keys/{still}", json={"label": "mine"})).status_code == 404
    assert (await reader.get(f"{V2}/org")).status_code == 200


async def test_pg_roles_are_enforced_as_the_access_column_says(site: Site) -> None:
    owner, info = await site.sign_up()
    admin, admin_info = await site.invite(owner, "admin")
    member, member_info = await site.invite(owner, "member")
    assert (admin_info["role"], member_info["role"], member_info["org"]["id"]) == ("admin", "member", info["org"]["id"])

    def refused_as(response: httpx.Response, code: str = "forbidden") -> bool:
        return (response.status_code, error_of(response)["code"]) == (403, code)

    # member: reads the org and its members; manages nothing.
    assert (await member.get(f"{V2}/org")).status_code == 200
    members = (await member.get(f"{V2}/org/members?limit=2")).json()
    assert [m["role"] for m in members["data"]] == ["owner", "admin"] and members["next_cursor"]
    rest = (await member.get(f"{V2}/org/members?limit=2&cursor={members['next_cursor']}")).json()
    assert [m["user_id"] for m in rest["data"]] == [member_info["user"]["id"]] and rest["next_cursor"] is None
    for response in (
        await member.patch(f"{V2}/org", json={"name": "Mine"}),
        await member.get(f"{V2}/api-keys"),
        await member.post(f"{V2}/api-keys", json={"label": "x"}),
        await member.get(f"{V2}/org/invitations"),
        await member.post(f"{V2}/org/invitations", json={"email": site.email(), "role": "member"}),
        await member.get(f"{V2}/org/audit-log"),
        await member.patch(f"{V2}/org/members/{admin_info['user']['id']}", json={"role": "member"}),
        await member.delete(f"{V2}/org/members/{admin_info['user']['id']}"),
        await member.request("DELETE", f"{V2}/org", json={"current_password": GOOD, "confirm_name": info["org"]["name"]}),
    ):
        assert refused_as(response)

    # admin: manages keys, invitations, settings and members, but never the owner role or the org itself.
    assert (await admin.patch(f"{V2}/org", json={"settings": {"distance_unit": "mi"}})).json()["settings"]["distance_unit"] == "mi"
    assert (await admin.post(f"{V2}/api-keys", json={"label": "x"})).status_code == 201
    assert (await admin.patch(f"{V2}/org/members/{member_info['user']['id']}", json={"role": "admin"})).json()["role"] == "admin"
    assert (await admin.patch(f"{V2}/org/members/{member_info['user']['id']}", json={"role": "member"})).status_code == 200
    for response in (
        await admin.patch(f"{V2}/org/members/{member_info['user']['id']}", json={"role": "owner"}),
        await admin.patch(f"{V2}/org/members/{info['user']['id']}", json={"role": "admin"}),
        await admin.delete(f"{V2}/org/members/{info['user']['id']}"),
        await admin.post(f"{V2}/org/invitations", json={"email": site.email(), "role": "owner"}),
        await admin.request("DELETE", f"{V2}/org", json={"current_password": GOOD, "confirm_name": info["org"]["name"]}),
    ):
        assert refused_as(response)

    # The role is read on every request: a change needs no new session.
    assert (await owner.patch(f"{V2}/org/members/{admin_info['user']['id']}", json={"role": "member"})).status_code == 200
    assert refused_as(await admin.get(f"{V2}/api-keys"))
    # Anyone may leave; a removed member is signed in with no active org.
    assert (await admin.delete(f"{V2}/org/members/me")).status_code == 204
    assert refused_as(await admin.get(f"{V2}/org"), "no_active_org")
    assert (await admin.get(f"{V2}/auth/session")).json()["org"] is None
    assert (await owner.delete(f"{V2}/org/members/me")).status_code == 409

    audit = (await owner.get(f"{V2}/org/audit-log?action=member.")).json()["data"]
    assert {entry["action"] for entry in audit} == {"member.invited", "member.joined", "member.role_changed", "member.removed"}
    assert all("email" not in entry["meta"] for entry in audit)


async def test_pg_an_invitation_accepted_twice_at_once_joins_once(site: Site) -> None:
    owner, info = await site.sign_up()
    email = site.email("invitee")
    invitee, _ = await site.sign_up(email)
    url = (await owner.post(f"{V2}/org/invitations", json={"email": email, "role": "admin"})).json()["accept_url"]
    token = url.rpartition("token=")[2]

    offer = await site.browser().post(f"{V2}/invitations/lookup", json={"token": token})
    assert offer.json()["org_name"] == info["org"]["name"] and offer.json()["role"] == "admin" and offer.json()["email"] == email

    intruder, _ = await site.sign_up()
    mismatch = await intruder.post(f"{V2}/invitations/accept", json={"token": token})
    assert (mismatch.status_code, error_of(mismatch)["code"]) == (403, "invitation_email_mismatch")

    responses = await asyncio.gather(*(invitee.post(f"{V2}/invitations/accept", json={"token": token}) for _ in range(4)))
    assert codes(responses) == [200, 422, 422, 422]
    won = next(response for response in responses if response.status_code == 200).json()
    assert (won["org"]["id"], won["role"]) == (info["org"]["id"], "admin") and len(won["memberships"]) == 2
    assert await site.scalar("SELECT count(*) FROM memberships WHERE org_id = :o AND user_id = :u", o=info["org"]["id"], u=won["user"]["id"]) == 1
    assert (await invitee.post(f"{V2}/auth/switch-org", json={"org_id": won["memberships"][0]["org_id"]})).json()["role"] == "owner"
    assert (await intruder.post(f"{V2}/auth/switch-org", json={"org_id": info["org"]["id"]})).status_code == 404

    # Re-inviting a member is a conflict; a pending invitation can be revoked, and only by its org.
    again = await owner.post(f"{V2}/org/invitations", json={"email": email, "role": "member"})
    assert (again.status_code, error_of(again)["code"]) == (409, "conflict")
    pending = (await owner.post(f"{V2}/org/invitations", json={"email": site.email(), "role": "member"})).json()
    assert (await intruder.delete(f"{V2}/org/invitations/{pending['id']}")).status_code == 404
    assert (await owner.delete(f"{V2}/org/invitations/{pending['id']}")).status_code == 204
    assert (await owner.get(f"{V2}/org/invitations")).json() == {"data": []}
    gone = await site.browser().post(f"{V2}/invitations/lookup", json={"token": pending["accept_url"].rpartition("token=")[2]})
    assert (gone.status_code, error_of(gone)["code"]) == (422, "invalid_token")


async def test_pg_two_owners_lowering_each_other_at_once_leave_one_owner(site: Site) -> None:
    first, first_info = await site.sign_up()
    second, second_info = await site.invite(first, "owner")
    org_id = first_info["org"]["id"]
    for _ in range(3):
        await site.run("UPDATE memberships SET role = 'owner' WHERE org_id = :o", o=org_id)
        responses = await asyncio.gather(
            first.patch(f"{V2}/org/members/{second_info['user']['id']}", json={"role": "admin"}),
            second.patch(f"{V2}/org/members/{first_info['user']['id']}", json={"role": "admin"}),
        )
        assert codes(responses) == [200, 403]
        assert await site.scalar("SELECT count(*) FROM memberships WHERE org_id = :o AND role = 'owner'", o=org_id) == 1

    await site.run("UPDATE memberships SET role = 'owner' WHERE org_id = :o", o=org_id)
    responses = await asyncio.gather(first.delete(f"{V2}/org/members/me"), second.delete(f"{V2}/org/members/me"))
    assert codes(responses) == [204, 409]
    assert error_of(next(r for r in responses if r.status_code == 409))["code"] == "last_owner"
    assert await site.scalar("SELECT count(*) FROM memberships WHERE org_id = :o AND role = 'owner'", o=org_id) == 1


async def test_pg_two_sign_ups_for_one_email_at_once_make_one_user(site: Site) -> None:
    email = site.email()
    body = {"email": email, "password": GOOD, "accept_terms": True}
    responses = await asyncio.gather(*(site.browser().post(f"{V2}/auth/signup", json=body) for _ in range(4)))
    assert codes(responses) == [201, 409, 409, 409]
    assert all(error_of(r)["code"] == "email_taken" and "set-cookie" not in r.headers for r in responses if r.status_code == 409)
    assert await site.scalar("SELECT count(*) FROM users WHERE email = :e", e=email) == 1
    user_id = next(r for r in responses if r.status_code == 201).json()["user"]["id"]
    assert await site.scalar("SELECT count(*) FROM memberships WHERE user_id = :u", u=user_id) == 1


async def test_pg_a_reset_link_used_twice_at_once_works_once(site: Site) -> None:
    email = site.email()
    client, info = await site.sign_up(email)
    assert (await site.browser().post(f"{V2}/auth/password/forgot", json={"email": email})).status_code == 202
    token = site.mailer.sent[-1].link.rpartition("token=")[2]
    assert site.mailer.sent[-1].template == "reset_password"

    weak = await site.browser().post(f"{V2}/auth/password/reset", json={"token": token, "password": "short"})
    assert (weak.status_code, error_of(weak)["code"]) == (422, "weak_password")
    attempts = [site.browser().post(f"{V2}/auth/password/reset", json={"token": token, "password": f"{GOOD}-{n}"}) for n in range(4)]
    responses = await asyncio.gather(*attempts)
    assert codes(responses) == [200, 422, 422, 422]
    won = next(r for r in responses if r.status_code == 200)
    assert cookies_set(won)[COOKIE].value and won.json()["user"]["email_verified"] is True
    # Every session from before the reset is gone.
    assert (await client.get(f"{V2}/auth/session")).status_code == 401
    assert (await site.browser().post(f"{V2}/auth/login", json={"email": email, "password": GOOD})).status_code == 401


async def test_pg_changing_the_password_ends_the_other_sessions(site: Site) -> None:
    email = site.email()
    client, _ = await site.sign_up(email)
    other = site.browser()
    await other.post(f"{V2}/auth/login", json={"email": email, "password": GOOD})
    wrong = await client.post(f"{V2}/auth/password/change", json={"current_password": "not-it-at-all", "new_password": GOOD + "-2"})
    assert (wrong.status_code, error_of(wrong)["code"]) == (401, "invalid_credentials")
    weak = await client.post(f"{V2}/auth/password/change", json={"current_password": GOOD, "new_password": "short"})
    assert (weak.status_code, error_of(weak)["code"]) == (422, "weak_password")
    assert (await client.post(f"{V2}/auth/password/change", json={"current_password": GOOD, "new_password": GOOD + "-2"})).status_code == 204
    assert (await client.get(f"{V2}/auth/session")).status_code == 200
    assert (await other.get(f"{V2}/auth/session")).status_code == 401
    assert (await other.post(f"{V2}/auth/login", json={"email": email, "password": GOOD + "-2"})).status_code == 200


async def test_pg_a_further_org_then_deleting_the_org_and_the_account(site: Site) -> None:
    client, info = await site.sign_up()
    created = await client.post(f"{V2}/orgs", json={"name": "Second", "accept_terms": True})
    assert created.status_code == 201 and created.json()["name"] == "Second"
    session = (await client.get(f"{V2}/auth/session")).json()
    assert session["org"]["id"] == created.json()["id"] and len(session["memberships"]) == 2
    # No starting credits for a further org.
    assert (await client.get(f"{V2}/me")).json()["balance"] == 0
    assert (await client.post(f"{V2}/orgs", json={"name": "Third", "accept_terms": False})).status_code == 422

    secret = (await client.post(f"{V2}/api-keys", json={"label": "x"})).json()["secret"]
    for body, status in (
        ({"current_password": GOOD, "confirm_name": "second"}, 422),
        ({"current_password": "not-it-at-all", "confirm_name": "Second"}, 401),
        ({"confirm_name": "Second"}, 422),
    ):
        assert (await client.request("DELETE", f"{V2}/org", json=body)).status_code == status
    deleted = await client.request("DELETE", f"{V2}/org", json={"current_password": GOOD, "confirm_name": "Second"})
    assert deleted.status_code == 202 and deleted.json()["purge_after"] > datetime.now(UTC).isoformat()
    assert (await site.program(secret).get(f"{V2}/me")).status_code == 401
    after = (await client.get(f"{V2}/auth/session")).json()
    assert after["org"] is None and [m["org_id"] for m in after["memberships"]] == [info["org"]["id"]]

    # The only owner of an org with another member cannot delete their account.
    await client.post(f"{V2}/auth/switch-org", json={"org_id": info["org"]["id"]})
    member, _ = await site.invite(client, "member")
    blocked = await client.request("DELETE", f"{V2}/account", json={"current_password": GOOD})
    assert (blocked.status_code, error_of(blocked)["code"]) == (409, "last_owner")
    wrong = await member.request("DELETE", f"{V2}/account", json={"current_password": "not-it-at-all"})
    assert wrong.status_code == 401
    gone = await member.request("DELETE", f"{V2}/account", json={"current_password": GOOD})
    assert gone.status_code == 204 and member.cookies.get(COOKIE) is None
    assert (await client.request("DELETE", f"{V2}/account", json={"current_password": GOOD})).status_code == 204
    assert await site.scalar("SELECT deleted_at IS NOT NULL FROM orgs WHERE id = :id", id=info["org"]["id"])
    assert await site.scalar("SELECT count(*) FROM users WHERE id = :id", id=info["user"]["id"]) == 0


async def test_pg_claiming_an_imported_v1_org_with_its_key(site: Site) -> None:
    org_id, key_id, secret = f"org_{secrets.token_hex(5)}", f"key_{secrets.token_hex(5)}", new_api_key()
    await site.run("INSERT INTO orgs (id, name) VALUES (:id, 'Acme')", id=org_id)
    await site.run(
        "INSERT INTO api_keys (id, org_id, hash, hint, scopes) VALUES (:id, :org, :hash, :hint, '{read,write,enrich}')",
        id=key_id, org=org_id, hash=key_hash(secret), hint=secret[:12],
    )
    # The v1 key works against v2 before anyone has an account.
    assert (await site.program(secret).get(f"{V2}/me")).json()["org_name"] == "Acme"

    body = {"password": GOOD, "accept_terms": True, "claim_api_key": secret}
    responses = await asyncio.gather(*(site.browser().post(f"{V2}/auth/signup", json=body | {"email": site.email()}) for _ in range(3)))
    assert codes(responses) == [201, 409, 409]
    assert all(error_of(r)["code"] == "org_already_claimed" for r in responses if r.status_code == 409)
    won = next(r for r in responses if r.status_code == 201).json()
    assert (won["org"]["id"], won["role"]) == (org_id, "owner")
    assert secret not in "".join(r.text for r in responses)
