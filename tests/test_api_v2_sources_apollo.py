"""Apollo on the source endpoints: a source with no key of its own, which runs on the
organisation's Apollo connection under Integrations. In-memory `org_sources`; no network."""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from test_api_v2_sources import FAKE_ADMIN, OWNER, V2, Desk, code

from prospektor.sources.live.apollo import ApolloConnector

pytestmark = pytest.mark.asyncio

APOLLO = f"{V2}/sources/apollo"
CAPS = {"settings": {"max_calls_per_search": 200, "max_calls_per_month": 2000}}


def connection(connection_id: str, org_id: str = "org_a", provider: str = "apollo", status: str = "active"):
    return SimpleNamespace(
        id=connection_id, org_id=org_id, provider=provider, status=status, credentials_hint=None,
        updated_at=datetime.now(UTC), created_by="usr_o", last_error_code=None,
    )  # fmt: skip


@pytest.fixture
def desk(tmp_path, monkeypatch) -> Desk:
    made = Desk(tmp_path, monkeypatch)
    made.wired.app.state.sources.register(ApolloConnector())
    for held in (
        connection("conn_apollo"),
        connection("conn_other_org", org_id="org_b"),
        connection("conn_hubspot", provider="hubspot"),
        connection("conn_stale", status="needs_reauth"),
    ):
        made.store.held[held.id] = held
    return made


async def test_apollo_is_listed_available_off_without_a_statement_and_without_a_key_field(desk: Desk):
    listed = (await desk.ask("GET", f"{V2}/sources")).json()["data"]
    apollo = next(source for source in listed if source["name"] == "apollo")
    assert (apollo["available"], apollo["enabled"], apollo["default_enabled"]) == (True, False, False)
    assert (apollo["kind"], apollo["capabilities"], apollo["credential_scope"]) == ("live", ["enrich_place"], "org")
    assert apollo["credential_fields"] == [] and apollo["connection"] is None
    assert apollo["acknowledgement"]["required"] is False and apollo["status"] == "unconfigured"
    assert apollo["licence"]["resale"] == "org_only" and "own use" in apollo["description"]


async def test_it_takes_no_key_of_its_own(desk: Desk):
    refused = await desk.ask("PUT", f"{APOLLO}/credentials", FAKE_ADMIN, json={"credentials": {"api_key": "a-key"}})
    assert code(refused) == (409, "conflict") and "connection_id" in refused.text
    assert desk.google.requests == []
    assert code(await desk.ask("POST", f"{APOLLO}/test", FAKE_ADMIN)) == (409, "conflict")


async def test_it_cannot_be_turned_on_before_it_points_at_a_connection(desk: Desk):
    assert code(await desk.ask("PATCH", APOLLO, FAKE_ADMIN, json={"enabled": True})) == (409, "conflict")


@pytest.mark.parametrize("connection_id", ["conn_other_org", "conn_hubspot", "conn_stale", "conn_missing"])
async def test_only_an_active_apollo_connection_of_this_organisation_is_accepted(desk: Desk, connection_id):
    refused = await desk.ask("PATCH", APOLLO, FAKE_ADMIN, json={"connection_id": connection_id, "enabled": True})
    assert code(refused) == (422, "validation_failed")
    assert ("org_a", "apollo") not in desk.store.rows


async def test_an_admin_points_it_at_the_orgs_apollo_connection_sets_caps_and_turns_it_on(desk: Desk):
    saved = await desk.ask("PATCH", APOLLO, FAKE_ADMIN, json={"connection_id": "conn_apollo", "enabled": True} | CAPS)
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert (body["enabled"], body["status"], body["connection"]["id"]) == (True, "ok", "conn_apollo")
    assert body["settings"] == CAPS["settings"]
    # No credential is copied: the source's row names the integration's connection.
    row = desk.store.rows[("org_a", "apollo")]
    assert row.connection_id == "conn_apollo" and not hasattr(row, "credentials_enc")


async def test_a_member_cannot_change_it(desk: Desk):
    from test_api_v2_sources import FAKE_MEMBER

    refused = await desk.ask("PATCH", APOLLO, FAKE_MEMBER, json={"connection_id": "conn_apollo"})
    assert refused.status_code == 403


async def test_letting_go_of_the_connection_turns_it_off_and_disconnects_nothing(desk: Desk):
    await desk.ask("PATCH", APOLLO, FAKE_ADMIN, json={"connection_id": "conn_apollo", "enabled": True} | CAPS)
    assert (await desk.ask("DELETE", f"{APOLLO}/credentials", FAKE_ADMIN)).status_code == 204
    row = desk.store.rows[("org_a", "apollo")]
    assert (row.connection_id, row.enabled) == (None, False)
    # The integration keeps its connection: a push still works.
    assert desk.store.held["conn_apollo"].status == "active"


async def test_it_can_be_purged_like_any_source_on_the_organisations_own_credential(desk: Desk):
    counted = await desk.ask("GET", f"{APOLLO}/purge", OWNER)
    assert counted.status_code == 200 and counted.json()["tagged_values"] == 0
    accepted = await desk.ask("POST", f"{APOLLO}/purge", FAKE_ADMIN, json={"confirm": True})
    assert accepted.status_code == 202, accepted.text
