"""Share links through `create_app()`: the contract, what a stranger is shown, and when a link stops.

The first part needs nothing. The HTTP tests on stored leads need `PROSPEKTOR_TEST_DATABASE_URL`.
"""

import asyncio
import base64
import hashlib
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from api_v2_fixtures import (  # noqa: F401  (`stack` is a fixture)
    FAKE_MEMBER,
    KEY_A,
    KEY_A_READ,
    KEY_B,
    ORIGIN,
    Stack,
    bare_app,
    error_code,
    lead,
    reference_access,
    route_access,
    stack,
    wired,
)
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.dialects import postgresql

from prospektor.core import ids
from prospektor.core.models import Contact
from prospektor.db import models
from prospektor.interfaces.api_v2 import shared_results
from prospektor.interfaces.api_v2.deps import Access
from prospektor.interfaces.api_v2.limits import load_limits
from prospektor.interfaces.api_v2.middleware.ratelimit import buckets_for
from prospektor.interfaces.api_v2.policy import resolve
from prospektor.interfaces.api_v2.routers import share_links as router
from prospektor.interfaces.api_v2.schemas.share_links import SharedBusiness, SharedRead, SharedResults, ShareLinkCreate
from prospektor.storage import lists as list_store
from prospektor.storage import search_reads
from prospektor.storage import share_links as store

pytestmark = pytest.mark.asyncio

NOW = datetime(2026, 10, 8, tzinfo=UTC)
V2 = "/api/v2"
READ = f"{V2}/public/share-links/read"
PUBLIC_FIELDS = {
    "name", "category", "address", "locality", "postcode", "region", "country", "lat", "lng", "website", "phones", "emails",
}  # fmt: skip


def without_request_id(response: Any) -> dict[str, Any]:
    error = dict(response.json()["error"])
    error.pop("request_id")
    return error


# No services


async def test_share_routes_declare_the_access_the_reference_gives_them() -> None:
    declared = route_access(bare_app(), "/share-links", "/public/share-links")
    assert declared == reference_access("Share links")
    assert len(declared) == 4
    assert declared["POST", "/share-links"] == Access(role="member", scope="write")
    assert declared["GET", "/share-links"] == Access(role="member", scope="read")
    assert declared["DELETE", "/share-links/{}"] == Access(role="member", scope="write")
    # No credential at all: the token in the body is the whole of its access.
    assert declared["POST", "/public/share-links/read"] is None


async def test_the_public_read_has_its_own_rate_class_counted_by_address() -> None:
    app = bare_app()

    def policy(method: str, path: str):
        return resolve({"app": app, "method": method, "path": f"{V2}{path}"})

    assert policy("POST", "/public/share-links/read").rate_class == "share"
    # A replay would have to keep the answer, and the answer holds the secret.
    assert not policy("POST", "/share-links").policy.idempotent
    assert policy("POST", "/share-links").rate_class == "write"

    limits = load_limits()
    counted, applied = buckets_for(limits, "share", None, "203.0.113.9")
    assert counted == "share" and [scope for scope, _ in applied] == ["ip"]
    # Signing in is no way round the limit.
    _, signed_in = buckets_for(limits, "share", FAKE_MEMBER, "203.0.113.9")
    assert [scope for scope, _ in signed_in] == ["user"]


async def test_a_token_is_256_random_bits_and_only_its_hash_is_kept() -> None:
    tokens = {store.new_token() for _ in range(50)}
    assert len(tokens) == 50
    for token in tokens:
        assert len(base64.urlsafe_b64decode(token + "=")) == 32
    token = tokens.pop()
    assert store.token_hash(token) == hashlib.sha256(token.encode()).digest()
    assert router.share_url("https://app.test", token) == f"https://app.test/s/{token}"
    assert ids.new_id("shr").startswith("shr_")


async def test_a_link_names_exactly_one_target_and_always_ends() -> None:
    assert ShareLinkCreate(search_id="srch_1").expires_in_days == store.DEFAULT_DAYS == 7
    assert ShareLinkCreate(list_id="list_1", expires_in_days=30, title="  For Ana  ").title == "For Ana"
    wrong = (
        {},
        {"search_id": "srch_1", "list_id": "list_1"},
        {"search_id": "srch_1", "expires_in_days": 0},
        {"search_id": "srch_1", "expires_in_days": store.MAX_DAYS + 1},
        {"search_id": "srch_1", "title": "   "},
        {"search_id": "srch_1", "title": "x" * 121},
        {"search_id": "srch_1", "never_expires": True},
    )
    for body in wrong:
        with pytest.raises(ValidationError):
            ShareLinkCreate.model_validate(body)
    with pytest.raises(ValidationError):
        SharedRead.model_validate({"token": "t", "limit": 101})
    with pytest.raises(ValidationError):
        SharedRead.model_validate({"token": ""})


async def test_the_public_shape_is_the_twelve_fields_of_the_adr_and_no_id() -> None:
    assert set(SharedBusiness.model_fields) == PUBLIC_FIELDS
    assert set(SharedResults.model_fields) == {"title", "kind", "expires_at", "data", "next_cursor"}
    assert not [name for name in (*SharedBusiness.model_fields, *SharedResults.model_fields) if name.endswith("id")]


def lead_row(**changes: Any) -> SimpleNamespace:
    values: dict[str, Any] = {
        "id": "lead_1", "search_id": "srch_1", "place_key": "place-key-1", "name": "Smile Dental", "category": "dentist",
        "address": "1 George St", "locality": "Sydney", "postcode": "2000", "region": "NSW", "country": "AU",
        "lat": -33.87, "lng": 151.21, "website": "https://smile.example/", "domain": "smile.example", "confidence": 0.9,
        "crawl_status": "ok", "icp_score": 88, "icp_reasons": ["four dentists"], "icp_signals": {"size": "4"},
        "outreach_angle": "booking", "outreach_opener": "Hi Smile team", "created_at": NOW, "attributes": {},
        "core_source": "overture",
    }  # fmt: skip
    return SimpleNamespace(**(values | changes))


def contact_row(kind: str, value: str, source: str = "overture", **changes: Any) -> SimpleNamespace:
    values: dict[str, Any] = {
        "kind": kind, "value": value, "source": source, "page_url": None, "confirmed_on_site": False,
        "email_kind": "generic" if kind == "email" else None, "mx": None, "verification": None, "verified_at": None,
        "fetched_at": NOW, "key_scope": "customer" if source == "google_places" else "platform", "via_source": None,
    }  # fmt: skip
    return SimpleNamespace(**(values | changes))


async def test_what_a_customer_key_source_supplied_is_left_out() -> None:
    contacts = [
        contact_row("phone", "+61299990000"),
        contact_row("phone", "+61288880000", "google_places"),
        contact_row("email", "info@smile.example", "site_crawl"),
        # Crawled from a site only Google supplied: it exists only because of the org's key.
        contact_row("email", "via@smile.example", "site_crawl", via_source="google_places"),
        contact_row("email", "ana.silva@smile.example", "site_crawl", email_kind="personal"),
        contact_row("website", "https://smile.example/"),
    ]
    shown = shared_results.business_of(shared_results.public_lead(lead_row(), contacts))

    assert shown.phones == ["+61299990000"]
    assert shown.emails == ["info@smile.example"]
    assert shown.website == "https://smile.example/"
    # A business only the org's own key describes is not shown at all.
    assert shared_results.public_lead(lead_row(core_source="google_places"), contacts) is None


async def test_a_website_only_a_customer_key_source_supplied_is_withheld() -> None:
    only_google = [contact_row("website", "https://smile.example/", "google_places")]
    both = [*only_google, contact_row("website", "https://smile.example/")]

    assert shared_results.public_lead(lead_row(), only_google).website is None
    assert shared_results.public_lead(lead_row(), both).website == "https://smile.example/"
    # A lead stored before websites were kept as contact rows has no supplier to object to.
    assert shared_results.public_lead(lead_row(), []).website == "https://smile.example/"


async def test_a_shared_business_carries_values_only_each_once() -> None:
    contacts = [
        contact_row("phone", "+61299990000"),
        contact_row("phone", "+61299990000", "site_crawl", page_url="https://smile.example/contact"),
        contact_row("email", "info@smile.example", "site_crawl", verification="ok"),
    ]
    shown = shared_results.business_of(shared_results.public_lead(lead_row(), contacts))
    sent = shown.model_dump_json()

    assert set(shown.model_dump()) == PUBLIC_FIELDS
    assert shown.phones == ["+61299990000"]
    for private in ("lead_1", "srch_1", "place-key-1", "four dentists", "Hi Smile team", "booking", "site_crawl", "overture", "88"):
        assert private not in sent


class Statements:
    """Stands where a session would and keeps what it is sent."""

    def __init__(self) -> None:
        self.sent: list[str] = []

    async def execute(self, statement: Any, parameters: Any = None) -> Any:
        self.sent.append(str(statement.compile(dialect=postgresql.dialect())))
        row = SimpleNamespace(id="shr_1")
        return SimpleNamespace(scalar_one=lambda: 0, one=lambda: row, one_or_none=lambda: None, all=lambda: [])


async def test_every_statement_a_member_causes_names_the_org() -> None:
    session = Statements()
    await store.create(session, "org_a", target=store.Target("search", "srch_1"), title="T", days=7, user_id="usr_1")  # type: ignore[arg-type]
    await store.live(session, "org_a", search_id="srch_1")  # type: ignore[arg-type]
    await store.revoke(session, "org_a", "shr_1")  # type: ignore[arg-type]

    about_links = [sql for sql in session.sent if "share_links" in sql]
    assert len(about_links) == 4
    for sql in about_links:
        assert "org_id" in sql.split(" RETURNING ")[0]
    # The one statement with no org is the token look-up, and it reads through the definer function only.
    assert "share_links" not in str(store._BY_TOKEN) and "share_link_by_token(:token_hash)" in str(store._BY_TOKEN)


def link_row(**changes: Any) -> SimpleNamespace:
    values: dict[str, Any] = {
        "id": "shr_1", "org_id": "org_a", "search_id": "srch_1", "list_id": None, "title": "dentist in Sydney",
        "created_by_user_id": "usr_m", "created_at": NOW, "expires_at": NOW, "revoked_at": None,
    }  # fmt: skip
    return SimpleNamespace(**(values | changes))


async def test_storage_outcomes_become_the_references_answers(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = wired(tmp_path)
    asked: list[tuple] = []
    audited: list[tuple[str, str | None, dict[str, Any]]] = []
    searches = {
        ("org_a", "srch_1"): SimpleNamespace(id="srch_1", status="done", category_query="dentist", region_query="Sydney", region_name=None),
        ("org_a", "srch_running"): SimpleNamespace(id="srch_running", status="running", category_query="d", region_query="r", region_name=None),
    }  # fmt: skip

    async def get_search(session, org_id, search_id):
        return searches.get((org_id, search_id))

    async def get_list(session, org_id, list_id):
        return SimpleNamespace(id=list_id, name="Shortlist") if (org_id, list_id) == ("org_a", "list_1") else None

    async def create(session, org_id, *, target, title, days, user_id):
        asked.append((org_id, target.kind, target.id, title, days, user_id))
        if title == "One too many":
            raise store.TooManyLinks
        row = link_row(title=title, created_by_user_id=user_id)
        return (row if target.kind == "search" else link_row(search_id=None, list_id=target.id, title=title)), "secret-token"

    async def live(session, org_id, *, search_id=None, list_id=None):
        asked.append((org_id, "live", search_id, list_id))
        return [link_row()] if org_id == "org_a" else []

    async def revoke(session, org_id, link_id):
        return link_row() if (org_id, link_id) == ("org_a", "shr_1") else None

    async def audit(session, actor, action, *, target_type=None, target_id=None, meta=None):
        audited.append((action, target_id, dict(meta or {})))

    monkeypatch.setattr(search_reads, "get", get_search)
    monkeypatch.setattr(list_store, "get", get_list)
    monkeypatch.setattr(store, "create", create)
    monkeypatch.setattr(store, "live", live)
    monkeypatch.setattr(store, "revoke", revoke)
    monkeypatch.setattr(router, "audit", audit)
    member = app.session_headers(FAKE_MEMBER)
    async with app.client() as client:
        made = await client.post(f"{V2}/share-links", headers=member, json={"search_id": "srch_1"})
        of_list = await client.post(f"{V2}/share-links", headers=KEY_A, json={"list_id": "list_1", "title": "For Ana", "expires_in_days": 30})
        full = await client.post(f"{V2}/share-links", headers=KEY_A, json={"search_id": "srch_1", "title": "One too many"})
        running = await client.post(f"{V2}/share-links", headers=KEY_A, json={"search_id": "srch_running"})
        other_orgs = await client.post(f"{V2}/share-links", headers=KEY_B, json={"search_id": "srch_1"})
        no_list = await client.post(f"{V2}/share-links", headers=KEY_A, json={"list_id": "list_nope"})
        both = await client.post(f"{V2}/share-links", headers=KEY_A, json={"search_id": "srch_1", "list_id": "list_1"})
        read_only = await client.post(f"{V2}/share-links", headers=KEY_A_READ, json={"search_id": "srch_1"})
        anonymous = await client.post(f"{V2}/share-links", json={"search_id": "srch_1"})
        listed = await client.get(f"{V2}/share-links?search_id=srch_1", headers=KEY_A_READ)
        revoked = await client.delete(f"{V2}/share-links/shr_1", headers=member)
        not_theirs = await client.delete(f"{V2}/share-links/shr_1", headers=KEY_B)

    assert made.status_code == 201
    body = made.json()
    assert set(body) == {"id", "target", "title", "created_by", "created_at", "expires_at", "url"}
    assert body["url"] == f"{ORIGIN}/s/secret-token"
    assert (body["target"], body["title"], body["created_by"]) == ({"kind": "search", "id": "srch_1"}, "dentist in Sydney", "usr_m")
    assert made.headers["cache-control"] == "no-store"
    assert of_list.json()["target"] == {"kind": "list", "id": "list_1"}
    assert error_code(full) == (422, "validation_failed")
    assert error_code(running) == (409, "search_not_ready")
    assert error_code(other_orgs) == error_code(no_list) == (404, "not_found")
    assert error_code(both) == (422, "validation_failed")
    assert error_code(read_only) == (403, "insufficient_scope")
    assert error_code(anonymous) == (401, "unauthenticated")
    # The listing has no address: the secret was shown once.
    assert set(listed.json()["data"][0]) == {"id", "target", "title", "created_by", "created_at", "expires_at"}
    assert revoked.status_code == 204
    assert error_code(not_theirs) == (404, "not_found")
    # The org is the caller's; a key has no user to record; the title falls back to the search or the list's name.
    assert asked == [
        ("org_a", "search", "srch_1", "dentist in Sydney", 7, "usr_m"),
        ("org_a", "list", "list_1", "For Ana", 30, None),
        ("org_a", "search", "srch_1", "One too many", 7, None),
        ("org_a", "live", "srch_1", None),
    ]
    assert [(action, target) for action, target, _ in audited] == [
        ("share_link.created", "shr_1"), ("share_link.created", "shr_1"), ("share_link.revoked", "shr_1"),
    ]  # fmt: skip
    assert audited[0][2] == {"kind": "search", "of": "srch_1", "days": 7}
    assert "secret-token" not in repr(audited)


async def test_the_public_read_needs_no_credential_and_answers_every_dead_token_alike(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = wired(tmp_path)
    read_as: list[tuple[str, str | None, int]] = []
    links = {"live": link_row(), "orphan": link_row(id="shr_2")}

    async def by_token(session, token):
        return links.get(token)

    async def page(session, secret, link, *, cursor, limit):
        read_as.append((link.org_id, cursor, limit))
        if link.id == "shr_2":
            return None
        return SharedResults(title=link.title, kind="search", expires_at=NOW, data=[SharedBusiness(name="Smile", lat=1.0, lng=2.0)])

    monkeypatch.setattr(store, "by_token", by_token)
    monkeypatch.setattr(shared_results, "page", page)
    async with app.client() as client:
        opened = await client.post(READ, json={"token": "live"})
        # Another organisation's key is beside the point: the link decides whose rows are read.
        with_a_key = await client.post(READ, headers=KEY_B, json={"token": "live", "limit": 10, "cursor": "c"})
        unknown = await client.post(READ, json={"token": "nope"})
        orphan = await client.post(READ, json={"token": "orphan"})
        no_token = await client.post(READ, json={})
        by_get = await client.get(READ)

    assert opened.status_code == 200
    assert set(opened.json()) == {"title", "kind", "expires_at", "data", "next_cursor"}
    assert set(opened.json()["data"][0]) == PUBLIC_FIELDS
    assert opened.headers["cache-control"] == "no-store"
    assert opened.headers["x-robots-tag"] == "noindex, nofollow"
    assert with_a_key.status_code == 200
    assert read_as == [("org_a", None, 50), ("org_a", "c", 10), ("org_a", None, 50)]
    assert error_code(unknown) == error_code(orphan) == (404, "not_found")
    assert without_request_id(unknown) == without_request_id(orphan)
    assert error_code(no_token) == (422, "validation_failed")
    assert error_code(by_get) == (405, "method_not_allowed")


async def test_the_public_read_is_limited_per_address(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = wired(tmp_path, rl_enabled=True)

    async def by_token(session, token):
        return None

    monkeypatch.setattr(store, "by_token", by_token)
    async with app.client() as client:
        answers = [await client.post(READ, json={"token": f"guess-{number}"}) for number in range(34)]

    # A burst of 30, then one more a second: guessing tokens is slow.
    assert {answer.status_code for answer in answers[:30]} == {404}
    refused = next(answer for answer in answers[30:] if answer.status_code == 429)
    assert error_code(refused) == (429, "rate_limited")
    assert (refused.json()["error"]["details"]["class"], refused.json()["error"]["details"]["scope"]) == ("share", "ip")


# Postgres


async def share(client: Any, headers: dict[str, str], **body: Any) -> dict[str, Any]:
    response = await client.post(f"{V2}/share-links", headers=headers, json=body)
    assert response.status_code == 201, response.text
    return response.json()


def token_of(link: dict[str, Any]) -> str:
    return link["url"].rpartition("/s/")[2]


async def read(client: Any, link: dict[str, Any], **more: Any) -> Any:
    return await client.post(READ, json={"token": token_of(link)} | more)


async def test_pg_a_link_is_made_listed_read_and_revoked(stack: Stack) -> None:
    leads = [lead("r1", "Alpha Dental", emails=("info@alpha.example",)), lead("r2", "Beta Dental"), lead("r3", "Gamma Dental")]
    search_id, lead_ids = await stack.seed_search(stack.org_a, leads)
    async with stack.client() as client:
        link = await share(client, stack.session_headers(stack.member), search_id=search_id, title="For Ana", expires_in_days=3)
        listed = await client.get(f"{V2}/share-links", headers=KEY_A_READ)
        for_search = await client.get(f"{V2}/share-links?search_id={search_id}", headers=KEY_A)
        for_other = await client.get(f"{V2}/share-links?search_id=srch_other", headers=KEY_A)
        other_org = await client.get(f"{V2}/share-links", headers=KEY_B)
        first = await read(client, link, limit=2)
        second = await read(client, link, limit=2, cursor=first.json()["next_cursor"])
        wrong_cursor = await read(client, link, cursor="not-a-cursor")
        not_theirs = await client.delete(f"{V2}/share-links/{link['id']}", headers=KEY_B)
        revoked = await client.delete(f"{V2}/share-links/{link['id']}", headers=KEY_A)
        again = await client.delete(f"{V2}/share-links/{link['id']}", headers=KEY_A)
        after = await read(client, link)
        unknown = await client.post(READ, json={"token": store.new_token()})
        listed_after = await client.get(f"{V2}/share-links", headers=KEY_A)

    assert link["id"].startswith("shr_") and link["created_by"] == stack.member.user_id
    assert link["target"] == {"kind": "search", "id": search_id}
    assert [item["id"] for item in listed.json()["data"]] == [link["id"]] == [item["id"] for item in for_search.json()["data"]]
    assert "url" not in listed.json()["data"][0]
    assert for_other.json() == other_org.json() == {"data": []}

    assert first.status_code == 200 and first.json()["title"] == "For Ana" and first.json()["kind"] == "search"
    names = [item["name"] for item in first.json()["data"] + second.json()["data"]]
    assert sorted(names) == ["Alpha Dental", "Beta Dental", "Gamma Dental"] and second.json()["next_cursor"] is None
    sent = first.text + second.text
    for private in (stack.org_a, search_id, link["id"], stack.member.user_id, *lead_ids):
        assert private not in sent
    assert error_code(wrong_cursor) == (422, "validation_failed")

    assert error_code(not_theirs) == (404, "not_found")
    assert revoked.status_code == 204
    assert error_code(again) == (404, "not_found")
    assert error_code(after) == error_code(unknown) == (404, "not_found")
    assert without_request_id(after) == without_request_id(unknown)
    assert listed_after.json() == {"data": []}

    # Only the hash of the secret is stored, and the audit rows name the link, never the secret.
    token = token_of(link)
    stored = await stack.scalar("SELECT token_hash FROM share_links WHERE id = :id", id=link["id"])
    assert bytes(stored) == hashlib.sha256(token.encode()).digest()
    assert await stack.scalar("SELECT count(*) FROM share_links l WHERE l::text LIKE '%' || :token || '%'", token=token) == 0
    actions = "SELECT string_agg(action, ',' ORDER BY id) FROM audit_log WHERE org_id = :org AND target_id = :id"
    assert await stack.scalar(actions, org=stack.org_a, id=link["id"]) == "share_link.created,share_link.revoked"
    assert await stack.scalar("SELECT count(*) FROM audit_log a WHERE a::text LIKE '%' || :token || '%'", token=token) == 0


async def test_pg_suppression_applies_to_a_link_already_sent(stack: Stack) -> None:
    # Real public suffixes: a domain entry must be one business's registered domain, which `.example` is not.
    leads = [
        lead("r1", "Alpha Dental", website="https://alpha.com.au", emails=("info@alpha.com.au",)),
        lead("r2", "Beta Dental", website="https://beta.com.au", emails=("info@beta.com.au", "stop@beta.com.au")),
    ]
    search_id, _ = await stack.seed_search(stack.org_a, leads)
    async with stack.client() as client:
        link = await share(client, KEY_A, search_id=search_id)
        before = await read(client, link)
        entries = [{"value": "alpha.com.au"}, {"value": "stop@beta.com.au"}]
        assert (await client.post(f"{V2}/suppression", headers=KEY_A, json={"entries": entries})).status_code == 200
        after = await read(client, link)

    assert {item["name"] for item in before.json()["data"]} == {"Alpha Dental", "Beta Dental"}
    # A suppressed website takes the business with it; a suppressed address leaves the rest of it.
    assert [item["name"] for item in after.json()["data"]] == ["Beta Dental"]
    assert after.json()["data"][0]["emails"] == ["info@beta.com.au"]


async def test_pg_values_from_the_orgs_own_key_and_personal_emails_are_not_shown(stack: Stack) -> None:
    personal = Contact(value="ana.silva@alpha.example", source="overture", kind="personal", fetched="2026-09-23")
    open_lead = lead("r1", "Alpha Dental", emails=("info@alpha.example",))
    open_lead.emails.append(personal)
    search_id, lead_ids = await stack.seed_search(stack.org_a, [open_lead, lead("r2", "Google Only Dental")])
    connection_id = ids.new_id("conn")
    google_contact = text("""
        INSERT INTO lead_contacts (lead_id, kind, value, source, org_id, search_id, key_scope, connection_id, fetched_at)
        VALUES (:lead, 'phone', '+61277770000', 'google_places', :org, :search, 'customer', :connection, now())
    """)
    async with stack.owner() as session, session.begin():
        session.add(
            models.Connection(
                id=connection_id, org_id=stack.org_a, provider="google_places", label="Google Places", auth_kind="api_key",
                capabilities=["discover"], external_account_id="key", credentials_enc=b"sealed", credentials_key_id="k1",
            )  # fmt: skip
        )
        await session.flush()
        scope = {"org": stack.org_a, "search": search_id, "connection": connection_id}
        await session.execute(google_contact, scope | {"lead": lead_ids[0]})
        await session.execute(text("UPDATE leads SET core_source = 'google_places' WHERE id = :lead"), {"lead": lead_ids[1]})
    async with stack.client() as client:
        link = await share(client, KEY_A, search_id=search_id)
        shown = await read(client, link)
        table = await client.get(f"{V2}/searches/{search_id}/leads", headers=KEY_A)

    assert len(table.json()["data"]) == 2
    assert [item["name"] for item in shown.json()["data"]] == ["Alpha Dental"]
    business = shown.json()["data"][0]
    assert business["phones"] == ["+61299990000"]
    assert business["emails"] == ["info@alpha.example"]
    assert "+61277770000" not in shown.text and "ana.silva" not in shown.text


async def test_pg_a_link_ends_with_its_expiry_its_target_and_its_org(stack: Stack) -> None:
    search_id, lead_ids = await stack.seed_search(stack.org_a, [lead("r1", "Alpha Dental")])
    async with stack.client() as client:
        list_id = (await client.post(f"{V2}/lists", headers=KEY_A, json={"name": "Shortlist"})).json()["id"]
        added = await client.post(f"{V2}/lists/{list_id}/leads", headers=KEY_A, json={"selection": {"ids": lead_ids}})
        assert added.json() == {"matched": 1, "affected": 1}
        expiring = await share(client, KEY_A, search_id=search_id, expires_in_days=1)
        of_list = await share(client, KEY_A, list_id=list_id)
        of_search = await share(client, KEY_A, search_id=search_id)
        assert of_list["title"] == "Shortlist" and of_search["title"] == "dentist in Sydney"
        assert [item["name"] for item in (await read(client, of_list)).json()["data"]] == ["Alpha Dental"]

        past = "UPDATE share_links SET created_at = now() - interval '2 days', expires_at = now() - interval '1 day' WHERE id = :id"
        async with stack.owner() as session, session.begin():
            await session.execute(text(past), {"id": expiring["id"]})
        expired = await read(client, expiring)
        still_listed = await client.get(f"{V2}/share-links", headers=KEY_A)

        assert (await client.delete(f"{V2}/lists/{list_id}", headers=KEY_A)).status_code == 204
        list_gone = await read(client, of_list)
        assert (await client.delete(f"{V2}/searches/{search_id}", headers=KEY_A)).status_code == 204
        search_gone = await read(client, of_search)

        other_search, _ = await stack.seed_search(stack.org_a, [lead("r9", "Omega Dental")])
        survivor = await share(client, KEY_A, search_id=other_search)
        assert (await read(client, survivor)).status_code == 200
        async with stack.owner() as session, session.begin():
            await session.execute(text("UPDATE orgs SET deleted_at = now() WHERE id = :org"), {"org": stack.org_a})
        org_gone = await read(client, survivor)

    assert {item["id"] for item in still_listed.json()["data"]} == {of_list["id"], of_search["id"]}
    for dead in (expired, list_gone, search_gone, org_gone):
        assert error_code(dead) == (404, "not_found")
    assert without_request_id(expired) == without_request_id(list_gone) == without_request_id(org_gone)
    # The rows went with what they pointed at.
    remaining = "SELECT count(*) FROM share_links WHERE id = ANY(:ids)"
    assert await stack.scalar(remaining, ids=[of_list["id"], of_search["id"]]) == 0


async def test_pg_a_search_that_is_not_finished_and_another_orgs_records_cannot_be_shared(stack: Stack) -> None:
    running, _ = await stack.seed_search(stack.org_a, [lead("r1")], status="running")
    done, _ = await stack.seed_search(stack.org_a, [lead("r2")])
    async with stack.client() as client:
        not_ready = await client.post(f"{V2}/share-links", headers=KEY_A, json={"search_id": running})
        not_theirs = await client.post(f"{V2}/share-links", headers=KEY_B, json={"search_id": done})
        unknown_list = await client.post(f"{V2}/share-links", headers=KEY_A, json={"list_id": "list_nope"})
        too_long = await client.post(f"{V2}/share-links", headers=KEY_A, json={"search_id": done, "expires_in_days": 31})

    assert error_code(not_ready) == (409, "search_not_ready")
    assert error_code(not_theirs) == error_code(unknown_list) == (404, "not_found")
    assert error_code(too_long) == (422, "validation_failed")
    assert await stack.scalar("SELECT count(*) FROM share_links WHERE org_id = ANY(:orgs)", orgs=[stack.org_a, stack.org_b]) == 0


async def test_pg_the_cap_on_live_links_holds_when_members_share_at_once(stack: Stack, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(store, "MAX_LIVE", 5)
    search_id, _ = await stack.seed_search(stack.org_a, [lead("r1")])
    async with stack.client() as client:
        answers = await asyncio.gather(
            *(client.post(f"{V2}/share-links", headers=KEY_A, json={"search_id": search_id}) for _ in range(12))
        )
        made = [answer.json() for answer in answers if answer.status_code == 201]
        assert (await client.delete(f"{V2}/share-links/{made[0]['id']}", headers=KEY_A)).status_code == 204
        room_again = await client.post(f"{V2}/share-links", headers=KEY_A, json={"search_id": search_id})

    assert len(made) == 5
    assert {error_code(answer) for answer in answers if answer.status_code != 201} == {(422, "validation_failed")}
    assert len({token_of(link) for link in made}) == 5
    assert room_again.status_code == 201
    assert await stack.scalar("SELECT count(*) FROM share_links WHERE org_id = :org AND revoked_at IS NULL", org=stack.org_a) == 5
