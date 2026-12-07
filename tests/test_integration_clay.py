"""Clay's webhook against `httpx.MockTransport`: no network, no DNS.

The answers here are a conservative reading of an undocumented webhook, not recordings.
"""

import json

import httpx
import pytest

from prospektor.core.models import Contact, Lead
from prospektor.integrations import mapping, registry
from prospektor.integrations.objects import to_records
from prospektor.integrations.provider import Capability, Credentials, Ctx, OutRecord, ProviderError, submissions_left
from prospektor.integrations.providers import clay
from prospektor.integrations.providers.clay import Clay

pytestmark = pytest.mark.asyncio
URL = "https://api.clay.com/v3/sources/webhook/pull-in-data-from-a-webhook-abcd1234"
PUBLIC = "93.184.216.34"


class Table:
    """Clay's side: answers in order, then 200, and remembers what it was sent."""

    def __init__(self, *answers: httpx.Response | Exception):
        self.answers = list(answers)
        self.seen: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        answer = self.answers.pop(0) if self.answers else httpx.Response(200, text="ok")
        if isinstance(answer, Exception):
            raise answer
        return answer

    def rows(self) -> list[dict]:
        return [json.loads(request.content) for request in self.seen]


def setup(*answers, addresses: dict[str, list[str]] | None = None, **secret) -> tuple[Clay, Table, Ctx, list[float]]:
    table, waits = Table(*answers), []
    known = {"api.clay.com": [PUBLIC]} | (addresses or {})

    async def resolve(host: str, port: int) -> list[str]:
        if host not in known:
            raise OSError("no such host")
        return known[host]

    async def sleep(seconds: float) -> None:
        waits.append(seconds)

    provider = Clay(transport=httpx.MockTransport(table), resolve=resolve, sleep=sleep)
    creds = Credentials(webhook_url=URL, **secret)
    return provider, table, Ctx(http=provider.client(creds), settings=dict(provider.default_settings)), waits


def row(key: str = "pk-1", **payload) -> OutRecord:
    return OutRecord(record_key=key, payload={"prospektor_id": key, "company_name": "Smile Dental"} | payload)


# Connecting


async def test_a_webhook_url_is_checked_by_its_form_and_host_and_nothing_is_posted():
    provider, table, _, _ = setup()

    account = await provider.validate(Credentials(webhook_url=URL))

    assert account.id == clay.account_id(URL) and len(account.id) == 64 and URL not in account.id
    assert table.seen == []
    assert (provider.auth.kind, provider.capabilities) == ("webhook_url", frozenset({Capability.PUSH}))


@pytest.mark.parametrize(
    "url",
    [
        "http://api.clay.com/v3/sources/webhook/x",  # not https
        "https://hooks.example.com/clay",  # not Clay's
        "https://clay.com.evil.example/x",  # a suffix trick
        "https://evilclay.com/x",
        "https://user:pw@api.clay.com/x",
        "https://api.clay.com:8443/x",
        "https://169.254.169.254/latest/meta-data",
        "https://localhost/x",
        "ftp://api.clay.com/x",
        "https://api.clay.com/x y",
        "",
        "not a url",
    ],
)
async def test_an_address_that_is_not_a_clay_webhook_is_refused(url: str):
    provider, table, _, _ = setup()

    with pytest.raises(ProviderError) as refused:
        await provider.validate(Credentials(webhook_url=url))

    assert refused.value.code == "invalid_value" and table.seen == []


async def test_a_clay_name_that_leads_to_a_private_address_is_refused():
    provider, table, _, _ = setup(addresses={"internal.clay.com": ["10.0.0.5"], "mixed.clay.com": [PUBLIC, "127.0.0.1"]})

    for host in ("internal.clay.com", "mixed.clay.com"):
        with pytest.raises(ProviderError) as refused:
            await provider.validate(Credentials(webhook_url=f"https://{host}/hook"))
        assert refused.value.code == "invalid_value"
    with pytest.raises(ProviderError) as missing:
        await provider.validate(Credentials(webhook_url="https://nowhere.clay.com/hook"))

    assert missing.value.code == "network" and table.seen == []


async def test_a_name_that_turns_private_after_connecting_is_not_posted_to():
    """DNS rebinding: the address is checked again at every send, and the checked one is connected to."""
    provider, table, ctx, _ = setup(addresses={"api.clay.com": ["192.168.1.10"]})

    with pytest.raises(ProviderError) as refused:
        await provider.push(ctx, "row", [row()])

    assert refused.value.code == "network" and table.seen == []


async def test_the_auth_header_and_token_go_together_and_cannot_rewrite_the_request():
    provider, _, _, _ = setup()
    bad = [
        {"auth_token": "tok"},
        {"auth_header": "x-clay-webhook-auth"},
        {"auth_header": "Host", "auth_token": "tok"},
        {"auth_header": "Content-Length", "auth_token": "1"},
        {"auth_header": "x bad", "auth_token": "tok"},
        {"auth_header": "x-auth", "auth_token": "tok\r\nX-Injected: 1"},
    ]

    for secret in bad:
        with pytest.raises(ProviderError):
            await provider.validate(Credentials(webhook_url=URL, **secret))
    assert (await provider.validate(Credentials(webhook_url=URL, auth_header="x-auth", auth_token="tok"))).id


async def test_a_test_row_is_one_labelled_post_with_the_token_and_a_refusal_stops_the_connect():
    provider, table, _, _ = setup(httpx.Response(200), httpx.Response(401, text="bad token"))
    creds = Credentials(webhook_url=URL, auth_header="x-clay-webhook-auth", auth_token="tok")

    await provider.send_test(creds)
    with pytest.raises(ProviderError) as refused:
        await provider.send_test(creds)

    sent = table.seen[0]
    assert (sent.method, sent.url.path, sent.headers["host"]) == ("POST", "/v3/sources/webhook/pull-in-data-from-a-webhook-abcd1234", "api.clay.com")
    assert sent.url.host == PUBLIC and sent.extensions["sni_hostname"] == "api.clay.com"
    assert sent.headers["x-clay-webhook-auth"] == "tok" and sent.headers["content-type"] == "application/json"
    assert table.rows()[0]["company_name"].startswith("Prospektor test row")
    assert refused.value.code == "auth_expired"


# The row


def _lead() -> Lead:
    emails = [
        Contact(value="info@smile.com.au", source="crawl", page="https://smile.com.au/contact", kind="generic", fetched="2026-09-23"),
        Contact(value="amy@smile.com.au", source="crawl", page="https://smile.com.au/team", kind="personal", fetched="2026-09-23"),
    ]
    phones = [Contact(value="+61 2 9999 0000", source="overture", fetched="2026-09-01")]
    return Lead(
        id="ov-1", name="Smile Dental", category="dentist", address="1 George St", locality="Sydney", region="NSW",
        postcode="2000", country="AU", lat=-33.86, lng=151.2, website="https://smile.com.au/", domain="smile.com.au",
        source="overture", socials=["https://facebook.com/smile"], emails=emails, phones=phones, icp_score=81,
        icp_reasons=["dentist", "has a site"], outreach_opener="Hi " + "x" * 5000,
    )  # fmt: skip


def _payload(record, lead: Lead) -> dict:
    from datetime import UTC, datetime

    values = mapping.source_values(
        lead, record, lead_id="lead_1", search_id="srch_1", lead_url="https://app.example/app/leads/lead_1",
        synced_at=datetime(2026, 10, 8, 9, 0, tzinfo=UTC),
    )  # fmt: skip
    return mapping.build_payload(Clay().default_mapping(), record, values, first_push=True)


async def test_the_default_row_is_flat_snake_case_with_empty_values_left_out():
    lead = _lead()
    (record,) = to_records(lead, "pk-1", "company_only", "row")

    payload = _payload(record, lead)

    assert all(not isinstance(value, dict | list) for value in payload.values())
    assert payload["prospektor_id"] == "pk-1" and payload["company_name"] == "Smile Dental"
    assert payload["email"] == "amy@smile.com.au" and payload["email_kind"] == "personal"
    assert payload["all_emails"] == "info@smile.com.au; amy@smile.com.au"
    assert (payload["phone"], payload["city"], payload["state"]) == ("+61299990000", "Sydney", "NSW")
    assert payload["score"] == 81 and payload["score_reasons"] == "dentist; has a site"
    assert len(payload["opener"]) == 4000 and payload["data_date"] == "2026-09-23"
    assert payload["prospektor_url"].endswith("/app/leads/lead_1") and payload["synced_at"].startswith("2026-10-08T09:00:00")
    assert "email_verification" not in payload and "outreach_angle" not in payload
    mapping.check(Clay().default_mapping())
    assert len({rule.target_field for rule in Clay().default_mapping()}) == 32


async def test_row_per_email_makes_a_row_for_each_usable_email_and_one_row_without_any():
    lead = _lead()

    rows = to_records(lead, "pk-1", "row_per_email", "row")
    bare = to_records(lead.model_copy(update={"emails": []}), "pk-1", "row_per_email", "row")

    assert [(r.object_kind, r.object_key) for r in rows] == [("row", "amy@smile.com.au"), ("row", "info@smile.com.au")]
    assert [_payload(r, lead)["email"] for r in rows] == ["amy@smile.com.au", "info@smile.com.au"]
    assert [(r.object_kind, r.object_key) for r in bare] == [("row", "")]
    assert Clay.contact_policies == ("company_only", "row_per_email") and Clay.default_settings["contact_policy"] == "company_only"


# Pushing


async def test_a_push_is_one_post_a_row_paced_at_five_a_second_and_keeps_no_row_id():
    provider, table, ctx, waits = setup()

    results = [(await provider.push(ctx, "row", [row(f"pk-{n}")]))[0] for n in range(3)]

    assert [(r.status, r.external_id) for r in results] == [("created", None)] * 3
    assert [sent["prospektor_id"] for sent in table.rows()] == ["pk-0", "pk-1", "pk-2"]
    assert waits == [0.2, 0.2, 0.2]
    assert provider.objects[0].batch_size == 1 and not provider.objects[0].supports_upsert and provider.append_only


async def test_the_pace_follows_the_setting_is_capped_and_halves_with_each_429_of_the_run():
    assert clay.rate_of({}) == 5.0
    assert clay.rate_of({"rate_per_second": 2}) == 2.0
    assert clay.rate_of({"rate_per_second": 500}) == clay.MAX_RATE_PER_SECOND
    assert clay.rate_of({"rate_per_second": 4, "rate_divisor": 2}) == 2.0
    assert clay.rate_of({"rate_per_second": "fast"}) == 5.0


async def test_a_429_is_raised_with_its_retry_after_or_ten_seconds_and_nothing_is_marked_sent():
    provider, _, ctx, _ = setup(httpx.Response(429, headers={"Retry-After": "7"}), httpx.Response(429))

    with pytest.raises(ProviderError) as first:
        await provider.push(ctx, "row", [row()])
    with pytest.raises(ProviderError) as second:
        await provider.push(ctx, "row", [row()])

    assert (first.value.code, first.value.retry_after) == ("rate_limited", 7.0)
    assert (second.value.code, second.value.retry_after) == ("rate_limited", clay.RATE_LIMIT_WAIT_S)


@pytest.mark.parametrize("status", [401, 403, 404, 410, 302])
async def test_a_deleted_webhook_or_a_wrong_token_asks_for_a_new_url(status: int):
    provider, table, ctx, _ = setup(httpx.Response(status, headers={"Location": "https://elsewhere.example/"}))

    with pytest.raises(ProviderError) as refused:
        await provider.push(ctx, "row", [row()])

    # A redirect is reported, never followed.
    assert refused.value.code == "auth_expired" and len(table.seen) == 1


async def test_a_refusal_that_names_the_cap_is_quota_exhausted_whatever_the_count_says():
    provider, _, ctx, _ = setup(httpx.Response(403, json={"error": "Webhook submission limit reached"}))

    with pytest.raises(ProviderError) as refused:
        await provider.push(ctx, "row", [row()])

    assert refused.value.code == "quota_exhausted"


async def test_a_5xx_is_raised_for_the_backoff_and_a_bad_row_fails_alone_with_what_clay_said():
    provider, _, ctx, _ = setup(httpx.Response(503), httpx.Response(400, json={"message": "bad <b>json</b>"}))

    with pytest.raises(ProviderError) as outage:
        await provider.push(ctx, "row", [row()])
    (bad,) = await provider.push(ctx, "row", [row()])

    assert outage.value.code == "target_error"
    assert (bad.status, bad.error_code, bad.retryable) == ("failed", "invalid_value", False)
    assert "400" in bad.error_message and "bad" in bad.error_message


async def test_a_post_that_got_no_answer_is_unknown_and_one_that_never_left_may_be_tried_again():
    provider, table, ctx, _ = setup(httpx.ReadTimeout("slow"), httpx.ConnectError("refused"))

    (lost,) = await provider.push(ctx, "row", [row()])
    with pytest.raises(ProviderError) as unsent:
        await provider.push(ctx, "row", [row()])

    assert (lost.status, lost.error_code, lost.retryable) == ("unknown", "network", False)
    assert unsent.value.code == "network" and len(table.seen) == 2


async def test_a_row_over_64_kb_is_not_sent():
    provider, table, ctx, _ = setup()

    (result,) = await provider.push(ctx, "row", [row(notes="x" * (clay.MAX_BODY_BYTES + 1))])

    assert (result.status, result.error_code, result.retryable) == ("failed", "invalid_value", False)
    assert table.seen == []


# The cap, and the switch


async def test_the_count_of_submissions_left_and_auto_delete_switching_the_cap_off():
    provider = Clay()

    assert provider.submissions_left({}) == 50_000
    assert provider.submissions_left({"submissions_used": 49_990}) == 10
    assert provider.submissions_left({"submissions_used": 60_000}) == 0
    assert provider.submissions_left({"submissions_used": 49_990, "auto_delete": True}) is None
    assert submissions_left(provider, None) == 50_000 and submissions_left(object(), {}) is None


async def test_clay_is_on_unless_the_operator_puts_it_on_the_disabled_list():
    """Unset is the default list, which does not name Clay; a value replaces the list, as for the sources."""
    assert list(registry.providers({})) == ["clay", "webhook"]
    assert "clay" not in registry.providers({"PROSPEKTOR_SOURCES_DISABLED": "foursquare_api,prospeo,clay"})
    assert "clay" in registry.providers({"PROSPEKTOR_SOURCES_DISABLED": ""})
