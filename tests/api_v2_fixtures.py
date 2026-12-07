"""What the lists, suppression and exports API tests share: the app on real Postgres roles, seeded leads,
and the access contract of `tests/api_v2_contract.py`.

The Postgres fixture skips unless `PROSPEKTOR_TEST_DATABASE_URL` is set; the rest runs anywhere.
"""

import asyncio
import base64
import re
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest_asyncio
from api_v2_contract import ENDPOINTS, Endpoint
from fastapi import FastAPI
from fastapi.dependencies.utils import get_dependant
from fastapi.routing import iter_route_contexts
from sqlalchemy import text

from prospektor.core import ids
from prospektor.core.crypto import generate_key
from prospektor.core.models import Contact, Lead
from prospektor.core.principal import Principal
from prospektor.core.ratelimit import MemoryRateLimiter
from prospektor.db import models
from prospektor.db.engine import create_engine, create_session_factory
from prospektor.interfaces.api_v2.app import create_app
from prospektor.interfaces.api_v2.deps import Access, access_of
from prospektor.interfaces.api_v2.middleware.csrf import csrf_token
from prospektor.interfaces.api_v2.policy import API_PREFIX
from prospektor.interfaces.api_v2.resources import Resources
from prospektor.interfaces.api_v2.settings import ApiSettings
from prospektor.storage.idempotency import MemoryIdempotencyStore
from prospektor.storage.leads import PgLeads
from prospektor.storage.objects import LinkSigner, LocalObjectStore
from prospektor.tasks import Message

ORIGIN = "https://app.test"
SECRET = base64.b64encode(bytes(range(32))).decode()


def make_settings(**overrides: Any) -> ApiSettings:
    values: dict[str, Any] = {
        "env": "test",
        "database_url": "postgresql://unused",
        "redis_url": "redis://unused",
        "secret_key": SECRET,
        "credentials_keys": f"k1:{generate_key()}",
        "public_origin": ORIGIN,
        "rl_enabled": False,
    }
    return ApiSettings(_env_file=None, **(values | overrides))


# The access contract (tests/api_v2_contract.py)


def _template(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "{}", path)


@dataclass(frozen=True)
class ReferenceRow:
    """One endpoint of the contract, keyed the way mounted routes are."""

    endpoint: Endpoint

    @property
    def section(self) -> str:
        return self.endpoint.group

    @property
    def method(self) -> str:
        return self.endpoint.method

    @property
    def path(self) -> str:
        return self.endpoint.path

    @property
    def key(self) -> tuple[str, str]:
        return self.method, _template(self.path)

    @property
    def marks(self) -> frozenset[str]:
        """"I" (idempotency key honoured), "T" (takes `include_total`)."""
        return frozenset(mark for mark, on in (("I", self.endpoint.idempotent), ("T", self.endpoint.total)) if on)

    @property
    def access(self) -> Access | None:
        """The rule the route must declare; None for an endpoint with no authentication."""
        if self.endpoint.auth == "none":
            return None
        if self.endpoint.auth == "S":
            return Access(role=self.endpoint.role)  # type: ignore[arg-type]
        return Access(role=self.endpoint.role, scope=self.endpoint.scope)  # type: ignore[arg-type]


def reference_rows(*groups: str) -> list[ReferenceRow]:
    """Every endpoint of the contract, or those of the named groups."""
    return [ReferenceRow(endpoint) for endpoint in ENDPOINTS if not groups or endpoint.group in groups]


def reference_access(*groups: str) -> dict[tuple[str, str], Access | None]:
    """`(method, path)` to the access rule, for the named groups of the contract."""
    return {row.key: row.access for row in reference_rows(*groups)}


def declared_access(endpoint: Any) -> Access | None:
    """The one access rule among an endpoint's dependencies, however deep it is declared."""
    found: list[Access] = []

    def walk(dependant: Any) -> None:
        for dependency in dependant.dependencies:
            access = access_of(dependency.call)
            if access is not None:
                found.append(access)
            walk(dependency)

    walk(get_dependant(path="/", call=endpoint))
    assert len(found) <= 1, f"{endpoint.__name__} declares more than one access rule"
    return found[0] if found else None


def mounted_routes(app: FastAPI, *, documented_only: bool = True) -> dict[tuple[str, str], Any]:
    """`(method, path under /api/v2)` to the endpoint, for the routes the app mounts under the API prefix."""
    found: dict[tuple[str, str], Any] = {}
    for route in iter_route_contexts(app.router.routes):
        path = route.path or ""
        if route.endpoint is None or not path.startswith(API_PREFIX + "/"):
            continue
        if documented_only and not getattr(route, "include_in_schema", True):
            continue
        for method in (route.methods or set()) - {"HEAD"}:
            found[method, _template(path.removeprefix(API_PREFIX))] = route.endpoint
    return found


def route_access(app: FastAPI, *prefixes: str) -> dict[tuple[str, str], Access | None]:
    """The rule each documented route under `prefixes` declares, read from its dependencies."""
    return {
        key: declared_access(endpoint)
        for key, endpoint in mounted_routes(app).items()
        if key[1].startswith(prefixes)
    }


def bare_app() -> FastAPI:
    """The app with nothing behind it: enough to read its routes."""
    return create_app(resources=Resources(settings=make_settings()))


# The app over storage fakes


class FakeSession:
    """Accepts any statement (`set_org`, an audit row) and records when its transaction ends."""

    def __init__(self, log: list[str]):
        self._log = log

    async def execute(self, statement: Any, parameters: Any = None) -> None:
        self._log.append("execute")

    @asynccontextmanager
    async def begin(self) -> AsyncIterator[None]:
        try:
            yield
        except BaseException:
            self._log.append("rollback")
            raise
        self._log.append("commit")


class FakeSessions:
    def __init__(self) -> None:
        self.log: list[str] = []

    @asynccontextmanager
    async def __call__(self) -> AsyncIterator[FakeSession]:
        yield FakeSession(self.log)


FAKE_MEMBER = Principal(kind="user", org_id="org_a", user_id="usr_m", role="member", session_id="sess_m")
FAKE_ADMIN = Principal(kind="user", org_id="org_a", user_id="usr_a", role="admin", session_id="sess_a")
FAKE_KEYS = {
    "pk_live_a_rw": Principal(kind="api_key", org_id="org_a", key_id="key_a", scopes=frozenset({"read", "write"})),
    "pk_live_a_ro": Principal(kind="api_key", org_id="org_a", key_id="key_a_ro", scopes=frozenset({"read"})),
    "pk_live_b_rw": Principal(kind="api_key", org_id="org_b", key_id="key_b", scopes=frozenset({"read", "write"})),
}


@dataclass
class Wired:
    """The real app, middleware and routers with nothing behind the storage functions: tests patch those."""

    app: FastAPI
    sessions: FakeSessions
    objects: LocalObjectStore
    clock: "Clock"
    sent: "Sent"
    settings: ApiSettings

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url=ORIGIN)

    def session_headers(self, principal: Principal) -> dict[str, str]:
        token = csrf_token(self.settings.secret_bytes, principal.session_id or "")
        cookie = "cookie-admin" if principal.role == "admin" else "cookie-member"
        return {"Cookie": f"__Host-pk_session={cookie}", "Origin": ORIGIN, "X-CSRF-Token": token}


def wired(objects_dir: Path, **settings: Any) -> Wired:
    made = make_settings(**settings)
    sessions = FakeSessions()
    resources = Resources(
        settings=made,
        sessions=sessions,
        authenticator=Authenticator({"cookie-member": FAKE_MEMBER, "cookie-admin": FAKE_ADMIN}, FAKE_KEYS),
        limiter=MemoryRateLimiter(),
        idempotency=MemoryIdempotencyStore(),
    )
    app = create_app(resources=resources)
    clock, sent = Clock(), Sent()
    objects = LocalObjectStore(objects_dir, LinkSigner(made.secret_bytes, clock))
    app.state.object_store = objects
    app.state.enqueue = sent
    return Wired(app=app, sessions=sessions, objects=objects, clock=clock, sent=sent, settings=made)


# The app on Postgres


class Clock:
    def __init__(self) -> None:
        self.offset = 0.0

    def __call__(self) -> float:
        return time.time() + self.offset


@dataclass
class Sent:
    """Stands in for `tasks.enqueue`; `seen` is what a worker would have found committed at that moment."""

    messages: list[tuple[str, str, Message]] = field(default_factory=list)
    seen: list[Any] = field(default_factory=list)
    look: Any = None

    async def __call__(self, queue: str, task_name: str, message: Message) -> None:
        if self.look is not None:
            self.seen.append(await self.look(message))
        self.messages.append((queue, task_name, message))


class Authenticator:
    def __init__(self, cookies: dict[str, Principal], keys: dict[str, Principal]):
        self.cookies, self.keys = cookies, keys

    async def session(self, cookie_value: str) -> Principal | None:
        return self.cookies.get(cookie_value)

    async def api_key(self, token: str) -> Principal | None:
        return self.keys.get(token)


@dataclass
class Stack:
    app: FastAPI
    owner: Any  # sessions of the superuser login: seeding and looking behind the API
    api: Any  # sessions as `prospektor_api`
    worker: Any  # sessions as `prospektor_worker`
    org_a: str
    org_b: str
    member: Principal
    admin: Principal
    objects: LocalObjectStore
    clock: Clock
    sent: Sent
    settings: ApiSettings
    searches: dict[str, str] = field(default_factory=dict)

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url=ORIGIN)

    def session_headers(self, principal: Principal) -> dict[str, str]:
        token = csrf_token(self.settings.secret_bytes, principal.session_id or "")
        cookie = "cookie-admin" if principal.role == "admin" else "cookie-member"
        return {"Cookie": f"__Host-pk_session={cookie}", "Origin": ORIGIN, "X-CSRF-Token": token}

    async def scalar(self, sql: str, **parameters: Any) -> Any:
        async with self.owner() as session:
            return (await session.execute(text(sql), parameters)).scalar()

    async def seed_search(self, org_id: str, leads: list[Lead], status: str = "done") -> tuple[str, list[str]]:
        """A search with these leads stored as a finished search leaves them. Returns its id and the lead ids."""
        search_id = ids.new_id("srch")
        async with self.owner() as session, session.begin():
            session.add(
                models.Search(
                    id=search_id, org_id=org_id, origin="api", status=status, stage="done", params={},
                    category_query="dentist", region_query="Sydney", sources=["overture"],
                )  # fmt: skip
            )
            await session.flush()
            lead_ids = await PgLeads(session, org_id).add(search_id, leads)
        return search_id, lead_ids


KEY_A = {"Authorization": "Bearer pk_live_a_rw"}
KEY_A_READ = {"Authorization": "Bearer pk_live_a_ro"}
KEY_B = {"Authorization": "Bearer pk_live_b_rw"}


def lead(record: str, name: str = "Smile Dental", *, website: str | None = None, emails: tuple[str, ...] = ()) -> Lead:
    return Lead(
        id=record,
        name=name,
        category="dentist",
        locality="Sydney",
        country="AU",
        lat=-33.87,
        lng=151.21,
        website=website,
        domain=website.split("//")[-1].strip("/").removeprefix("www.") if website else None,
        phones=[Contact(value="+61299990000", source="overture", fetched="2026-09-23")],
        emails=[Contact(value=email, source="overture", kind="generic", fetched="2026-09-23") for email in emails],
        confidence=0.9,
    )


def error_code(response: httpx.Response) -> tuple[int, str]:
    return response.status_code, response.json()["error"]["code"]


async def open_stack(database_url: str, objects_dir: Path, **settings: Any) -> Stack:
    owner = create_engine(database_url, pool_size=2, max_overflow=2)
    # Small pools: the developer database is shared, and the race tests need only a handful of connections.
    api = create_engine(database_url, role="prospektor_api", pool_size=6, max_overflow=0)
    worker = create_engine(database_url, role="prospektor_worker", pool_size=4, max_overflow=0)
    org_a, org_b = ids.new_id("org"), ids.new_id("org")
    member_id, admin_id = ids.new_id("usr"), ids.new_id("usr")
    owner_sessions = create_session_factory(owner)
    async with owner_sessions() as session, session.begin():
        session.add_all([models.Org(id=org_a, name="A"), models.Org(id=org_b, name="B")])
        for user_id in (member_id, admin_id):
            session.add(models.User(id=user_id, email=f"{user_id}@a.test", password_hash="x"))
    member = Principal(kind="user", org_id=org_a, user_id=member_id, role="member", session_id="sess_m")
    admin = Principal(kind="user", org_id=org_a, user_id=admin_id, role="admin", session_id="sess_a")
    keys = {
        "pk_live_a_rw": Principal(kind="api_key", org_id=org_a, key_id="key_a", scopes=frozenset({"read", "write"})),
        "pk_live_a_ro": Principal(kind="api_key", org_id=org_a, key_id="key_a_ro", scopes=frozenset({"read"})),
        "pk_live_b_rw": Principal(kind="api_key", org_id=org_b, key_id="key_b", scopes=frozenset({"read", "write"})),
    }
    made = make_settings(**settings)
    resources = Resources(
        settings=made,
        sessions=create_session_factory(api),
        authenticator=Authenticator({"cookie-member": member, "cookie-admin": admin}, keys),
        limiter=MemoryRateLimiter(),
        idempotency=MemoryIdempotencyStore(),
    )
    app = create_app(resources=resources)
    clock, sent = Clock(), Sent()
    objects = LocalObjectStore(objects_dir, LinkSigner(made.secret_bytes, clock))
    app.state.object_store = objects
    app.state.enqueue = sent
    stack = Stack(
        app=app, owner=owner_sessions, api=resources.sessions, worker=create_session_factory(worker),
        org_a=org_a, org_b=org_b, member=member, admin=admin, objects=objects, clock=clock, sent=sent, settings=made,
    )  # fmt: skip
    stack._engines = (owner, api, worker)  # type: ignore[attr-defined]
    return stack


async def close_stack(stack: Stack) -> None:
    await asyncio.gather(*(engine.dispose() for engine in stack._engines))  # type: ignore[attr-defined]


@pytest_asyncio.fixture
async def stack(pk_migrated_database_url: str, tmp_path: Path) -> AsyncIterator[Stack]:
    opened = await open_stack(pk_migrated_database_url, tmp_path / "objects")
    yield opened
    await close_stack(opened)
