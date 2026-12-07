"""Google Places on the deployment's own key: used for an organisation that stored none, and never in
place of one it did. Google itself is never called."""

import asyncio
from types import SimpleNamespace

import httpx
import pytest

from prospektor.core.keys import deployment_key
from prospektor.sources.enablement import OrgSourceState, has_key, refusal
from prospektor.sources.live.google_places import ACKNOWLEDGEMENT, GooglePlacesConnector
from prospektor.workers import discover

SPEC = GooglePlacesConnector.spec
# Enabled and acknowledged, with a cap: everything but a key of its own.
NO_KEY = OrgSourceState(enabled=True, acknowledgement_version=ACKNOWLEDGEMENT, settings={"max_calls_per_search": 10})
OWN_KEY = OrgSourceState(
    enabled=True, acknowledgement_version=ACKNOWLEDGEMENT, settings={"max_calls_per_search": 10},
    connection_id="conn_1", connection_status="active",
)  # fmt: skip


@pytest.fixture(autouse=True)
def no_google_keys(monkeypatch):
    for name in ("PROSPEKTOR_GOOGLE_PLACES_API_KEY", "GOOGLE_PLACES_API_KEY", "GOOGLE_MAPS_API_KEY"):
        monkeypatch.delenv(name, raising=False)


@pytest.mark.parametrize("name", ["PROSPEKTOR_GOOGLE_PLACES_API_KEY", "GOOGLE_PLACES_API_KEY", "GOOGLE_MAPS_API_KEY"])
def test_each_of_the_three_names_holds_the_deployment_key(monkeypatch, name):
    assert deployment_key(SPEC.credential) is None
    monkeypatch.setenv(name, "env-key")
    assert deployment_key(SPEC.credential) == "env-key"


def test_the_prefixed_name_wins_over_the_others(monkeypatch):
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "maps")
    monkeypatch.setenv("PROSPEKTOR_GOOGLE_PLACES_API_KEY", "prefixed")
    assert deployment_key(SPEC.credential) == "prefixed"


def test_without_its_own_key_an_org_may_use_the_deployment_key_and_every_other_rule_still_holds(monkeypatch):
    assert refusal(SPEC, NO_KEY, available=True, named=True) == "no_connection"
    monkeypatch.setenv("PROSPEKTOR_GOOGLE_PLACES_API_KEY", "env-key")
    assert refusal(SPEC, NO_KEY, available=True, named=True) is None
    # The terms statement, the cap and the platform switch apply to the deployment's key too.
    assert refusal(SPEC, OrgSourceState(enabled=True, settings=NO_KEY.settings), available=True, named=True) == (
        "not_acknowledged"
    )
    assert refusal(SPEC, NO_KEY.__class__(enabled=True, acknowledgement_version=ACKNOWLEDGEMENT), available=True,
                   named=True) == "no_cap"  # fmt: skip
    assert refusal(SPEC, NO_KEY, available=False, named=True) == "unavailable"


def _ctx():
    return SimpleNamespace(session=None, org_id="org_1", runtime=SimpleNamespace(key_ring=lambda: "ring"))


def test_the_worker_takes_the_org_s_own_key_over_the_deployment_s(monkeypatch):
    monkeypatch.setenv("PROSPEKTOR_GOOGLE_PLACES_API_KEY", "env-key")

    async def connection(session, org_id, connection_id):
        assert (org_id, connection_id) == ("org_1", "conn_1")
        return "sealed"

    monkeypatch.setattr(discover.org_sources, "connection", connection)
    monkeypatch.setattr(discover, "open_key", lambda ring, held: f"org-key({held})")
    connector = GooglePlacesConnector()
    assert asyncio.run(discover._credential(_ctx(), connector, OWN_KEY)) == "org-key(sealed)"
    assert asyncio.run(discover._credential(_ctx(), connector, NO_KEY)) == "env-key"


def test_the_deployment_key_travels_in_google_s_key_header(monkeypatch):
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "env-key")
    sent: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json={"places": [{"id": "p1", "name": "places/p1"}]})

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as http:
            await GooglePlacesConnector().check(deployment_key(SPEC.credential), http)

    asyncio.run(go())
    assert sent[0].headers["X-Goog-Api-Key"] == "env-key" and "env-key" not in str(sent[0].url)


def test_an_org_may_turn_the_source_on_with_only_the_deployment_key(monkeypatch):
    assert not has_key(SPEC, NO_KEY)
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "env-key")
    assert has_key(SPEC, NO_KEY)
    assert has_key(SPEC, OWN_KEY)
