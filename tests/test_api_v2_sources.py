"""The source endpoints: the catalogue, the owner's acknowledgement, the key and the purge.

The first half runs the real app over an in-memory `org_sources`; the second (`test_pg_…`) needs
`PROSPEKTOR_TEST_DATABASE_URL` and runs the same routes, and the purge, on Postgres. Google is
`google_fakes.FakeGoogle` throughout: no network, no real key.
"""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from api_v2_fixtures import (  # noqa: F401  (`stack` is a fixture)
    FAKE_ADMIN,
    FAKE_MEMBER,
    KEY_A,
    ORIGIN,
    Stack,
    Wired,
    stack,
    wired,
)
from google_fakes import KEY, LEEDS, FakeGoogle, connector, grid
from lake_fixtures import RELEASE, record
from sources_fakes import MemoryOrgSources
from sqlalchemy import text

from prospektor.core import ids
from prospektor.core.models import Contact
from prospektor.core.principal import Principal
from prospektor.db import models
from prospektor.interfaces.api_v2 import openapi
from prospektor.interfaces.api_v2.errors import ApiError
from prospektor.interfaces.api_v2.middleware.csrf import csrf_token
from prospektor.interfaces.api_v2.routers import searches as searches_router
from prospektor.interfaces.api_v2.routers import sources as sources_router
from prospektor.interfaces.api_v2.schemas.searches import SearchParams
from prospektor.resolution.lead import to_lead
from prospektor.resolution.resolve import resolve
from prospektor.sources.credentials import open_key
from prospektor.sources.registry import DISABLED_ENV, Registry, default_registry
from prospektor.storage.leads import PgLeads
from prospektor.workers import source_purge as purge_worker

pytestmark = pytest.mark.asyncio

V2 = "/api/v2"
GOOGLE = f"{V2}/sources/google_places"
VERSION = "google-places-2026-10"
OWNER = Principal(kind="user", org_id="org_a", user_id="usr_o", role="owner", session_id="sess_o")
ACCEPT = {"accepted": True, "acknowledgement_version": VERSION}


def known_sources() -> Registry:
    """The open sources and a Google connector that does not pace itself."""
    made = default_registry()
    made.register(connector())
    return made


def headers(app_secret: bytes, principal: Principal) -> dict[str, str]:
    return {
        "Cookie": f"__Host-pk_session=cookie-{principal.role}",
        "Origin": ORIGIN,
        "X-CSRF-Token": csrf_token(app_secret, principal.session_id or ""),
    }


class Desk:
    """The app over an in-memory store, with an owner, an admin and a member of one organisation."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, available: bool = True):
        monkeypatch.setenv(DISABLED_ENV, "" if available else "google_places")
        self.wired: Wired = wired(tmp_path / "objects")
        self.store = MemoryOrgSources()
        self.google = FakeGoogle(grid(3, LEEDS))
        app = self.wired.app
        app.state.resources.authenticator.cookies["cookie-owner"] = OWNER
        app.state.sources = known_sources()
        app.state.source_http = self.google.client()
        monkeypatch.setattr(sources_router, "store", self.store)
        monkeypatch.setattr(sources_router.source_purge, "tagged", self.store.tagged)
        monkeypatch.setattr(sources_router.connection_store, "disconnect", self.store.disconnect)
        self.client = self.wired.client()

    def as_(self, principal: Principal) -> dict[str, str]:
        return headers(self.wired.settings.secret_bytes, principal)

    async def ask(self, method: str, path: str, principal: Principal = OWNER, **kwargs: Any) -> httpx.Response:
        return await self.client.request(method, path, headers=self.as_(principal), **kwargs)

    async def ready(self) -> None:
        """Accepted by the owner, with a working key."""
        assert (await self.ask("POST", f"{GOOGLE}/acknowledge", json=ACCEPT)).status_code == 200
        saved = await self.ask("PUT", f"{GOOGLE}/credentials", FAKE_ADMIN, json={"credentials": {"api_key": KEY}})
        assert saved.status_code == 200, saved.text


@pytest.fixture
def desk(tmp_path, monkeypatch) -> Desk:
    return Desk(tmp_path, monkeypatch)


def code(response: httpx.Response) -> tuple[int, str]:
    return response.status_code, response.json()["error"]["code"]


# The catalogue


async def test_the_catalogue_lists_google_as_off_unconfigured_and_at_the_customers_risk(desk: Desk):
    listed = (await desk.ask("GET", f"{V2}/sources", FAKE_MEMBER)).json()["data"]
    by_name = {source["name"]: source for source in listed}
    assert set(by_name) == {"alltheplaces", "foursquare_os", "google_places", "overture"}

    google = by_name["google_places"]
    assert (google["kind"], google["credential_scope"], google["default_enabled"], google["enabled"]) == ("live", "org", False, False)
    assert google["available"] is True and google["status"] == "unconfigured" and google["connection"] is None
    assert google["credential_fields"] == [{"name": "api_key", "label": "API key", "secret": True}]
    assert google["licence"]["resale"] == "customer_risk" and "not permitted" in google["description"]
    statement = google["acknowledgement"]
    assert (statement["required"], statement["version"], statement["current"]) == (True, VERSION, False)
    assert "That is not permitted by those terms." in statement["text"]

    overture = by_name["overture"]
    assert (overture["credential_scope"], overture["enabled"], overture["status"]) == ("none", True, "ok")
    assert overture["acknowledgement"]["required"] is False and overture["connection"] is None
    assert (await desk.ask("GET", f"{V2}/sources/nothing", FAKE_MEMBER)).status_code == 404
    assert (await desk.client.get(f"{V2}/sources", headers=KEY_A)).status_code == 200  # a read key may list


async def test_the_source_object_carries_every_field_of_its_schema(desk: Desk):
    written = set(openapi.document()["components"]["schemas"]["Source"]["properties"])
    google = (await desk.ask("GET", GOOGLE, FAKE_MEMBER)).json()
    assert set(google) == written


async def test_switched_off_for_the_platform_it_is_listed_unavailable_and_its_statement_is_not_shown(tmp_path, monkeypatch):
    desk = Desk(tmp_path, monkeypatch, available=False)
    google = (await desk.ask("GET", GOOGLE)).json()
    assert google["available"] is False and "switched this source off" in google["unavailable_reason"]
    assert google["acknowledgement"]["text"] is None and google["enabled"] is False
    assert code(await desk.ask("POST", f"{GOOGLE}/acknowledge", json=ACCEPT)) == (409, "source_unavailable")
    assert code(await desk.ask("PUT", f"{GOOGLE}/credentials", json={"credentials": {"api_key": KEY}})) == (409, "source_unavailable")
    assert desk.google.requests == [] and desk.store.rows == {}


# The acknowledgement


async def test_only_an_owner_can_accept_the_statement(desk: Desk):
    assert code(await desk.ask("POST", f"{GOOGLE}/acknowledge", FAKE_ADMIN, json=ACCEPT)) == (403, "owner_required")
    assert code(await desk.ask("POST", f"{GOOGLE}/acknowledge", FAKE_MEMBER, json=ACCEPT)) == (403, "owner_required")
    by_key = await desk.client.post(f"{GOOGLE}/acknowledge", headers=KEY_A, json=ACCEPT)
    assert code(by_key) == (403, "session_required")
    assert desk.store.rows == {}


async def test_an_acceptance_must_be_explicit_and_of_the_current_text(desk: Desk):
    assert code(await desk.ask("POST", f"{GOOGLE}/acknowledge", json=ACCEPT | {"accepted": False})) == (422, "validation_failed")
    old = ACCEPT | {"acknowledgement_version": "google-places-2025-01"}
    assert code(await desk.ask("POST", f"{GOOGLE}/acknowledge", json=old)) == (422, "validation_failed")
    assert code(await desk.ask("POST", f"{V2}/sources/overture/acknowledge", json=ACCEPT)) == (422, "validation_failed")
    assert desk.store.rows == {}


async def test_an_acceptance_records_who_when_and_which_text_and_turns_nothing_on(desk: Desk):
    accepted = await desk.ask("POST", f"{GOOGLE}/acknowledge", json=ACCEPT)
    assert accepted.status_code == 200
    statement = accepted.json()["acknowledgement"]
    assert (statement["current"], statement["acknowledged_by"], statement["version"]) == (True, "usr_o", VERSION)
    assert accepted.json()["enabled"] is False and accepted.json()["status"] == "unconfigured"
    row = desk.store.rows["org_a", "google_places"]
    assert (row.acknowledged_by, row.acknowledgement_version) == ("usr_o", VERSION)
    assert isinstance(row.acknowledged_at, datetime) and row.enabled is False


# The key


async def test_no_key_is_taken_and_no_call_is_made_before_the_owner_has_accepted(desk: Desk):
    refused = await desk.ask("PUT", f"{GOOGLE}/credentials", FAKE_ADMIN, json={"credentials": {"api_key": KEY}})
    assert code(refused) == (409, "conflict")
    assert desk.google.requests == [] and desk.store.held == {}


async def test_a_key_is_tested_sealed_and_never_returned(desk: Desk):
    await desk.ask("POST", f"{GOOGLE}/acknowledge", json=ACCEPT)
    wrong = await desk.ask("PUT", f"{GOOGLE}/credentials", FAKE_ADMIN, json={"credentials": {"api_key": "a-key-google-refuses"}})
    assert code(wrong) == (422, "validation_failed") and desk.store.held == {}
    assert "a-key-google-refuses" not in wrong.text

    saved = await desk.ask("PUT", f"{GOOGLE}/credentials", FAKE_ADMIN, json={"credentials": {"api_key": KEY}})
    source = saved.json()
    assert saved.status_code == 200 and KEY not in saved.text
    assert (source["enabled"], source["status"]) == (True, "ok")
    assert (source["connection"]["hint"], source["connection"]["status"]) == (KEY[-4:], "active")

    [held] = desk.store.held.values()
    assert KEY.encode() not in held.credentials_enc
    assert open_key(desk.wired.settings.key_ring(), held) == KEY
    assert (held.org_id, held.provider) == ("org_a", "google_places")

    # A replaced key stays on the same connection: values already stored under it keep their tag.
    again = await desk.ask("PUT", f"{GOOGLE}/credentials", FAKE_ADMIN, json={"credentials": {"api_key": KEY}})
    assert again.json()["connection"]["id"] == source["connection"]["id"] and len(desk.store.held) == 1


async def test_a_key_is_refused_for_a_source_that_takes_none_and_for_a_member(desk: Desk):
    for body in ({"credentials": {}}, {"credentials": {"api_key": " "}}, {"credentials": {"api_key": KEY, "other": "x"}}):
        await desk.ask("POST", f"{GOOGLE}/acknowledge", json=ACCEPT)
        assert code(await desk.ask("PUT", f"{GOOGLE}/credentials", FAKE_ADMIN, json=body)) == (422, "validation_failed")
    overture = await desk.ask("PUT", f"{V2}/sources/overture/credentials", FAKE_ADMIN, json={"credentials": {"api_key": KEY}})
    assert code(overture) == (422, "validation_failed")
    member = await desk.ask("PUT", f"{GOOGLE}/credentials", FAKE_MEMBER, json={"credentials": {"api_key": KEY}})
    assert code(member) == (403, "forbidden")


async def test_a_stored_key_can_be_tested_and_a_refused_one_needs_attention(desk: Desk):
    assert code(await desk.ask("POST", f"{GOOGLE}/test", FAKE_ADMIN)) == (409, "conflict")
    await desk.ready()
    tested = (await desk.ask("POST", f"{GOOGLE}/test", FAKE_ADMIN)).json()
    assert tested["ok"] is True and tested["checked_at"]

    desk.google.key = "google-revoked-it"
    tested = (await desk.ask("POST", f"{GOOGLE}/test", FAKE_ADMIN)).json()
    assert tested["ok"] is False and KEY not in tested["message"]
    source = (await desk.ask("GET", GOOGLE)).json()
    assert (source["status"], source["connection"]["status"]) == ("error", "needs_reauth")


async def test_deleting_the_key_turns_the_source_off(desk: Desk):
    await desk.ready()
    assert (await desk.ask("DELETE", f"{GOOGLE}/credentials", FAKE_ADMIN)).status_code == 204
    [held] = desk.store.held.values()
    assert (held.status, held.credentials_enc) == ("disconnected", None)
    source = (await desk.ask("GET", GOOGLE)).json()
    assert (source["enabled"], source["connection"], source["status"]) == (False, None, "unconfigured")
    assert source["acknowledgement"]["current"] is True  # the acceptance stands; a new key needs no new one
    assert (await desk.ask("DELETE", f"{GOOGLE}/credentials", FAKE_ADMIN)).status_code == 204


# Switching it on, and its caps


async def test_it_cannot_be_turned_on_without_an_acceptance_and_a_key(desk: Desk):
    assert code(await desk.ask("PATCH", GOOGLE, FAKE_ADMIN, json={"enabled": True})) == (403, "source_not_acknowledged")
    await desk.ask("POST", f"{GOOGLE}/acknowledge", json=ACCEPT)
    assert code(await desk.ask("PATCH", GOOGLE, FAKE_ADMIN, json={"enabled": True})) == (409, "conflict")
    await desk.ready()
    assert (await desk.ask("PATCH", GOOGLE, FAKE_ADMIN, json={"enabled": False})).json()["enabled"] is False
    assert (await desk.ask("PATCH", GOOGLE, FAKE_ADMIN, json={"enabled": True})).json()["enabled"] is True
    assert code(await desk.ask("PATCH", GOOGLE, FAKE_MEMBER, json={"enabled": True})) == (403, "forbidden")


async def test_the_caps_are_numbers_and_nothing_else_is_a_setting(desk: Desk):
    capped = await desk.ask("PATCH", GOOGLE, FAKE_ADMIN, json={"settings": {"max_calls_per_search": 40, "max_usd_per_search": 1.5}})
    assert capped.json()["settings"] == {"max_calls_per_search": 40, "max_usd_per_search": 1.5}
    cleared = await desk.ask("PATCH", GOOGLE, FAKE_ADMIN, json={"settings": {"max_calls_per_search": None}})
    assert cleared.json()["settings"] == {"max_usd_per_search": 1.5}
    for bad in ({"max_calls_per_search": -1}, {"max_calls_per_search": 1.5}, {"max_calls_per_search": True}, {"last_purge": {}}):
        assert code(await desk.ask("PATCH", GOOGLE, FAKE_ADMIN, json={"settings": bad})) == (422, "validation_failed")
    assert code(await desk.ask("PATCH", GOOGLE, FAKE_ADMIN, json={"connection_id": "conn_x"})) == (422, "validation_failed")
    assert code(await desk.ask("PATCH", f"{V2}/sources/overture", FAKE_ADMIN, json={"enabled": False})) == (409, "conflict")


# The purge


async def test_a_purge_is_confirmed_accepted_once_and_handed_to_a_worker(desk: Desk):
    desk.store.tagged_counts["org_a", "google_places"] = (12, 5)
    state = (await desk.ask("GET", f"{GOOGLE}/purge", FAKE_MEMBER)).json()
    assert state == {"tagged_values": 12, "tagged_leads": 5, "last_purge": None}

    assert code(await desk.ask("POST", f"{GOOGLE}/purge", FAKE_ADMIN, json={"confirm": False})) == (422, "validation_failed")
    assert code(await desk.ask("POST", f"{V2}/sources/overture/purge", FAKE_ADMIN, json={"confirm": True})) == (422, "validation_failed")
    assert code(await desk.ask("POST", f"{GOOGLE}/purge", FAKE_MEMBER, json={"confirm": True})) == (403, "forbidden")

    accepted = await desk.ask("POST", f"{GOOGLE}/purge", FAKE_ADMIN, json={"confirm": True})
    assert accepted.status_code == 202
    purge_id = accepted.json()["purge_id"]
    [(queue, task, message)] = desk.wired.sent.messages
    assert (queue, task) == ("sync", "source.purge") == (purge_worker.QUEUE, purge_worker.TASK)
    assert message.model_dump() == {"org_id": "org_a", "source": "google_places", "purge_id": purge_id}
    assert purge_worker.PurgeMessage.model_validate(message.model_dump())  # the worker reads what the API sends

    assert code(await desk.ask("POST", f"{GOOGLE}/purge", FAKE_ADMIN, json={"confirm": True})) == (409, "conflict")
    last = (await desk.ask("GET", f"{GOOGLE}/purge", FAKE_MEMBER)).json()["last_purge"]
    assert (last["id"], last["status"]) == (purge_id, "queued")


async def test_a_purge_needs_neither_the_key_nor_the_source_to_be_available(tmp_path, monkeypatch):
    desk = Desk(tmp_path, monkeypatch, available=False)
    assert (await desk.ask("POST", f"{GOOGLE}/purge", FAKE_ADMIN, json={"confirm": True})).status_code == 202


# A search that names it


async def test_a_search_naming_google_is_refused_until_everything_is_in_place(desk: Desk, monkeypatch):
    monkeypatch.setattr(searches_router, "org_sources", desk.store)
    known = desk.wired.app.state.sources
    named = SearchParams(category="dentist", region="Leeds", sources=["google_places"])
    assert searches_router.customer_sources(known) == {"google_places"}
    searches_router.check_params(named, searches_router.customer_sources(known))  # the name itself is known now

    async def refused(params: SearchParams = named) -> tuple[int, str]:
        with pytest.raises(ApiError) as error:
            await searches_router.check_sources(None, "org_a", params, known)
        return error.value.status, error.value.code

    assert await refused() == (422, "validation_failed")  # not turned on
    await desk.ask("POST", f"{GOOGLE}/acknowledge", json=ACCEPT)
    await desk.store.save(None, "org_a", "google_places", default_enabled=False, enabled=True, acknowledgement_version=None)
    assert await refused() == (403, "source_not_acknowledged")
    await desk.ready()
    assert await refused() == (422, "validation_failed")  # no cap anywhere
    with_budget = SearchParams(**named.model_dump(exclude={"source_budgets"}), source_budgets={"google_places": {"max_calls": 30}})
    await searches_router.check_sources(None, "org_a", with_budget, known)
    await desk.ask("PATCH", GOOGLE, FAKE_ADMIN, json={"settings": {"max_calls_per_search": 30}})
    await searches_router.check_sources(None, "org_a", named, known)
    # Another organisation has none of this.
    with pytest.raises(ApiError):
        await searches_router.check_sources(None, "org_b", named, known)

    # The month's cap, once the organisation sets one.
    class Counted:
        used = 0

        async def month_calls(self, session, org_id, source):
            return self.used

    counted = Counted()
    monkeypatch.setattr(searches_router, "source_usage", counted)
    await desk.ask("PATCH", GOOGLE, FAKE_ADMIN, json={"settings": {"max_calls_per_search": 30, "max_calls_per_month": 100}})
    counted.used = 99
    await searches_router.check_sources(None, "org_a", named, known)
    counted.used = 100
    assert await refused() == (429, "quota_exceeded")
    counted.used = 0

    monkeypatch.setenv(DISABLED_ENV, "google_places")
    assert await refused() == (409, "source_unavailable")


# On Postgres


def _google(record_id: str, name: str, **fields):
    made = record("google_places", record_id, name, data_scope="org", confidence=None, **fields)
    return made.model_copy(update={"release": None})


def _leads(tag: str):
    """Three businesses: one both sources know, one only Google knows, one found only through Google."""
    both = [
        record("overture", f"ov-{tag}-1", f"Smile Dental {tag}", lat=-33.80, lng=151.10, phones=("+61290002222",)),
        _google(f"ChIJ-{tag}-1", f"Smile Dental {tag}", lat=-33.80, lng=151.10, phones=("+61290002222", "+61290003333"),
                websites=(f"https://smile-{tag}.com.au",)),
    ]  # fmt: skip
    only = [_google(f"ChIJ-{tag}-2", f"Hidden Dental {tag}", lat=-33.70, lng=151.00, phones=("+61290005555",))]
    through = _google(f"ChIJ-{tag}-3", f"Health Rooms {tag}", lat=-33.60, lng=150.90, phones=("+61290004444",))
    companion = record("overture", f"ov-{tag}-3", f"Health Rooms {tag}", lat=-33.60, lng=150.90, phones=("+61290004444",),
                       categories=("health_care",))  # fmt: skip
    return [to_lead(lead) for lead in resolve([*both, *only, through], [companion])]


async def _seed(stack: Stack, org_id: str, tag: str) -> tuple[str, str, dict[str, str]]:
    """A finished search of the org holding Google-sourced values under a connection of its own."""
    connection_id, search_id = ids.new_id("conn"), ids.new_id("srch")
    leads = _leads(tag)
    async with stack.owner() as session, session.begin():
        session.add(
            models.Connection(
                id=connection_id, org_id=org_id, provider="google_places", label="Google Places", auth_kind="api_key",
                capabilities=["discover"], external_account_id=f"seed-{tag}", credentials_enc=b"sealed", credentials_key_id="k1",
            )  # fmt: skip
        )
        session.add(
            models.Search(
                id=search_id, org_id=org_id, origin="api", status="done", stage="done", params={}, lead_count=len(leads),
                category_query="dentist", region_query="Sydney", sources=["overture", "google_places"],
            )  # fmt: skip
        )
        await session.flush()
        store = PgLeads(session, org_id, releases={"overture": RELEASE}, connections={"google_places": connection_id})
        lead_ids = dict(zip([lead.name for lead in leads], await store.add(search_id, leads), strict=True))
        # The merge of the first lead's site, which only Google supplied: what was read there is tagged with it.
        mixed = await store.get(search_id, lead_ids[f"Smile Dental {tag}"])
        crawled = Contact(value=f"hello@smile-{tag}.com.au", source="crawl", page=mixed.website, kind="generic", fetched="2026-10-08")
        await store.set_contacts(search_id, mixed.id, phones=mixed.phones, emails=[crawled], crawl_status="ok", site_text=None)
        session.add(
            models.Export(id=ids.new_id("exp"), org_id=org_id, status="done", selection={"search_id": search_id},
                          object_key=f"exports/{org_id}/x/leads.csv", actor_type="user")  # fmt: skip
        )
    return search_id, connection_id, lead_ids


async def _tagged(stack: Stack, org_id: str) -> tuple[int, int]:
    where = "org_id = :org AND (source = 'google_places' OR via_source = 'google_places')"
    contacts = await stack.scalar(f"SELECT count(*) FROM lead_contacts WHERE {where}", org=org_id)
    return contacts, await stack.scalar(f"SELECT count(*) FROM lead_sources WHERE {where}", org=org_id)


async def test_pg_google_values_are_stored_tagged_and_what_was_crawled_from_googles_site_is_tagged_too(stack: Stack):
    search_id, connection_id, lead_ids = await _seed(stack, stack.org_a, "a")
    async with stack.owner() as session:
        contacts = (await session.execute(
            text("SELECT kind, value, source, key_scope, connection_id, via_source FROM lead_contacts WHERE search_id = :s"), {"s": search_id}
        )).all()  # fmt: skip
        sources = (await session.execute(
            text("SELECT source, key_scope, connection_id, via_source FROM lead_sources WHERE search_id = :s"), {"s": search_id}
        )).all()  # fmt: skip

    by_value = {row.value: row for row in contacts}
    assert (by_value["+61290002222"].source, by_value["+61290002222"].connection_id) == ("overture", None)
    only_google = by_value["+61290003333"]
    assert (only_google.source, only_google.key_scope, only_google.connection_id) == ("google_places", "customer", connection_id)
    site = by_value["https://smile-a.com.au"]
    assert (site.kind, site.source, site.connection_id) == ("website", "google_places", connection_id)
    crawled = by_value["hello@smile-a.com.au"]
    assert (crawled.source, crawled.key_scope, crawled.via_source) == ("site_crawl", "platform", "google_places")
    assert sorted((row.source, row.key_scope, row.via_source or "") for row in sources) == [
        ("google_places", "customer", ""), ("google_places", "customer", ""), ("google_places", "customer", ""),
        ("overture", "platform", ""), ("overture", "platform", "google_places"),
    ]  # fmt: skip
    assert all(row.connection_id == connection_id for row in sources if row.source == "google_places")


async def test_pg_a_purge_removes_every_google_value_of_the_org_and_nothing_of_another(stack: Stack, monkeypatch):
    monkeypatch.setenv(DISABLED_ENV, "")
    stack.app.state.sources = known_sources()
    search_a, _, leads_a = await _seed(stack, stack.org_a, "a")
    search_b, _, _ = await _seed(stack, stack.org_b, "b")
    before_b = await _tagged(stack, stack.org_b)
    assert await _tagged(stack, stack.org_a) == before_b == (4, 4)
    admin = headers(stack.settings.secret_bytes, stack.admin)

    async with stack.client() as client:
        counted = (await client.get(f"{GOOGLE}/purge", headers=admin)).json()
        assert (counted["tagged_values"], counted["tagged_leads"], counted["last_purge"]) == (4, 3, None)
        accepted = await client.post(f"{GOOGLE}/purge", headers=admin, json={"confirm": True})
        assert accepted.status_code == 202, accepted.text
        purge_id = accepted.json()["purge_id"]
        assert code(await client.post(f"{GOOGLE}/purge", headers=admin, json={"confirm": True})) == (409, "conflict")

        runtime = purge_worker.PurgeRuntime(sessions=stack.worker, objects=stack.objects)
        assert await purge_worker.run(stack.org_a, "google_places", purge_id, runtime) is True
        assert await purge_worker.run(stack.org_a, "google_places", purge_id, runtime) is False  # a second delivery

        after = (await client.get(f"{GOOGLE}/purge", headers=admin)).json()
        assert (after["tagged_values"], after["tagged_leads"]) == (0, 0)
        assert (after["last_purge"]["status"], after["last_purge"]["deleted_values"]) == ("done", 4)
        # It can be asked for again.
        assert (await client.post(f"{GOOGLE}/purge", headers=admin, json={"confirm": True})).status_code == 202

    assert await _tagged(stack, stack.org_a) == (0, 0)
    assert await _tagged(stack, stack.org_b) == before_b
    # The business an open source also describes stays, without what only Google gave it.
    kept = await stack.scalar("SELECT count(*) FROM leads WHERE search_id = :s", s=search_a)
    assert kept == 1 and await stack.scalar("SELECT count(*) FROM leads WHERE search_id = :s", s=search_b) == 3
    async with stack.owner() as session:
        lead = (await session.execute(
            text("SELECT name, website, domain, crawl_status, has_website, has_phone, has_email, core_source FROM leads WHERE id = :id"),
            {"id": leads_a["Smile Dental a"]},
        )).one()  # fmt: skip
        left = (await session.execute(
            text("SELECT kind, value, source FROM lead_contacts WHERE lead_id = :id"), {"id": leads_a["Smile Dental a"]}
        )).all()  # fmt: skip
    assert (lead.name, lead.website, lead.domain, lead.crawl_status, lead.core_source) == ("Smile Dental a", None, None, None, "overture")
    assert (lead.has_website, lead.has_phone, lead.has_email) == (False, True, False)
    assert [(row.kind, row.value, row.source) for row in left] == [("phone", "+61290002222", "overture")]
    assert await stack.scalar("SELECT lead_count FROM searches WHERE id = :s", s=search_a) == 1
    assert await stack.scalar("SELECT status FROM exports WHERE org_id = :o", o=stack.org_a) == "expired"
    assert await stack.scalar("SELECT status FROM exports WHERE org_id = :o", o=stack.org_b) == "done"
    purged = await stack.scalar("SELECT count(*) FROM audit_log WHERE org_id = :o AND action = 'source.purged'", o=stack.org_a)
    assert purged == 1


async def test_pg_the_acknowledgement_and_the_key_are_rows_of_one_org(stack: Stack, monkeypatch):
    monkeypatch.setenv(DISABLED_ENV, "")
    google = FakeGoogle(grid(3, LEEDS))
    stack.app.state.sources = known_sources()
    stack.app.state.source_http = google.client()
    owner = Principal(kind="user", org_id=stack.org_a, user_id=stack.admin.user_id, role="owner", session_id="sess_o")
    stack.app.state.resources.authenticator.cookies["cookie-owner"] = owner
    as_owner, as_admin = headers(stack.settings.secret_bytes, owner), headers(stack.settings.secret_bytes, stack.admin)

    async with stack.client() as client:
        assert code(await client.post(f"{GOOGLE}/acknowledge", headers=as_admin, json=ACCEPT)) == (403, "owner_required")
        accepted = await client.post(f"{GOOGLE}/acknowledge", headers=as_owner, json=ACCEPT)
        assert accepted.status_code == 200, accepted.text
        saved = await client.put(f"{GOOGLE}/credentials", headers=as_admin, json={"credentials": {"api_key": KEY}})
        assert saved.status_code == 200 and KEY not in saved.text, saved.text
        capped = await client.patch(GOOGLE, headers=as_admin, json={"settings": {"max_calls_per_search": 25}})
        assert capped.json()["settings"] == {"max_calls_per_search": 25}
        assert (await client.post(f"{GOOGLE}/test", headers=as_admin)).json()["ok"] is True
        # Organisation B is told nothing of it.
        theirs = (await client.get(GOOGLE, headers={"Authorization": "Bearer pk_live_b_rw"})).json()
        assert (theirs["enabled"], theirs["connection"], theirs["acknowledgement"]["current"]) == (False, None, False)

    async with stack.owner() as session:
        row = (await session.execute(
            text("SELECT * FROM org_sources WHERE org_id = :o AND source = 'google_places'"), {"o": stack.org_a}
        )).one()  # fmt: skip
        held = (await session.execute(text("SELECT * FROM connections WHERE id = :c"), {"c": row.connection_id})).one()
        audited = (await session.execute(
            text("SELECT action FROM audit_log WHERE org_id = :o AND target_id = 'google_places' ORDER BY id"), {"o": stack.org_a}
        )).scalars().all()  # fmt: skip
    assert (row.enabled, row.acknowledged_by, row.acknowledgement_version) == (True, stack.admin.user_id, VERSION)
    assert row.acknowledged_at is not None and row.acknowledged_ip is not None
    assert (held.provider, held.status, held.credentials_hint, held.auth_kind) == ("google_places", "active", KEY[-4:], "api_key")
    assert KEY.encode() not in bytes(held.credentials_enc) and open_key(stack.settings.key_ring(), held) == KEY
    assert audited == ["source.acknowledged", "source.key_saved", "source.updated"]
    assert await stack.scalar("SELECT count(*) FROM org_sources WHERE org_id = :o", o=stack.org_b) == 0

    async with stack.client() as client:
        assert (await client.delete(f"{GOOGLE}/credentials", headers=as_admin)).status_code == 204
    gone = await stack.scalar("SELECT status FROM connections WHERE id = :c", c=row.connection_id)
    assert gone == "disconnected"
    assert await stack.scalar("SELECT credentials_enc FROM connections WHERE id = :c", c=row.connection_id) is None
    assert await stack.scalar("SELECT enabled FROM org_sources WHERE org_id = :o AND source = 'google_places'", o=stack.org_a) is False
    assert datetime.now(UTC) > row.acknowledged_at
