"""The platform admin endpoints of API v2.

Through `create_app()` over `httpx.ASGITransport`, no network. The first part runs everywhere, over
scripted statements (`tests/identity_fakes.py`): who is let in, what each route does and audits. The
second part needs `PROSPEKTOR_TEST_DATABASE_URL` and runs the same routes on Postgres as the
`prospektor_api` role, which is where row-level security is shown to hold.
"""

import base64
import secrets
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
import pytest_asyncio
from api_v2_fixtures import ORIGIN, SECRET, bare_app, make_settings, reference_access, route_access
from fastapi import FastAPI
from identity_fakes import ScriptedSessions, answers, fast_settings, row
from sqlalchemy import text

from prospektor.core import ids
from prospektor.core.credits import ledger
from prospektor.core.identity import Identity, MemoryMailer, api_keys, orgs, platform, sessions, tokens, users
from prospektor.core.identity.secrets_ import key_hash, new_api_key
from prospektor.core.ratelimit import MemoryRateLimiter
from prospektor.db import engine as db_engine
from prospektor.db.engine import create_engine, create_session_factory
from prospektor.interfaces.api_v2.app import create_app
from prospektor.interfaces.api_v2.deps import Access
from prospektor.interfaces.api_v2.middleware.csrf import csrf_token
from prospektor.interfaces.api_v2.policy import API_PREFIX
from prospektor.interfaces.api_v2.resources import Resources, deployment_of
from prospektor.interfaces.api_v2.settings import ApiSettings
from prospektor.storage.idempotency import MemoryIdempotencyStore

pytestmark = pytest.mark.asyncio

V2 = API_PREFIX
COOKIE = "__Host-pk_session"
GOOD = "plum-harbour-41-kite"
NOW = datetime(2026, 10, 7, 9, 30, tzinfo=UTC)
ROOT = "root@operator.example"
ROUTES = [
    ("GET", "/admin/users"),
    ("GET", "/admin/orgs"),
    ("POST", "/admin/users/usr_2/disable"),
    ("POST", "/admin/users/usr_2/enable"),
    ("POST", "/admin/users/usr_2/reset-link"),
    ("POST", "/admin/orgs/org_2/credits"),
]
GRANT = {"amount": 250, "reason": "pilot top-up"}


def build(db: Any, **overrides: Any) -> FastAPI:
    settings = make_settings(**({"platform_admins": ROOT} | overrides))
    identity = Identity(
        db, MemoryRateLimiter(), settings=fast_settings(), deployment=deployment_of(settings), mailer=MemoryMailer()
    )
    resources = Resources(
        settings=settings,
        sessions=db,
        authenticator=identity.authenticator,
        identity=identity,
        idempotency=MemoryIdempotencyStore(),
    )
    return create_app(resources=resources)


def browser(app: FastAPI) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app, client=("203.0.113.9", 4321))
    return httpx.AsyncClient(transport=transport, base_url=ORIGIN, headers={"Origin": ORIGIN, "User-Agent": "tests"})


def signed_in(session_id: str = "sess_1") -> dict[str, str]:
    """The cookie and the CSRF header of the scripted session; any cookie value is that session."""
    return {"Cookie": f"{COOKIE}=live", "X-CSRF-Token": csrf_token(base64.b64decode(SECRET), session_id)}


def _user(user_id: str, email: str, **columns: Any) -> Any:
    values = {"id": user_id, "email": email, "name": "", "created_at": NOW, "last_login_at": None,
              "email_verified": True, "disabled": False}  # fmt: skip
    return row(**(values | columns))


def _org(org_id: str, name: str, **columns: Any) -> Any:
    values = {"id": org_id, "name": name, "country": None, "created_at": NOW, "credit_balance": 40,
              "credit_reserved": 10, "members": 1}  # fmt: skip
    return row(**(values | columns))


def script(email: str = ROOT, *, verified: bool = True) -> dict[Any, Any]:
    """One signed-in owner, `usr_1`, and behind the admin routes a second user and organisation."""
    session = row(id="sess_1", user_id="usr_1", org_id="org_1", role="owner", current=True, revoked=False,
                  expired=False, idle=False, grace_over=True, rotation_due=False, touch_due=False, disabled=False,
                  seconds_left=2592000)  # fmt: skip
    return {
        sessions._FIND: [session],
        users._GET: [row(id="usr_1", email=email, name="Root", email_verified=verified, created_at=NOW)],
        orgs._GET: [row(id="org_1", name="Operator", country=None, settings={}, created_at=NOW)],
        orgs._MEMBERSHIPS: [row(org_id="org_1", org_name="Operator", role="owner")],
        sessions._ONE: [row(id="sess_1", created_at=NOW, last_seen_at=NOW, expires_at=NOW, ip=None, user_agent=None)],
        platform._USERS: [_user("usr_2", "ada@customer.example"), _user("usr_1", ROOT)],
        platform._ONE_USER: answers({"usr_2": _user("usr_2", "ada@customer.example")}, "id"),
        platform._MEMBERSHIPS: [row(user_id="usr_2", org_id="org_2", org_name="Customer", role="owner")],
        platform._ORGS: [_org("org_2", "Customer"), _org("org_1", "Operator")],
        platform._ONE_ORG: answers({"org_2": _org("org_2", "Customer", credit_balance=290)}, "id"),
        platform._SEARCH_COUNT: lambda p: [7 if p["org_id"] == "org_2" else 0],
        users._DISABLE: [row(id="usr_2")],
        users._ENABLE: [row(id="usr_2")],
        sessions._REVOKE_ALL: [row(id="sess_9"), row(id="sess_8")],
        users._CREDENTIALS: [row(id="usr_2", email="ada@customer.example", password_hash="x", disabled=False, locked_for=0)],
        tokens._ISSUE: lambda p: [row(id=p["id"], email=p["email"], role=None, created_by=None, created_at=NOW, expires_at=NOW)],
        ledger._LOCK_ORG: [row(credit_balance=40, credit_reserved=10)],
        ledger._POST: [row(id=1)],
        ledger._BALANCE: [row(credit_balance=480, credit_reserved=20)],
    }


def audit_rows(db: ScriptedSessions) -> list[dict[str, Any]]:
    """Every audit row written, as the values it was inserted with."""
    rows = []
    for statement, _ in db.log:
        if getattr(getattr(statement, "table", None), "name", None) == "audit_log":
            rows.append(statement.compile().params)
    return rows


def error_of(response: httpx.Response) -> tuple[int, str]:
    return response.status_code, response.json()["error"]["code"]


async def ask(client: httpx.AsyncClient, method: str, path: str, headers: dict[str, str]) -> httpx.Response:
    body = GRANT if path.endswith("/credits") else None
    return await client.request(method, V2 + path, headers=headers, json=body)


# The reference and the settings


async def test_the_admin_routes_are_the_contracts_and_take_a_session_only() -> None:
    declared = route_access(bare_app(), "/admin")
    assert declared == reference_access("Platform administration")
    assert len(declared) == len(ROUTES) and set(declared.values()) == {Access()}


async def test_the_list_of_admins_is_read_from_the_environment_and_must_be_addresses() -> None:
    settings = make_settings(platform_admins=" Root@Operator.example , second@operator.example,")
    assert settings.platform_admins == ("root@operator.example", "second@operator.example")
    assert settings.is_platform_admin("ROOT@operator.example", True)
    # An address nobody has proved is theirs is never an admin, listed or not.
    assert not settings.is_platform_admin("root@operator.example", False)
    assert not settings.is_platform_admin("ada@customer.example", True)

    assert make_settings().platform_admins == () and not make_settings().is_platform_admin(ROOT, True)
    assert make_settings(platform_admins="").platform_admins == ()
    for wrong in ("root", "*", "root@operator.example;second@operator.example", "@operator.example"):
        with pytest.raises(ValueError, match="not email addresses"):
            make_settings(platform_admins=wrong)


async def test_the_variable_is_prospektor_platform_admins(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in (
        ("DATABASE_URL", "postgresql://unused"),
        ("REDIS_URL", "redis://unused"),
        ("SECRET_KEY", SECRET),
        ("CREDENTIALS_KEYS", make_settings().credentials_keys.get_secret_value()),
        ("PLATFORM_ADMINS", "Root@Operator.example,second@operator.example"),
        ("PLATFORM_ADMIN_MAX_GRANT", "500"),
    ):
        monkeypatch.setenv(f"PROSPEKTOR_{name}", value)
    settings = ApiSettings(_env_file=None)  # type: ignore[call-arg]
    assert settings.platform_admins == ("root@operator.example", "second@operator.example")
    assert settings.platform_admin_max_grant == 500


# Who is let in


@pytest.mark.parametrize(
    ("who", "db_script", "overrides"),
    [
        ("a member of some organisation, not listed", script("ada@customer.example"), {}),
        ("the listed address, not verified", script(ROOT, verified=False), {}),
        ("a verified address, with nobody listed", script(ROOT), {"platform_admins": ""}),
        ("a verified address that only resembles a listed one", script("root@operator.example.evil.test"), {}),
    ],
)
async def test_a_session_that_is_not_a_platform_admin_gets_404_on_every_admin_route(
    who: str, db_script: dict[Any, Any], overrides: dict[str, Any]
) -> None:
    db = ScriptedSessions(db_script)
    app = build(db, **overrides)
    async with browser(app) as client:
        unmounted = await client.get(f"{V2}/admin/nothing-here", headers=signed_in())
        assert error_of(unmounted) == (404, "not_found")
        for method, path in ROUTES:
            response = await ask(client, method, path, signed_in())
            assert error_of(response) == (404, "not_found"), (who, method, path)
            # The same words as a path that does not exist: the surface cannot be told from nothing.
            assert response.json()["error"]["message"] == unmounted.json()["error"]["message"]
        # A body that would not validate is still a 404: the caller learns nothing about the route.
        invalid = await client.post(f"{V2}/admin/orgs/org_2/credits", headers=signed_in(), json={"amount": "many"})
        assert error_of(invalid) == (404, "not_found")
        session = await client.get(f"{V2}/auth/session", headers=signed_in())
        assert session.json()["is_platform_admin"] is False

    # Nothing behind the routes ran: no listing, no change, no audit row.
    ran = {statement for statement, _ in db.log}
    assert not ran & {platform._USERS, platform._ORGS, platform._ONE_USER, platform._ONE_ORG, users._DISABLE,
                      users._ENABLE, sessions._REVOKE_ALL, tokens._ISSUE, ledger._POST}  # fmt: skip
    assert audit_rows(db) == []


async def test_an_api_key_and_no_credential_get_404_too() -> None:
    key = new_api_key()
    db = ScriptedSessions(script())
    db.script[api_keys._AUTHENTICATE] = answers(
        {key_hash(key): row(id="key_1", org_id="org_1", scopes=["read", "write", "enrich"], touch_due=False)}, "hash"
    )
    app = build(db)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN) as program:
        # The key belongs to the platform admin's own organisation and holds every scope.
        assert (await program.get(f"{V2}/me", headers={"Authorization": f"Bearer {key}"})).status_code == 200
        for method, path in ROUTES:
            by_key = await ask(program, method, path, {"Authorization": f"Bearer {key}"})
            assert error_of(by_key) == (404, "not_found"), (method, path)
        for method, path in ROUTES[:2]:
            assert error_of(await ask(program, method, path, {})) == (404, "not_found"), (method, path)
    assert audit_rows(db) == [] and not db.ran(users._GET)


async def test_an_admin_write_without_the_csrf_token_or_from_another_origin_is_refused() -> None:
    db = ScriptedSessions(script())
    app = build(db)
    async with browser(app) as client:
        for path in ("/admin/users/usr_2/disable", "/admin/orgs/org_2/credits"):
            no_token = await client.post(V2 + path, headers={"Cookie": f"{COOKIE}=live"}, json=GRANT)
            assert error_of(no_token) == (403, "csrf_failed"), path
            forged = await client.post(V2 + path, headers=signed_in() | {"Origin": "https://evil.example"}, json=GRANT)
            assert error_of(forged) == (403, "csrf_failed"), path
    assert not db.ran(users._DISABLE) and not db.ran(ledger._POST) and audit_rows(db) == []


async def test_admin_routes_are_counted_in_the_session_limit_classes() -> None:
    db = ScriptedSessions(script())
    app = build(db, rl_enabled=True)
    app.state.resources.limiter = MemoryRateLimiter()
    async with browser(app) as client:
        read = await client.get(f"{V2}/admin/users", headers=signed_in())
        write = await client.post(f"{V2}/admin/users/usr_2/enable", headers=signed_in())
    limits = app.state.resources.limits
    assert read.status_code == write.status_code == 200
    assert read.headers["X-RateLimit-Limit"] == str(limits.rate("read", "user").minute_limit)
    assert write.headers["X-RateLimit-Limit"] == str(limits.rate("write", "user").minute_limit)


# What a platform admin does


async def test_the_session_says_so_and_the_lists_cross_organisations() -> None:
    db = ScriptedSessions(script())
    app = build(db)
    async with browser(app) as client:
        assert (await client.get(f"{V2}/auth/session", headers=signed_in())).json()["is_platform_admin"] is True

        listed = await client.get(f"{V2}/admin/users", params={"q": " ada@ ", "limit": 1}, headers=signed_in())
        assert listed.status_code == 200
        page = listed.json()
        assert page["data"] == [
            {
                "id": "usr_2", "email": "ada@customer.example", "name": "", "email_verified": True, "disabled": False,
                "created_at": "2026-10-07T09:30:00Z", "last_login_at": None,
                "memberships": [{"org_id": "org_2", "org_name": "Customer", "role": "owner"}],
            }
        ]  # fmt: skip
        sent = db.ran(platform._USERS)[-1]
        assert (sent["q"], sent["limit"], sent["after_at"], sent["after_id"]) == ("ada@", 2, None, None)

        # The cursor is the last row's `(created_at, id)`, and is bound to the list and its `q`.
        again = await client.get(
            f"{V2}/admin/users", params={"q": " ada@ ", "limit": 1, "cursor": page["next_cursor"]}, headers=signed_in()
        )
        assert again.status_code == 200
        sent = db.ran(platform._USERS)[-1]
        assert (sent["after_at"], sent["after_id"]) == (NOW, "usr_2")
        for moved in ({"q": "bob"}, {}):
            other = await client.get(f"{V2}/admin/users", params=moved | {"cursor": page["next_cursor"]}, headers=signed_in())
            assert error_of(other) == (422, "validation_failed")
        on_orgs = await client.get(f"{V2}/admin/orgs", params={"q": " ada@ ", "cursor": page["next_cursor"]}, headers=signed_in())
        assert error_of(on_orgs) == (422, "validation_failed")

        organisations = await client.get(f"{V2}/admin/orgs", headers=signed_in())
        assert organisations.status_code == 200 and organisations.json()["next_cursor"] is None
        assert organisations.json()["data"][0] == {
            "id": "org_2", "name": "Customer", "country": None, "created_at": "2026-10-07T09:30:00Z",
            "balance": 40, "reserved": 10, "members": 1, "searches": 7,
        }  # fmt: skip
    # `searches` is a tenant table: each count is asked in a transaction scoped to that organisation first.
    listing = next(index for index, (statement, _) in enumerate(db.log) if statement is platform._ORGS)
    order = [(statement, params.get("org_id")) for statement, params in db.log[listing:]
             if statement in (db_engine._SET_ORG, platform._SEARCH_COUNT)]  # fmt: skip
    assert order == [
        (db_engine._SET_ORG, "org_2"), (platform._SEARCH_COUNT, "org_2"),
        (db_engine._SET_ORG, "org_1"), (platform._SEARCH_COUNT, "org_1"),
    ]  # fmt: skip
    assert audit_rows(db) == []


async def test_disabling_a_user_ends_their_sessions_and_is_audited_as_the_admin() -> None:
    db = ScriptedSessions(script())
    db.script[platform._ONE_USER] = answers({"usr_2": _user("usr_2", "ada@customer.example", disabled=True)}, "id")
    app = build(db)
    async with browser(app) as client:
        response = await client.post(f"{V2}/admin/users/usr_2/disable", headers=signed_in())
        assert response.status_code == 200 and response.json()["disabled"] is True
        assert db.ran(users._DISABLE) == [{"id": "usr_2"}]
        assert db.ran(sessions._REVOKE_ALL) == [{"user_id": "usr_2", "reason": "admin", "keep": None}]
        [written] = audit_rows(db)
        assert (written["action"], written["target_type"], written["target_id"]) == ("user.disabled", "user", "usr_2")
        assert (written["actor_type"], written["actor_id"], written["org_id"]) == ("operator", "usr_1", None)
        assert written["meta"] == {"sessions_ended": 2} and written["ip"] == "203.0.113.9"
        assert written["user_agent"] == "tests" and written["request_id"]

        # Already disabled: nothing changes, so nothing more is recorded.
        db.script[users._DISABLE] = []
        assert (await client.post(f"{V2}/admin/users/usr_2/disable", headers=signed_in())).status_code == 200
        assert len(audit_rows(db)) == 1

        own = await client.post(f"{V2}/admin/users/usr_1/disable", headers=signed_in())
        assert error_of(own) == (409, "conflict")
        unknown = await client.post(f"{V2}/admin/users/usr_none/disable", headers=signed_in())
        assert error_of(unknown) == (404, "not_found")
    assert len(db.ran(users._DISABLE)) == 2 and len(audit_rows(db)) == 1
    assert "rollback" in db.outcomes


async def test_enabling_a_user_is_audited_once() -> None:
    db = ScriptedSessions(script())
    app = build(db)
    async with browser(app) as client:
        response = await client.post(f"{V2}/admin/users/usr_2/enable", headers=signed_in())
        assert response.status_code == 200 and response.json()["id"] == "usr_2"
        db.script[users._ENABLE] = []
        assert (await client.post(f"{V2}/admin/users/usr_2/enable", headers=signed_in())).status_code == 200
    [written] = audit_rows(db)
    assert (written["action"], written["actor_type"], written["actor_id"], written["target_id"]) == (
        "user.enabled", "operator", "usr_1", "usr_2",
    )  # fmt: skip


async def test_a_reset_link_is_issued_once_shown_once_and_audited() -> None:
    db = ScriptedSessions(script())
    app = build(db)
    async with browser(app) as client:
        response = await client.post(f"{V2}/admin/users/usr_2/reset-link", headers=signed_in())
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        link = response.json()
        assert link["url"].startswith(f"{ORIGIN}/reset-password?token=") and len(link["url"]) > len(ORIGIN) + 50
        left = datetime.fromisoformat(link["expires_at"]) - datetime.now(UTC)
        assert timedelta(minutes=59) < left <= timedelta(hours=1)

        # Older links stop working, and only the hash of the new one is stored.
        assert db.ran(tokens._RETIRE) == [{"user_id": "usr_2", "purpose": "reset_password"}]
        [issued] = db.ran(tokens._ISSUE)
        assert (issued["user_id"], issued["email"], issued["purpose"]) == ("usr_2", "ada@customer.example", "reset_password")
        assert link["url"].rpartition("token=")[2].encode() not in issued["token_hash"]
        [written] = audit_rows(db)
        assert (written["action"], written["target_id"]) == ("auth.password.reset_requested", "usr_2")
        assert (written["actor_type"], written["actor_id"]) == ("operator", "usr_1")
        assert "token" not in str(written["meta"]) and link["url"] not in str(written)

        db.script[platform._ONE_USER] = answers({"usr_2": _user("usr_2", "ada@customer.example", disabled=True)}, "id")
        disabled = await client.post(f"{V2}/admin/users/usr_2/reset-link", headers=signed_in())
        assert error_of(disabled) == (409, "conflict")
        assert error_of(await client.post(f"{V2}/admin/users/usr_none/reset-link", headers=signed_in())) == (404, "not_found")
    assert len(db.ran(tokens._ISSUE)) == 1 and len(audit_rows(db)) == 1


async def test_a_grant_is_one_ledger_entry_in_the_target_org_by_the_operator() -> None:
    db = ScriptedSessions(script())
    app = build(db, platform_admin_max_grant=1000)
    async with browser(app) as client:
        response = await client.post(f"{V2}/admin/orgs/org_2/credits", headers=signed_in(), json=GRANT)
        assert response.status_code == 200
        assert response.json() == {
            "id": "org_2", "name": "Customer", "country": None, "created_at": "2026-10-07T09:30:00Z",
            "balance": 290, "reserved": 10, "members": 1, "searches": 7,
        }  # fmt: skip

        # The transaction is scoped to the organisation credited, not the admin's own, before the ledger is touched.
        touched = [statement for statement, _ in db.log if statement in (db_engine._SET_ORG, ledger._LOCK_ORG, ledger._POST)]
        assert touched == [db_engine._SET_ORG, ledger._LOCK_ORG, ledger._POST]
        assert db.ran(db_engine._SET_ORG) == [{"org_id": "org_2"}]
        [entry] = db.ran(ledger._POST)
        assert (entry["org_id"], entry["delta"], entry["kind"], entry["reason"]) == ("org_2", 250, "grant", "pilot top-up")
        assert (entry["actor_type"], entry["actor_id"], entry["dedupe_key"]) == ("operator", "usr_1", None)
        assert db.ran(ledger._MOVE) == [{"org_id": "org_2", "balance": 250, "reserved": 0}]
        [written] = audit_rows(db)
        assert (written["action"], written["target_type"], written["target_id"]) == ("credits.granted", "org", "org_2")
        assert (written["actor_type"], written["actor_id"], written["org_id"]) == ("operator", "usr_1", "org_2")
        assert written["meta"] == {"amount": 250}

        refused = [
            {"amount": 1001, "reason": "over the cap"},
            {"amount": 0, "reason": "nothing"},
            {"amount": -5, "reason": "a debit"},
            {"amount": 2.5, "reason": "half a credit"},
            {"amount": 10},
            {"amount": 10, "reason": "  "},
            {"amount": 10, "reason": "fine", "org_id": "org_1"},
        ]
        for body in refused:
            answer = await client.post(f"{V2}/admin/orgs/org_2/credits", headers=signed_in(), json=body)
            assert error_of(answer) == (422, "validation_failed"), body
        assert "amount" in (await client.post(
            f"{V2}/admin/orgs/org_2/credits", headers=signed_in(), json=refused[0]
        )).json()["error"]["fields"]

        # An organisation that does not exist, and one deleted while the grant waited: nothing is kept.
        db.script[ledger._LOCK_ORG] = answers({"org_2": row(credit_balance=40, credit_reserved=10)}, "org_id")
        assert error_of(await client.post(f"{V2}/admin/orgs/org_none/credits", headers=signed_in(), json=GRANT)) == (404, "not_found")
        db.script[platform._ONE_ORG] = []
        before = len(db.outcomes)
        assert error_of(await client.post(f"{V2}/admin/orgs/org_2/credits", headers=signed_in(), json=GRANT)) == (404, "not_found")
        assert "rollback" in db.outcomes[before:]
    assert len(audit_rows(db)) == 1


# On Postgres, as the `prospektor_api` role
#
# Everything below needs PROSPEKTOR_TEST_DATABASE_URL. The app's only database login is the role the
# API has in production: under row-level security, with no grant beyond migration 0002's.


class Site:
    def __init__(self, app: FastAPI, db: Any, root: str):
        self.app, self.db, self.root = app, db, root
        self._clients: list[httpx.AsyncClient] = []

    async def sign_up(self, email: str | None = None, **fields: Any) -> tuple[httpx.AsyncClient, dict[str, Any]]:
        peer = f"198.51.{secrets.randbelow(250)}.{secrets.randbelow(250)}"
        transport = httpx.ASGITransport(app=self.app, client=(peer, 4321))
        client = httpx.AsyncClient(transport=transport, base_url=ORIGIN, headers={"Origin": ORIGIN})
        self._clients.append(client)
        email = email or f"ada-{secrets.token_hex(4)}@corp-{secrets.token_hex(4)}.example"
        response = await client.post(f"{V2}/auth/signup", json={"email": email, "password": GOOD, "accept_terms": True} | fields)
        assert response.status_code == 201, response.text
        client.headers["X-CSRF-Token"] = response.json()["csrf_token"]
        return client, response.json()

    async def admin(self) -> tuple[httpx.AsyncClient, dict[str, Any]]:
        """The listed address, signed up and then verified, as a used emailed link would leave it."""
        client, info = await self.sign_up(self.root, org_name="Operator")
        await self.run("UPDATE users SET email_verified_at = now() WHERE id = :id", id=info["user"]["id"])
        return client, info

    async def scalar(self, sql: str, scope: str | None = None, **params: Any) -> Any:
        """`scope` is the organisation the transaction is scoped to; none leaves row-level security with no org."""
        async with self.db() as db, db.begin():
            if scope is not None:
                await db_engine.set_org(db, scope)
            return (await db.execute(text(sql), params)).scalar()

    async def run(self, sql: str, scope: str | None = None, **params: Any) -> None:
        async with self.db() as db, db.begin():
            if scope is not None:
                await db_engine.set_org(db, scope)
            await db.execute(text(sql), params)

    async def close(self) -> None:
        for client in self._clients:
            await client.aclose()


@pytest_asyncio.fixture
async def site(pk_migrated_database_url: str) -> AsyncIterator[Site]:
    engine = create_engine(pk_migrated_database_url, role="prospektor_api", pool_size=6, max_overflow=0)
    db = create_session_factory(engine)
    # The migrated database is shared by the session, so each test lists its own address.
    root = f"root-{secrets.token_hex(4)}@operator.example"
    made = Site(build(db, platform_admins=f"someone-else@operator.example,{root.upper()}"), db, root)
    yield made
    await made.close()
    await engine.dispose()


async def _seed_search(site: Site, org_id: str) -> None:
    sql = """
    INSERT INTO searches (id, org_id, origin, status, stage, params, category_query, region_query, sources)
    VALUES (:id, :org_id, 'api', 'done', 'done', '{}', 'dentist', 'Sydney', ARRAY['overture'])
    """
    await site.run(sql, scope=org_id, org_id=org_id, id=ids.new_id("srch"))


async def test_pg_the_listed_address_is_an_admin_only_once_it_is_verified(site: Site) -> None:
    client, info = await site.sign_up(site.root, org_name="Operator")
    assert info["is_platform_admin"] is False
    for method, path in (("GET", "/admin/users"), ("GET", "/admin/orgs"), ("POST", f"/admin/users/{info['user']['id']}/enable")):
        assert error_of(await client.request(method, V2 + path)) == (404, "not_found")

    await site.run("UPDATE users SET email_verified_at = now() WHERE id = :id", id=info["user"]["id"])
    assert (await client.get(f"{V2}/auth/session")).json()["is_platform_admin"] is True
    assert (await client.get(f"{V2}/admin/users", params={"q": site.root})).json()["data"][0]["id"] == info["user"]["id"]

    # A disabled admin is nobody at once: the session is dead before the list is consulted.
    await site.run("UPDATE users SET disabled_at = now() WHERE id = :id", id=info["user"]["id"])
    assert error_of(await client.get(f"{V2}/admin/users")) == (404, "not_found")


async def test_pg_everyone_else_gets_404_with_a_session_and_with_a_key(site: Site) -> None:
    await site.admin()
    customer, info = await site.sign_up(org_name="Customer")
    await site.run("UPDATE users SET email_verified_at = now() WHERE id = :id", id=info["user"]["id"])
    key = (await customer.post(f"{V2}/api-keys", json={"label": "all", "scopes": ["read", "write", "enrich"]})).json()
    bearer = {"Authorization": f"Bearer {key['secret']}"}
    transport = httpx.ASGITransport(app=site.app, client=("192.0.2.10", 999))
    async with httpx.AsyncClient(transport=transport, base_url=ORIGIN) as program:
        routes = [
            ("GET", "/admin/users"),
            ("GET", "/admin/orgs"),
            ("POST", f"/admin/users/{info['user']['id']}/disable"),
            ("POST", f"/admin/users/{info['user']['id']}/enable"),
            ("POST", f"/admin/users/{info['user']['id']}/reset-link"),
            ("POST", f"/admin/orgs/{info['org']['id']}/credits"),
        ]
        for method, path in routes:
            body = GRANT if path.endswith("/credits") else None
            assert error_of(await customer.request(method, V2 + path, json=body)) == (404, "not_found"), path
            assert error_of(await program.request(method, V2 + path, headers=bearer, json=body)) == (404, "not_found"), path
            assert error_of(await program.request(method, V2 + path, json=body, headers={"Origin": ORIGIN})) == (404, "not_found"), path
    assert (await customer.get(f"{V2}/auth/session")).json()["is_platform_admin"] is False
    assert (await customer.get(f"{V2}/credits")).json()["balance"] == 500
    assert await site.scalar("SELECT disabled_at FROM users WHERE id = :id", id=info["user"]["id"]) is None


async def test_pg_the_lists_show_every_user_and_organisation_and_page_by_cursor(site: Site) -> None:
    admin, root = await site.admin()
    tag = secrets.token_hex(4)
    made = [await site.sign_up(f"u{number}-{tag}@corp-{tag}.example", org_name=f"Corp {tag} {number}") for number in range(3)]
    newest = made[-1][1]
    await _seed_search(site, newest["org"]["id"])
    await _seed_search(site, newest["org"]["id"])

    first = (await admin.get(f"{V2}/admin/users", params={"q": f"-{tag}@CORP", "limit": 2})).json()
    assert [user["email"] for user in first["data"]] == [f"u2-{tag}@corp-{tag}.example", f"u1-{tag}@corp-{tag}.example"]
    assert first["data"][0]["memberships"] == [{"org_id": newest["org"]["id"], "org_name": f"Corp {tag} 2", "role": "owner"}]
    assert first["data"][0]["email_verified"] is False and first["data"][0]["last_login_at"] is None
    rest = (await admin.get(f"{V2}/admin/users", params={"q": f"-{tag}@CORP", "limit": 2, "cursor": first["next_cursor"]})).json()
    assert [user["email"] for user in rest["data"]] == [f"u0-{tag}@corp-{tag}.example"] and rest["next_cursor"] is None
    # `%` and `_` are the characters themselves, not wildcards.
    assert (await admin.get(f"{V2}/admin/users", params={"q": "%"})).json()["data"] == []
    everyone = (await admin.get(f"{V2}/admin/users", params={"limit": 200})).json()["data"]
    assert {root["user"]["id"], *(info["user"]["id"] for _, info in made)} <= {user["id"] for user in everyone}

    organisations = (await admin.get(f"{V2}/admin/orgs", params={"q": f"corp {tag}", "limit": 2})).json()
    assert [org["name"] for org in organisations["data"]] == [f"Corp {tag} 2", f"Corp {tag} 1"]
    shown = organisations["data"][0]
    assert (shown["balance"], shown["reserved"], shown["members"], shown["searches"]) == (500, 0, 1, 2)
    assert organisations["data"][1]["searches"] == 0
    older = (await admin.get(f"{V2}/admin/orgs", params={"q": f"corp {tag}", "limit": 2, "cursor": organisations["next_cursor"]})).json()
    assert [org["name"] for org in older["data"]] == [f"Corp {tag} 0"] and older["next_cursor"] is None
    by_id = (await admin.get(f"{V2}/admin/orgs", params={"q": newest["org"]["id"]})).json()["data"]
    assert [org["id"] for org in by_id] == [newest["org"]["id"]]

    # The admin's own organisation is unchanged by the looking: its session still reads only its own rows.
    assert (await admin.get(f"{V2}/searches")).json()["data"] == []


async def test_pg_disable_ends_the_sessions_and_enable_lets_the_user_back_in(site: Site) -> None:
    admin, root = await site.admin()
    customer, info = await site.sign_up()
    user_id, email = info["user"]["id"], info["user"]["email"]

    disabled = await admin.post(f"{V2}/admin/users/{user_id}/disable")
    assert disabled.status_code == 200 and disabled.json()["disabled"] is True
    assert error_of(await customer.get(f"{V2}/auth/session")) == (401, "unauthenticated")
    assert await site.scalar("SELECT revoked_reason FROM sessions WHERE id = :id", id=info["session"]["id"]) == "admin"
    again = await customer.post(f"{V2}/auth/login", json={"email": email, "password": GOOD})
    assert error_of(again) == (401, "invalid_credentials")
    assert error_of(await admin.post(f"{V2}/admin/users/{user_id}/reset-link")) == (409, "conflict")
    assert (await admin.post(f"{V2}/admin/users/{user_id}/disable")).status_code == 200
    assert error_of(await admin.post(f"{V2}/admin/users/{root['user']['id']}/disable")) == (409, "conflict")

    enabled = await admin.post(f"{V2}/admin/users/{user_id}/enable")
    assert enabled.status_code == 200 and enabled.json()["disabled"] is False
    assert (await customer.post(f"{V2}/auth/login", json={"email": email, "password": GOOD})).status_code == 200

    audited = "SELECT string_agg(action, ',' ORDER BY id) FROM audit_log WHERE actor_type = 'operator' AND actor_id = :admin AND target_id = :user"
    assert await site.scalar(audited, admin=root["user"]["id"], user=user_id) == "user.disabled,user.enabled"
    assert error_of(await admin.post(f"{V2}/admin/users/usr_nobody/disable")) == (404, "not_found")


async def test_pg_a_reset_link_from_an_admin_resets_the_password_once(site: Site) -> None:
    admin, root = await site.admin()
    customer, info = await site.sign_up()
    first = (await admin.post(f"{V2}/admin/users/{info['user']['id']}/reset-link")).json()
    second = (await admin.post(f"{V2}/admin/users/{info['user']['id']}/reset-link")).json()
    assert first["url"] != second["url"] and second["url"].startswith(f"{ORIGIN}/reset-password?token=")

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=site.app), base_url=ORIGIN, headers={"Origin": ORIGIN}) as visitor:
        body = {"token": first["url"].rpartition("token=")[2], "password": "walnut-ferry-88-lamp"}
        assert error_of(await visitor.post(f"{V2}/auth/password/reset", json=body)) == (422, "invalid_token")
        body["token"] = second["url"].rpartition("token=")[2]
        used = await visitor.post(f"{V2}/auth/password/reset", json=body)
        assert used.status_code == 200 and used.json()["user"]["id"] == info["user"]["id"]
        visitor.cookies.clear()
        assert error_of(await visitor.post(f"{V2}/auth/password/reset", json=body)) == (422, "invalid_token")
    assert error_of(await customer.get(f"{V2}/auth/session")) == (401, "unauthenticated")

    requested = "SELECT count(*) FROM audit_log WHERE action = 'auth.password.reset_requested' AND actor_type = 'operator' AND actor_id = :admin AND target_id = :user"
    assert await site.scalar(requested, admin=root["user"]["id"], user=info["user"]["id"]) == 2


async def test_pg_a_grant_reaches_another_organisations_ledger_and_only_that_one(site: Site) -> None:
    admin, root = await site.admin()
    customer, info = await site.sign_up(org_name="Customer")
    bystander, other = await site.sign_up(org_name="Bystander")
    org_id = info["org"]["id"]

    granted = await admin.post(f"{V2}/admin/orgs/{org_id}/credits", json=GRANT)
    assert granted.status_code == 200, granted.text
    assert (granted.json()["id"], granted.json()["balance"]) == (org_id, 750)
    assert (await customer.get(f"{V2}/credits")).json()["balance"] == 750
    assert (await bystander.get(f"{V2}/credits")).json()["balance"] == 500
    assert (await admin.get(f"{V2}/credits")).json()["balance"] == 500

    entry = (await customer.get(f"{V2}/credits/ledger", params={"kind": "grant"})).json()["data"][0]
    assert (entry["delta"], entry["reason"], entry["actor"]) == (250, "pilot top-up", {"type": "operator", "id": root["user"]["id"]})
    # The customer's own audit log shows who credited them; the admin's organisation's does not.
    theirs = (await customer.get(f"{V2}/org/audit-log", params={"action": "credits."})).json()["data"]
    assert [(row["action"], row["actor_type"], row["actor_id"], row["meta"]) for row in theirs] == [
        ("credits.granted", "operator", root["user"]["id"], {"amount": 250})
    ]
    assert (await admin.get(f"{V2}/org/audit-log", params={"action": "credits."})).json()["data"] == []

    # Row-level security was not loosened to do it: with no organisation set the role sees no ledger row,
    # and scoped to the bystander it sees none of the customer's.
    assert await site.scalar("SELECT count(*) FROM credit_ledger") == 0
    assert await site.scalar("SELECT count(*) FROM credit_ledger WHERE org_id = :org", scope=other["org"]["id"], org=org_id) == 0
    assert await site.scalar("SELECT count(*) FROM credit_ledger WHERE kind = 'grant'", scope=org_id) == 2
    totals = "SELECT credit_balance = (SELECT sum(delta) FROM credit_ledger) FROM orgs WHERE id = :org"
    assert await site.scalar(totals, scope=org_id, org=org_id) is True

    assert error_of(await admin.post(f"{V2}/admin/orgs/org_nobody/credits", json=GRANT)) == (404, "not_found")
    too_much = await admin.post(f"{V2}/admin/orgs/{org_id}/credits", json={"amount": 100_001, "reason": "too much"})
    assert error_of(too_much) == (422, "validation_failed")
    await site.run("UPDATE orgs SET deleted_at = now() WHERE id = :id", id=other["org"]["id"])
    assert error_of(await admin.post(f"{V2}/admin/orgs/{other['org']['id']}/credits", json=GRANT)) == (404, "not_found")
    assert await site.scalar("SELECT credit_balance FROM orgs WHERE id = :id", id=other["org"]["id"]) == 500
