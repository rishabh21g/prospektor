"""HubSpot against recorded shapes of its API: no network."""

import base64
import hashlib
import hmac
import json
import time
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from prospektor.integrations import mapping, registry
from prospektor.integrations.provider import (
    Capability,
    Credentials,
    Ctx,
    LinkPair,
    OutRecord,
    ProviderError,
    Pushed,
    WebhookRejected,
)
from prospektor.integrations.providers.hubspot import API, HubSpot

SECRET = "shh"
URL = "https://app.example/api/v2/webhooks/hubspot"


class Vendor:
    """HubSpot's side: answers by path, and remembers what it was sent."""

    def __init__(self, answers: dict[str, httpx.Response | list[httpx.Response]]):
        self.answers = answers
        self.seen: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        answer = self.answers[request.url.path]
        return answer.pop(0) if isinstance(answer, list) else answer

    def sent(self, index: int = -1) -> dict:
        return json.loads(self.seen[index].content)


def setup(answers) -> tuple[HubSpot, Vendor, Ctx]:
    vendor = Vendor(answers)
    transport = httpx.MockTransport(vendor)
    return HubSpot("cid", SECRET, transport), vendor, Ctx(http=httpx.AsyncClient(base_url=API, transport=transport), account_id="42")


def ok(body, status: int = 200) -> httpx.Response:
    return httpx.Response(status, json=body)


@pytest.mark.asyncio
async def test_connecting_exchanges_the_code_and_reads_which_account_it_is():
    hubspot, vendor, _ = setup(
        {
            "/oauth/v3/token": ok({"access_token": "at", "refresh_token": "rt", "expires_in": 1800}),
            "/oauth/v1/access-tokens/at": ok({"hub_id": 42, "hub_domain": "acme.com", "scopes": ["crm.objects.companies.write"]}),
        }
    )

    creds = await hubspot.exchange_code("code", "https://app.example/cb")
    account = await hubspot.validate(creds)

    form = parse_qs(vendor.seen[0].content.decode())
    assert form["grant_type"] == ["authorization_code"] and form["client_secret"] == [SECRET]
    assert (creds.access_token, creds.refresh_token, account.id, account.name) == ("at", "rt", "42", "acme.com")
    assert "expires_at" not in creds.sealed()


@pytest.mark.asyncio
async def test_a_refresh_keeps_the_refresh_token_and_a_refused_one_means_reconnect():
    hubspot, _, _ = setup({"/oauth/v3/token": [ok({"access_token": "at2", "expires_in": 1800}), ok({"message": "invalid_grant"}, 400)]})

    assert (await hubspot.refresh(Credentials(refresh_token="rt"))).refresh_token == "rt"
    with pytest.raises(ProviderError) as refused:
        await hubspot.refresh(Credentials(refresh_token="rt"))
    assert refused.value.code == "auth_expired"


def test_the_authorize_link_carries_the_state_and_the_optional_scope():
    query = parse_qs(urlparse(HubSpot("cid", SECRET).authorize_url("st", "https://app.example/cb")).query)

    assert query["state"] == ["st"] and query["client_id"] == ["cid"]
    assert "crm.schemas.companies.write" in query["scope"][0] and query["optional_scope"] == ["communication_preferences.read"]


def test_the_default_mapping_is_valid_and_keys_companies_on_prospektor_id():
    rules = HubSpot("cid", SECRET).default_mapping()

    mapping.check(rules)
    assert sum(rule.object_kind == "company" for rule in rules) == 32
    assert sum(rule.object_kind == "contact" for rule in rules) == 16
    standard = [rule for rule in rules if not rule.create_in_target and rule.target_field != "email"]
    assert standard and all(rule.write_policy == "first_push_only" for rule in standard)


@pytest.mark.asyncio
async def test_prepare_creates_our_properties_once_and_the_company_key_as_unique():
    path = "/crm/v3/properties/companies"
    hubspot, vendor, ctx = setup({f"{path}/groups": ok({}, 201), path: [ok({}, 201), ok({"message": "exists"}, 409)]})
    rules = [rule for rule in hubspot.default_mapping() if rule.target_field in ("prospektor_id", "prospektor_category", "name")]

    await hubspot.prepare(ctx, [rule for rule in rules if rule.object_kind == "company"])

    created = [json.loads(request.content) for request in vendor.seen if request.url.path == path]
    assert [body["name"] for body in created] == ["prospektor_id", "prospektor_category"]
    assert created[0]["hasUniqueValue"] is True and "hasUniqueValue" not in created[1]
    assert created[0]["groupName"] == "prospektor"


@pytest.mark.asyncio
async def test_companies_are_upserted_on_prospektor_id_and_answers_matched_by_key():
    upsert = "/crm/v3/objects/companies/batch/upsert"
    hubspot, vendor, ctx = setup(
        {
            upsert: ok(
                {"results": [{"id": "902", "new": False, "properties": {"prospektor_id": "k2"}},
                             {"id": "901", "new": True, "properties": {"prospektor_id": "k1"}}]}
            )
        }
    )  # fmt: skip
    records = [OutRecord(record_key="k1", payload={"prospektor_id": "k1", "name": "A"}), OutRecord(record_key="k2", payload={"prospektor_id": "k2"})]

    results = await hubspot.push(ctx, "company", records)

    assert vendor.sent()["inputs"][0] == {"id": "k1", "idProperty": "prospektor_id", "properties": {"prospektor_id": "k1", "name": "A"}}
    assert [(result.status, result.external_id) for result in results] == [("created", "901"), ("updated", "902")]
    assert results[0].external_url == "https://app.hubspot.com/contacts/42/company/901"


@pytest.mark.asyncio
async def test_a_contact_the_customer_already_had_gets_only_our_fields():
    hubspot, vendor, ctx = setup(
        {
            "/crm/v3/objects/contacts/batch/read": ok({"results": [{"id": "7", "properties": {"email": "info@a.com", "prospektor_id": None}}]}),
            "/crm/v3/objects/contacts/batch/upsert": ok(
                {"results": [{"id": "7", "new": False, "properties": {"email": "info@a.com"}}, {"id": "8", "new": True, "properties": {"email": "jo@b.com"}}]}
            ),
        }
    )
    full, own = {"email": "x", "company": "A", "prospektor_score": 80}, {"email": "x", "prospektor_score": 80}
    records = [
        OutRecord(record_key="k1", object_key="info@a.com", payload=full, own_payload=own),
        OutRecord(record_key="k2", object_key="jo@b.com", payload=full, own_payload=own),
    ]

    results = await hubspot.push(ctx, "contact", records)

    sent = vendor.sent()["inputs"]
    assert (sent[0]["properties"], sent[1]["properties"]) == (own, full)
    assert [result.status for result in results] == ["updated", "created"]


@pytest.mark.asyncio
async def test_one_refused_record_in_a_multi_status_answer_fails_alone():
    hubspot, _, ctx = setup(
        {
            "/crm/v3/objects/companies/batch/upsert": ok(
                {
                    "results": [{"id": "901", "new": True, "properties": {"prospektor_id": "k1"}}],
                    "errors": [{"category": "VALIDATION_ERROR", "message": "bad value", "context": {"ids": ["k2"]}}],
                },
                207,
            )
        }
    )

    results = await hubspot.push(ctx, "company", [OutRecord(record_key="k1", payload={}), OutRecord(record_key="k2", payload={})])

    assert [(result.status, result.error_code) for result in results] == [("created", None), ("failed", "invalid_value")]
    assert results[1].retryable is False


@pytest.mark.parametrize(
    ("status", "headers", "code", "bisectable"),
    [(400, {}, "invalid_value", True), (401, {}, "auth_expired", False), (403, {}, "missing_scope", False),
     (429, {"Retry-After": "7"}, "rate_limited", False), (503, {}, "target_error", False)],
)  # fmt: skip
@pytest.mark.asyncio
async def test_a_failed_batch_is_reported_in_the_shared_vocabulary(status, headers, code, bisectable):
    hubspot, _, ctx = setup({"/crm/v3/objects/companies/batch/upsert": httpx.Response(status, json={"message": "no"}, headers=headers)})

    with pytest.raises(ProviderError) as failed:
        await hubspot.push(ctx, "company", [OutRecord(record_key="k1", payload={}), OutRecord(record_key="k2", payload={})])

    assert (failed.value.code, failed.value.bisectable) == (code, bisectable)
    assert failed.value.retry_after == (7.0 if status == 429 else None)


@pytest.mark.asyncio
async def test_contacts_are_linked_to_their_companies_in_one_request():
    path = "/crm/associations/2026-09/contact/company/batch/associate/default"
    hubspot, vendor, ctx = setup({path: ok({"results": []}, 201)})

    results = await hubspot.link(ctx, [LinkPair(contact_id="7", company_id="901"), LinkPair(contact_id="8", company_id="902")])

    assert vendor.sent()["inputs"][0] == {"from": {"id": "7"}, "to": {"id": "901"}}
    assert [result.status for result in results] == ["created", "created"]


def events(now_ms: int) -> bytes:
    return json.dumps(
        [
            {"eventId": 1, "portalId": 42, "subscriptionType": "contact.privacyDeletion", "objectId": 7, "occurredAt": now_ms},
            {"eventId": 2, "portalId": 42, "subscriptionType": "company.merge", "objectId": 901, "primaryObjectId": 902, "occurredAt": now_ms},
            {"eventId": 3, "portalId": 42, "subscriptionType": "contact.creation", "objectId": 9, "occurredAt": now_ms},
            {"eventId": 4, "portalId": 42, "subscriptionType": "contact.deletion", "objectId": 5, "occurredAt": now_ms - 25 * 3_600_000},
        ]
    ).encode()


def v3(body: bytes, stamp: str, secret: str = SECRET) -> dict[str, str]:
    signed = b"POST" + URL.encode() + body + stamp.encode()
    signature = base64.b64encode(hmac.new(secret.encode(), signed, hashlib.sha256).digest()).decode()
    return {"X-HubSpot-Signature-v3": signature, "X-HubSpot-Request-Timestamp": stamp}


def test_a_signed_webhook_gives_the_events_we_act_on_and_drops_the_rest():
    now = int(time.time() * 1000)
    body = events(now)

    got = HubSpot("cid", SECRET).verify_webhook(v3(body, str(now)), body, URL)

    assert [(event.event_id, event.kind, event.object_kind, event.external_id, event.merged_into) for event in got] == [
        ("1", "privacy_deletion", "contact", "7", None),
        ("2", "merge", "company", "901", "902"),
    ]
    assert got[0].account_id == "42"


def test_a_wrong_secret_a_stale_timestamp_and_an_unsigned_body_are_refused():
    now = int(time.time() * 1000)
    body = events(now)
    hubspot = HubSpot("cid", SECRET)

    for headers in (v3(body, str(now), "other"), v3(body, str(now - 6 * 60_000)), {}, {"X-HubSpot-Signature": "0" * 64}):
        with pytest.raises(WebhookRejected):
            hubspot.verify_webhook(headers, body, URL)


def test_the_older_signature_is_accepted_when_it_is_the_only_one():
    body = events(int(time.time() * 1000))
    signature = hashlib.sha256(SECRET.encode() + body).hexdigest()

    assert len(HubSpot("cid", SECRET).verify_webhook({"x-hubspot-signature": signature}, body, URL)) == 2


STATUSES = "/communication-preferences/v4/statuses/"


def statuses(*each: str) -> httpx.Response:
    """HubSpot's answer for one address: a status per email subscription type of the account."""
    return ok({"status": "SUCCESS", "results": [{"channel": "EMAIL", "subscriptionId": 33 + n, "status": status} for n, status in enumerate(each)]})


@pytest.mark.asyncio
async def test_the_poll_reads_each_contacts_email_status_and_reports_who_opted_out():
    hubspot, vendor, ctx = setup(
        {
            f"{STATUSES}info@a.com.au": statuses("SUBSCRIBED", "UNSUBSCRIBED"),
            f"{STATUSES}info@b.com.au": statuses("SUBSCRIBED", "NOT_SPECIFIED"),
            f"{STATUSES}o'brien+x@c.com.au": httpx.Response(404, json={"message": "no such subscriber"}),
        }
    )
    asked = [Pushed(external_id="11", object_key="info@a.com.au"), Pushed(external_id="12", object_key="info@b.com.au"), Pushed(external_id="13", object_key="o'brien+x@c.com.au")]

    got = await hubspot.pull_events(ctx, asked)

    assert [(event.kind, event.object_kind, event.external_id, event.account_id) for event in got] == [("unsubscribe", "contact", "11", "42")]
    assert len(vendor.seen) == 3 and all(request.url.params["channel"] == "EMAIL" for request in vendor.seen)
    # One address is one path segment, whatever characters it holds.
    assert b"o%27brien%2Bx%40c.com.au" in vendor.seen[2].url.raw_path
    assert Capability.PULL in hubspot.capabilities and hubspot.auth.pull_scopes == ("communication_preferences.read",)


@pytest.mark.asyncio
@pytest.mark.parametrize(("status", "headers", "code"), [(403, {}, "missing_scope"), (429, {"Retry-After": "7"}, "rate_limited"), (401, {}, "auth_expired")])
async def test_a_poll_the_account_refuses_fails_as_a_whole_in_the_shared_vocabulary(status, headers, code):
    hubspot, _, ctx = setup({f"{STATUSES}info@a.com.au": httpx.Response(status, headers=headers, json={"message": "no"})})

    with pytest.raises(ProviderError) as refused:
        await hubspot.pull_events(ctx, [Pushed(external_id="11", object_key="info@a.com.au")])

    assert refused.value.code == code and refused.value.retry_after == (7.0 if status == 429 else None)


@pytest.mark.asyncio
async def test_the_live_field_list_carries_an_enumerations_values():
    fields = [
        {"name": "industry", "label": "Industry", "type": "enumeration", "hubspotDefined": True, "options": [{"label": "Dental", "value": "DENTAL"}]},
        {"name": "prospektor_id", "label": "Prospektor ID", "type": "string"},
        {"name": "createdate", "label": "Created", "type": "datetime", "hubspotDefined": True, "modificationMetadata": {"readOnlyValue": True}},
    ]
    hubspot, _, ctx = setup({"/crm/v3/properties/companies": ok({"results": fields})})

    got = await hubspot.describe_fields(ctx, "company")

    assert [(field.name, field.type, field.custom, field.read_only, field.options) for field in got] == [
        ("industry", "enumeration", False, False, ("DENTAL",)),
        ("prospektor_id", "string", True, False, None),
        ("createdate", "datetime", False, True, None),
    ]


def test_the_scheduler_learns_which_providers_are_polled_without_their_app_credentials():
    assert registry.pull_scopes({}) == {"hubspot": ("communication_preferences.read",)}
    assert registry.pull_scopes({"PROSPEKTOR_SOURCES_DISABLED": "hubspot"}) == {}


def test_hubspot_is_offered_only_when_its_app_is_configured():
    configured = {"PROSPEKTOR_HUBSPOT_CLIENT_ID": "cid", "PROSPEKTOR_HUBSPOT_CLIENT_SECRET": SECRET}

    # Clay and the webhook need no app: they are offered either way.
    assert list(registry.providers(configured)) == ["hubspot", "clay", "webhook"]
    assert "hubspot" not in registry.providers({})
    assert "hubspot" not in registry.providers(configured | {"PROSPEKTOR_SOURCES_DISABLED": "prospeo, hubspot"})
