"""The generic webhook push target against `httpx.MockTransport`: no network, no DNS."""

import hashlib
import hmac
import json
from datetime import UTC, datetime

import httpx
import pytest

from prospektor.core.models import Contact, Lead
from prospektor.integrations import mapping, registry
from prospektor.integrations.objects import to_records
from prospektor.integrations.provider import Capability, Credentials, Ctx, OutRecord, ProviderError
from prospektor.integrations.providers import webhook
from prospektor.integrations.providers.webhook import Webhook

pytestmark = pytest.mark.asyncio
URL = "https://hooks.zapier.com/hooks/catch/123/abc/"
PUBLIC = "93.184.216.34"
NOW = 1_765_000_000.0


class Receiver:
    def __init__(self, *answers: httpx.Response | Exception):
        self.answers = list(answers)
        self.seen: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        answer = self.answers.pop(0) if self.answers else httpx.Response(200, json={"status": "success"})
        if isinstance(answer, Exception):
            raise answer
        return answer


def setup(*answers, addresses=None, **secret):
    receiver, waits = Receiver(*answers), []
    known = {"hooks.zapier.com": [PUBLIC]} | (addresses or {})

    async def resolve(host: str, port: int) -> list[str]:
        if host not in known:
            raise OSError("no such host")
        return known[host]

    async def sleep(seconds: float) -> None:
        waits.append(seconds)

    provider = Webhook(transport=httpx.MockTransport(receiver), resolve=resolve, sleep=sleep, clock=lambda: NOW)
    creds = Credentials(webhook_url=URL, **secret)
    return provider, receiver, Ctx(http=provider.client(creds), settings=dict(provider.default_settings)), waits


def record(key="pk-1", **payload) -> OutRecord:
    return OutRecord(record_key=key, payload={"id": key, "name": "Smile Dental"} | payload)


async def test_it_is_registered_beside_clay_and_the_switch_takes_it_out():
    assert isinstance(registry.providers({})["webhook"], Webhook)
    assert "webhook" not in registry.providers({"PROSPEKTOR_SOURCES_DISABLED": "webhook"})
    assert Webhook.capabilities == {Capability.PUSH}


async def test_a_signed_post_carries_the_schema_timestamp_signature_and_idempotency_key():
    provider, receiver, ctx, _ = setup(auth_token="whsec_test")

    [result] = await provider.push(ctx, "row", [record()])

    assert result.status == "created"
    [request] = receiver.seen
    body = request.content
    assert json.loads(body) == {"schema": "prospektor.lead.v1", "id": "pk-1", "name": "Smile Dental"}
    timestamp = request.headers["X-Prospektor-Timestamp"]
    expected = hmac.new(b"whsec_test", timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()
    assert timestamp == str(int(NOW)) and request.headers["X-Prospektor-Signature"] == f"sha256={expected}"
    assert request.headers["Idempotency-Key"] == hashlib.sha256(body).hexdigest()[:40]
    assert request.headers["Content-Type"] == "application/json" and "whsec_test" not in str(request.headers)


async def test_without_a_secret_nothing_is_signed():
    provider, receiver, ctx, _ = setup()
    await provider.push(ctx, "row", [record()])
    assert "X-Prospektor-Signature" not in receiver.seen[0].headers and "Idempotency-Key" in receiver.seen[0].headers


async def test_a_header_name_sends_the_token_too_for_receivers_that_check_one():
    provider, receiver, ctx, _ = setup(auth_header="X-N8N-Auth", auth_token="tok")
    await provider.push(ctx, "row", [record()])
    assert receiver.seen[0].headers["X-N8N-Auth"] == "tok" and "X-Prospektor-Signature" in receiver.seen[0].headers


async def test_5xx_and_429_are_tried_again_with_backoff_and_the_same_idempotency_key():
    provider, receiver, ctx, waits = setup(
        httpx.Response(503), httpx.Response(429, headers={"Retry-After": "7"}), httpx.Response(200)
    )
    [result] = await provider.push(ctx, "row", [record()])
    assert result.status == "created" and len(receiver.seen) == 3
    assert waits[1:] == [1.0, 7.0]  # the first wait is the pace
    assert len({request.headers["Idempotency-Key"] for request in receiver.seen}) == 1


@pytest.mark.parametrize("said", ["nan", "-5", "Wed, 21 Oct 2026 07:28:00 GMT"])
async def test_a_retry_after_that_is_no_usable_number_falls_back_to_the_backoff(said):
    provider, receiver, ctx, waits = setup(httpx.Response(429, headers={"Retry-After": said}), httpx.Response(200))
    [result] = await provider.push(ctx, "row", [record()])
    assert result.status == "created" and len(receiver.seen) == 2
    assert waits[1] == 1.0


async def test_the_run_s_own_retry_of_a_lead_keeps_its_idempotency_key():
    # The run rebuilds the payload when it tries a batch again, with a new `synced_at`.
    provider, receiver, ctx, _ = setup()
    first = record(synced_at="2026-12-07T10:00:00+00:00")
    again = record(synced_at="2026-12-07T10:05:00+00:00")
    changed = record(synced_at="2026-12-07T10:05:00+00:00", name="Smile Dental Clinic")
    await provider.push(ctx, "row", [first, again, changed])
    keys = [request.headers["Idempotency-Key"] for request in receiver.seen]
    assert keys[0] == keys[1] and keys[2] != keys[0]


async def test_a_delivery_that_keeps_failing_is_handed_back_to_the_run():
    provider, _, ctx, _ = setup(httpx.Response(500), httpx.Response(502), httpx.Response(503))
    with pytest.raises(ProviderError) as raised:
        await provider.push(ctx, "row", [record()])
    assert raised.value.code == "target_error"
    provider, _, ctx, _ = setup(httpx.ConnectError("down"), httpx.ConnectError("down"), httpx.ConnectError("down"))
    with pytest.raises(ProviderError) as raised:
        await provider.push(ctx, "row", [record()])
    assert raised.value.code == "network" and raised.value.unsent


async def test_a_gone_webhook_is_an_expired_connection_and_a_400_fails_the_one_lead():
    provider, _, ctx, _ = setup(httpx.Response(410))
    with pytest.raises(ProviderError) as raised:
        await provider.push(ctx, "row", [record()])
    assert raised.value.code == "auth_expired"
    provider, receiver, ctx, _ = setup(httpx.Response(400, text="bad"))
    [result] = await provider.push(ctx, "row", [record()])
    assert (result.status, result.retryable, len(receiver.seen)) == ("failed", False, 1)


@pytest.mark.parametrize(
    "url", ["http://hooks.zapier.com/x", "https://user:pw@hooks.zapier.com/x", "https://hooks.zapier.com:8443/x", "not a url"]
)
async def test_a_url_that_is_not_a_plain_https_address_is_refused(url):
    provider, receiver, _, _ = setup()
    with pytest.raises(ProviderError):
        await provider.validate(Credentials(webhook_url=url))
    assert receiver.seen == []


@pytest.mark.parametrize("secret", [{"auth_header": "X-Äuth", "auth_token": "tok"}, {"auth_header": "X-Auth", "auth_token": "tokén"}])
async def test_a_header_httpx_cannot_send_is_refused_when_pasted(secret):
    provider, receiver, _, _ = setup()
    with pytest.raises(ProviderError) as raised:
        await provider.validate(Credentials(webhook_url=URL, **secret))
    assert raised.value.code == "invalid_value" and receiver.seen == []


async def test_a_signing_secret_without_a_header_may_be_any_printable_text():
    provider, receiver, ctx, _ = setup(auth_token="sécret")
    await provider.validate(Credentials(webhook_url=URL, auth_token="sécret"))
    [result] = await provider.push(ctx, "row", [record()])
    assert result.status == "created" and "X-Prospektor-Signature" in receiver.seen[0].headers


async def test_a_url_that_leads_to_a_private_address_is_refused_and_never_posted_to():
    provider, receiver, _, _ = setup(addresses={"internal.example.com": ["10.0.0.5"]})
    with pytest.raises(ProviderError):
        await provider.validate(Credentials(webhook_url="https://internal.example.com/hook"))
    http = provider.client(Credentials(webhook_url="https://internal.example.com/hook"))
    with pytest.raises(ProviderError) as raised:
        await provider.push(Ctx(http=http, settings={}), "row", [record()])
    assert raised.value.code == "network" and receiver.seen == []


async def test_validate_names_the_account_by_the_url_s_hash_and_posts_nothing():
    provider, receiver, _, _ = setup()
    account = await provider.validate(Credentials(webhook_url=URL, auth_token="s"))
    assert len(account.id) == 64 and URL not in account.id and receiver.seen == []


async def test_the_test_lead_is_marked_as_a_test():
    provider, receiver, _, _ = setup()
    await provider.send_test(Credentials(webhook_url=URL))
    assert json.loads(receiver.seen[0].content)["test"] is True


async def test_the_default_mapping_is_the_documented_schema():
    lead = Lead(
        id="1", name="Smile Dental", category="dentist", lat=-33.8, lng=151.2, website="https://smile.com.au",
        domain="smile.com.au", locality="Sydney", country="AU", icp_score=81,
        phones=[Contact(value="+61299990000", source="overture", fetched="2026-09-23")],
        emails=[Contact(value="info@smile.com.au", source="anymailfinder", kind="generic", verification="ok",
                        fetched="2026-12-07")],
    )  # fmt: skip
    (rec,) = to_records(lead, "pk-1", "company_only", "row")
    values = mapping.source_values(
        lead, rec, lead_id="lead_1", search_id="srch_1", lead_url=None, synced_at=datetime(2026, 12, 7, tzinfo=UTC)
    )
    rules = Webhook().default_mapping()
    mapping.check(rules)
    payload = mapping.build_payload(rules, rec, values, first_push=True)
    assert [key for _, key in webhook.COLUMNS][:4] == ["id", "lead_id", "search_id", "url"]
    assert (payload["id"], payload["name"], payload["email"], payload["email_source"]) == (
        "pk-1", "Smile Dental", "info@smile.com.au", "anymailfinder"
    )  # fmt: skip
    assert (payload["phone"], payload["email_verification"], payload["icp_score"]) == ("+61299990000", "ok", 81)
    json.loads(webhook.body_of(payload))  # every value serialises
