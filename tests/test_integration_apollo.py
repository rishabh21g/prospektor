"""Apollo against the shapes its documentation shows: no network."""

import json
from datetime import UTC, datetime
from urllib.parse import parse_qs

import httpx
import pytest

from prospektor.core.models import Contact, Lead
from prospektor.integrations import mapping, ratelimit, registry
from prospektor.integrations.objects import to_records
from prospektor.integrations.provider import Capability, Credentials, Ctx, LinkPair, OutRecord, ProviderError, pasted_auth
from prospektor.integrations.providers import apollo
from prospektor.integrations.providers.apollo import API, TOKEN_URL, Apollo

ACCOUNTS, CONTACTS = "/api/v1/accounts/bulk_create", "/api/v1/contacts/bulk_create"
APP = {"PROSPEKTOR_APOLLO_CLIENT_ID": "cid", "PROSPEKTOR_APOLLO_CLIENT_SECRET": "shh"}
WHEN = datetime(2026, 10, 8, 9, 0, tzinfo=UTC)


class Vendor:
    """Apollo's side: answers by path, and remembers what it was sent."""

    def __init__(self, answers: dict[str, httpx.Response | list[httpx.Response]]):
        self.answers = answers
        self.seen: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        answer = self.answers[request.url.path]
        return answer.pop(0) if isinstance(answer, list) else answer

    def sent(self, index: int = -1) -> dict:
        return json.loads(self.seen[index].content)


def setup(answers, **options) -> tuple[Apollo, Vendor, Ctx]:
    vendor = Vendor(answers)
    transport = httpx.MockTransport(vendor)
    provider = Apollo("cid", "shh", transport=transport, **options)
    return provider, vendor, Ctx(http=provider.client(Credentials(access_token="at")), account_id="team-1")


def ok(body, status: int = 200, **headers) -> httpx.Response:
    return httpx.Response(status, json=body, headers=headers)


def account(key: str, name: str, domain: str | None = None, **more) -> OutRecord:
    return OutRecord(record_key=key, payload={"name": name} | ({"domain": domain} if domain else {}), **more)


def contact(key: str, email: str, parent: str | None = "acc-1", **more) -> OutRecord:
    return OutRecord(record_key=key, object_key=email, payload={"email": email, "organization_name": "Smile Dental"}, parent_id=parent, **more)


# Connecting


@pytest.mark.asyncio
async def test_connecting_exchanges_the_code_and_names_the_team_it_opened():
    provider, vendor, _ = setup(
        {
            "/api/v1/oauth/token": ok({"access_token": "at", "refresh_token": "rt", "expires_in": 2592000, "token_type": "Bearer"}),
            "/api/v1/users/api_profile": ok({"id": "user-1", "team_id": "team-1", "email": "jo@acme.example"}),
        }
    )

    creds = await provider.exchange_code("code", "https://app.example/cb")
    found = await provider.validate(creds)

    form = parse_qs(vendor.seen[0].content.decode())
    assert str(vendor.seen[0].url) == TOKEN_URL
    assert form["grant_type"] == ["authorization_code"] and form["client_secret"] == ["shh"] and form["code"] == ["code"]
    assert vendor.seen[1].headers["Authorization"] == "Bearer at" and str(vendor.seen[1].url).startswith(API)
    assert (creds.refresh_token, found.id, found.name) == ("rt", "team-1", "jo@acme.example")
    assert 29 <= (creds.expires_at - datetime.now(UTC)).days <= 30


@pytest.mark.asyncio
async def test_a_refresh_stores_the_new_refresh_token_and_a_used_one_means_reconnect():
    provider, vendor, _ = setup(
        {"/api/v1/oauth/token": [ok({"access_token": "at2", "refresh_token": "rt2"}), ok({"error": "invalid_grant"}, 400)]}
    )

    renewed = await provider.refresh(Credentials(refresh_token="rt"))
    with pytest.raises(ProviderError) as refused:
        await provider.refresh(Credentials(refresh_token="rt"))

    assert parse_qs(vendor.seen[0].content.decode())["refresh_token"] == ["rt"]
    # Apollo revokes the old pair: the token to keep is the one it just gave.
    assert (renewed.access_token, renewed.refresh_token, refused.value.code) == ("at2", "rt2", "auth_expired")


def test_the_consent_link_is_a_route_of_apollos_app_with_the_state_and_scopes():
    link = Apollo("cid", "shh").authorize_url("st", "https://app.example/cb")

    assert link.startswith("https://app.apollo.io/#/oauth/authorize?")
    query = parse_qs(link.partition("?")[2])
    assert (query["client_id"], query["state"], query["response_type"]) == (["cid"], ["st"], ["code"])
    assert query["scope"] == [" ".join(apollo.DEFAULT_SCOPES)] and query["redirect_uri"] == ["https://app.example/cb"]


@pytest.mark.asyncio
async def test_a_user_apollo_does_not_let_authorise_apps_is_told_so():
    provider, _, _ = setup({"/api/v1/users/api_profile": ok({"error": "You do not have permission to connect integrations."}, 403)})

    with pytest.raises(ProviderError) as refused:
        await provider.validate(Credentials(access_token="at"))

    assert refused.value.code == "missing_scope" and "permission" in refused.value.message


# What this deployment offers


def test_apollo_is_offered_only_when_its_app_credentials_are_set():
    assert "apollo" not in registry.providers({})
    assert "apollo" not in registry.providers({"PROSPEKTOR_APOLLO_CLIENT_ID": "cid"})
    offered = registry.providers(APP)["apollo"]
    assert offered.capabilities == frozenset({Capability.PUSH}) and offered.auth.kind == "oauth2"
    assert "apollo" not in registry.providers(APP | {"PROSPEKTOR_SOURCES_DISABLED": "apollo"})


def test_the_pasted_key_mode_is_off_until_the_operator_lists_it_and_then_needs_an_acknowledgement():
    assert pasted_auth(registry.providers(APP)["apollo"]) is None
    # The key alone never offers Apollo: the mode is an addition to the OAuth app.
    assert "apollo" not in registry.providers({"PROSPEKTOR_APOLLO_AUTH_MODES": "api_key"})

    keyed = pasted_auth(registry.providers(APP | {"PROSPEKTOR_APOLLO_AUTH_MODES": "oauth, api_key"})["apollo"])

    assert keyed.kind == "api_key" and keyed.needs_acknowledgement
    assert keyed.acknowledgement_version == apollo.KEY_ACKNOWLEDGEMENT_VERSION and "3(g)" in keyed.acknowledgement_text


def test_the_scopes_asked_for_can_be_the_ones_the_app_was_registered_with():
    asked = registry.providers(APP | {"PROSPEKTOR_APOLLO_SCOPES": "api/v1/accounts/bulk_create, api/v1/contacts/bulk_create"})["apollo"]

    assert asked.auth.scopes == ("api/v1/accounts/bulk_create", "api/v1/contacts/bulk_create")
    assert registry.providers(APP)["apollo"].auth.scopes == apollo.DEFAULT_SCOPES


@pytest.mark.asyncio
async def test_a_pasted_key_is_sent_as_apollos_key_header_and_never_as_a_bearer_token():
    provider, vendor, _ = setup({"/api/v1/users/api_profile": ok({"id": "user-1", "team_id": "team-9"})}, key_mode=True)

    found = await provider.validate(Credentials(api_key="k-123"))

    assert vendor.seen[0].headers["x-api-key"] == "k-123" and "Authorization" not in vendor.seen[0].headers
    assert found.id == "team-9"


# Accounts


@pytest.mark.asyncio
async def test_accounts_are_created_with_apollos_matching_on_and_one_it_already_has_is_left_alone():
    provider, vendor, ctx = setup(
        {
            ACCOUNTS: ok(
                {
                    "created_accounts": [{"id": "acc-1", "name": "Smile Dental", "domain": "smile.com.au"}],
                    "existing_accounts": [{"id": "acc-2", "name": "Bay Dental Pty", "domain": "baydental.com.au"}],
                }
            )
        }
    )
    records = [account("k1", "Smile Dental", "smile.com.au"), account("k2", "Bay Dental", "www.BayDental.com.au")]

    results = await provider.push(ctx, "company", [record.model_copy(update={"payload": record.payload | {"append_label_names": "Prospektor"}}) for record in records])

    sent = vendor.sent()
    assert sent["run_dedupe"] is True and sent["append_label_names"] == ["Prospektor"]
    assert sent["accounts"] == [{"name": "Smile Dental", "domain": "smile.com.au"}, {"name": "Bay Dental", "domain": "www.BayDental.com.au"}]
    assert [(result.status, result.external_id, result.error_code) for result in results] == [
        ("created", "acc-1", None),
        ("unchanged", "acc-2", "matched_existing"),
    ]
    assert results[0].external_url.endswith("/accounts/acc-1")


@pytest.mark.asyncio
async def test_branches_on_one_domain_are_one_account_and_the_later_ones_are_matched_to_it():
    provider, vendor, ctx = setup({ACCOUNTS: ok({"created_accounts": [{"id": "acc-1", "name": "Chain Sydney", "domain": "chain.com.au"}]})})
    branches = [account(f"k{index}", f"Chain {city}", "chain.com.au") for index, city in enumerate(("Sydney", "Perth", "Hobart"))]

    results = await provider.push(ctx, "company", branches)

    assert len(vendor.sent()["accounts"]) == 1
    assert [(result.status, result.external_id, result.error_code) for result in results] == [
        ("created", "acc-1", None),
        ("unchanged", "acc-1", "matched_existing"),
        ("unchanged", "acc-1", "matched_existing"),
    ]


@pytest.mark.asyncio
async def test_a_business_with_no_domain_goes_in_its_own_request_with_matching_off():
    provider, vendor, ctx = setup(
        {
            ACCOUNTS: [
                ok({"created_accounts": [{"id": "acc-1", "name": "Smile Dental", "domain": "smile.com.au"}]}),
                ok({"created_accounts": [{"id": "acc-7", "name": "Joe's Pizza"}, {"id": "acc-8", "name": "Joe's Pizza"}]}),
            ]
        }
    )
    records = [account("k1", "Joe's Pizza"), account("k2", "Smile Dental", "smile.com.au"), account("k3", "Joe's  pizza")]

    results = await provider.push(ctx, "company", records)

    # The matched request goes first, so a refusal of the second leaves nothing that cannot be sent again.
    assert [(vendor.sent(index)["run_dedupe"], len(vendor.sent(index)["accounts"])) for index in (0, 1)] == [(True, 1), (False, 2)]
    assert [(result.status, result.external_id) for result in results] == [("created", "acc-7"), ("created", "acc-1"), ("created", "acc-8")]


@pytest.mark.asyncio
async def test_an_account_apollo_matched_by_name_under_another_domain_is_still_found():
    provider, _, ctx = setup({ACCOUNTS: ok({"existing_accounts": [{"id": "acc-3", "name": "Smile Dental", "domain": "smiledental.com"}]})})

    results = await provider.push(ctx, "company", [account("k1", "Smile Dental", "smile.com.au")])

    assert (results[0].status, results[0].external_id, results[0].error_code) == ("unchanged", "acc-3", "matched_existing")


@pytest.mark.asyncio
async def test_an_account_apollo_does_not_return_fails_and_may_be_retried():
    provider, _, ctx = setup({ACCOUNTS: ok({"created_accounts": [{"id": "acc-1", "name": "Smile Dental", "domain": "smile.com.au"}]})})

    results = await provider.push(ctx, "company", [account("k1", "Smile Dental", "smile.com.au"), account("k2", "Bay Dental", "bay.com.au")])

    assert (results[1].status, results[1].error_code, results[1].retryable) == ("failed", "target_error", True)
    assert results[0].status == "created"


@pytest.mark.asyncio
async def test_a_record_an_earlier_push_wrote_is_not_sent_again():
    provider, vendor, ctx = setup({ACCOUNTS: ok({"created_accounts": [{"id": "acc-5", "name": "New", "domain": "new.com.au"}]})})
    records = [account("k1", "Joe's Pizza", linked_id="acc-7"), account("k2", "New", "new.com.au")]

    results = await provider.push(ctx, "company", records)

    # Apollo never updates on a bulk create, and an account with no domain would be created a second time.
    assert [entry["name"] for entry in vendor.sent()["accounts"]] == ["New"] and len(vendor.seen) == 1
    assert [(result.status, result.external_id, result.error_code) for result in results] == [
        ("unchanged", "acc-7", "matched_existing"),
        ("created", "acc-5", None),
    ]


def test_only_an_account_with_no_domain_cannot_be_sent_twice():
    provider = Apollo("cid", "shh")

    assert provider.resendable("company", account("k1", "Smile Dental", "smile.com.au"))
    assert not provider.resendable("company", account("k1", "Joe's Pizza"))
    assert provider.resendable("company", account("k1", "Joe's Pizza", linked_id="acc-7"))
    assert provider.resendable("contact", contact("k1", "info@smile.com.au"))


# Contacts


@pytest.mark.asyncio
async def test_a_role_contact_is_created_on_its_account_with_no_name_invented():
    provider, vendor, ctx = setup(
        {
            CONTACTS: ok(
                {
                    "created_contacts": [{"id": "con-1", "email": "info@smile.com.au"}],
                    "existing_contacts": [{"id": "con-2", "email": "Hello@Bay.com.au"}],
                }
            )
        }
    )

    results = await provider.push(ctx, "contact", [contact("k1", "info@smile.com.au", "acc-1"), contact("k2", "hello@bay.com.au", "acc-2")])

    sent = vendor.sent()
    assert sent["run_dedupe"] is True
    assert sent["contacts"][0] == {"email": "info@smile.com.au", "organization_name": "Smile Dental", "account_id": "acc-1"}
    assert sent["contacts"][1]["account_id"] == "acc-2" and "first_name" not in sent["contacts"][0]
    assert [(result.status, result.external_id, result.error_code) for result in results] == [
        ("created", "con-1", None),
        ("unchanged", "con-2", "matched_existing"),
    ]


@pytest.mark.asyncio
async def test_a_contact_whose_account_was_not_written_is_held_back():
    provider, vendor, ctx = setup({CONTACTS: ok({"created_contacts": [{"id": "con-1", "email": "info@smile.com.au"}]})})

    results = await provider.push(ctx, "contact", [contact("k1", "orphan@bay.com.au", None), contact("k2", "info@smile.com.au")])

    assert [entry["email"] for entry in vendor.sent()["contacts"]] == ["info@smile.com.au"]
    assert (results[0].status, results[0].error_code, results[0].retryable) == ("failed", "missing_required", True)
    assert results[1].status == "created"


@pytest.mark.asyncio
async def test_one_shared_inbox_for_two_branches_is_one_contact():
    provider, vendor, ctx = setup({CONTACTS: ok({"created_contacts": [{"id": "con-1", "email": "info@chain.com.au"}]})})

    results = await provider.push(ctx, "contact", [contact("k1", "info@chain.com.au", "acc-1"), contact("k2", "info@chain.com.au", "acc-1")])

    assert len(vendor.sent()["contacts"]) == 1
    assert [(result.status, result.external_id) for result in results] == [("created", "con-1"), ("unchanged", "con-1")]


@pytest.mark.asyncio
async def test_there_is_no_link_step():
    provider, vendor, ctx = setup({})

    assert [result.status for result in await provider.link(ctx, [LinkPair(contact_id="con-1", company_id="acc-1")])] == ["unchanged"]
    assert vendor.seen == []


# Refusals


@pytest.mark.parametrize(
    ("answer", "code", "bisectable"),
    [
        (ok({"error": "bad token"}, 401), "auth_expired", False),
        (ok({"error": "plan"}, 403), "missing_scope", False),
        (ok({"error": "accounts is invalid"}, 422), "invalid_value", True),
        (ok({}, 503), "target_error", False),
    ],
)
@pytest.mark.asyncio
async def test_apollos_refusals_use_the_shared_error_codes(answer, code, bisectable):
    provider, _, ctx = setup({ACCOUNTS: answer})

    with pytest.raises(ProviderError) as refused:
        await provider.push(ctx, "company", [account("k1", "A", "a.com"), account("k2", "B", "b.com")])

    assert (refused.value.code, refused.value.bisectable) == (code, bisectable)


@pytest.mark.parametrize(("wait", "code"), [("30", "rate_limited"), ("2400", "quota_exhausted")])
@pytest.mark.asyncio
async def test_a_429_is_a_short_wait_or_a_pause_by_how_long_apollo_says(wait, code):
    provider, _, ctx = setup({ACCOUNTS: ok({"message": "too many"}, 429, **{"retry-after": wait})})

    with pytest.raises(ProviderError) as refused:
        await provider.push(ctx, "company", [account("k1", "A", "a.com")])

    assert (refused.value.code, refused.value.retry_after, refused.value.unsent) == (code, float(wait), True)


@pytest.mark.asyncio
async def test_a_dropped_connection_is_a_network_error():
    def drop(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route")

    ctx = Ctx(http=httpx.AsyncClient(base_url=API, transport=httpx.MockTransport(drop)))
    with pytest.raises(ProviderError) as refused:
        await Apollo("cid", "shh").push(ctx, "company", [account("k1", "A", "a.com")])

    assert refused.value.code == "network" and not refused.value.unsent


# Mapping


def smile(**fields) -> Lead:
    site = Contact(value="info@smile.com.au", source="crawl", kind="generic", fetched="2026-10-01")
    return Lead(
        id="abc", name="Smile Dental", lat=-33.87, lng=151.21, domain="smile.com.au", address="1 George St", locality="Sydney",
        region="NSW", postcode="2000", country="AU", emails=[site], phones=[Contact(value="+61 2 5550 9094", source="crawl")],
        socials=["https://www.facebook.com/smile", "https://au.linkedin.com/company/smile"], icp_score=80, **fields,
    )  # fmt: skip


def payloads(rules, lead: Lead) -> dict[str, dict]:
    built = {}
    for record in to_records(lead, "overture:abc", "role_contact"):
        values = mapping.source_values(lead, record, lead_id="lead_1", search_id="srch_1", lead_url=None, synced_at=WHEN)
        built[record.object_kind] = mapping.build_payload(rules, record, values, first_push=True)
    return built


def test_the_default_mapping_sends_apollos_own_fields_and_no_custom_one():
    rules = Apollo("cid", "shh").default_mapping()
    mapping.check(rules)

    built = payloads(rules, smile())

    assert built["company"] == {
        "name": "Smile Dental", "domain": "smile.com.au", "phone": "+61255509094",
        "raw_address": "1 George St, Sydney, NSW, 2000, AU", "linkedin_url": "https://au.linkedin.com/company/smile",
        "facebook_url": "https://www.facebook.com/smile", "append_label_names": "Prospektor",
    }  # fmt: skip
    assert built["contact"] == {
        "email": "info@smile.com.au", "organization_name": "Smile Dental", "phone": "+61255509094",
        "present_raw_address": "1 George St, Sydney, NSW, 2000, AU", "append_label_names": "Prospektor",
    }  # fmt: skip
    custom = [rule for rule in rules if rule.target_field.startswith(apollo.CUSTOM)]
    assert len(custom) == 12 and not any(rule.enabled or rule.create_in_target for rule in custom)


@pytest.mark.asyncio
async def test_a_custom_field_goes_under_the_id_apollo_lists_and_an_unknown_one_is_left_out():
    fields = {"fields": [{"id": "f-score", "label": "Prospektor score", "modality": "account", "type": "number"},
                         {"id": "f-other", "label": "Prospektor score", "modality": "contact", "type": "number"}]}  # fmt: skip
    provider, vendor, ctx = setup({"/api/v1/fields": ok(fields), ACCOUNTS: ok({"created_accounts": [{"id": "acc-1", "domain": "smile.com.au"}]})})
    record = account("k1", "Smile Dental", "smile.com.au")
    record = record.model_copy(update={"payload": record.payload | {"custom:Prospektor score": 80, "custom:Prospektor category": "dentist"}})

    await provider.push(ctx, "company", [record])

    assert vendor.seen[0].url.params["source"] == "custom"
    assert vendor.sent()["accounts"] == [{"name": "Smile Dental", "domain": "smile.com.au", "typed_custom_fields": {"f-score": 80}}]


@pytest.mark.asyncio
async def test_the_fields_on_offer_are_apollos_own_and_the_custom_ones_when_it_lists_them():
    provider, _, ctx = setup({"/api/v1/fields": [ok({"fields": [{"id": "f1", "label": "Prospektor opener", "modality": "contact", "type": "text"}]}), ok({}, 403)]})

    listed = await provider.describe_fields(ctx, "contact")
    without = await provider.describe_fields(ctx, "contact")

    assert [(field.name, field.custom) for field in listed if field.custom] == [("custom:prospektor opener", True)]
    assert {"email", "organization_name"} <= {field.name for field in without} and not any(field.custom for field in without)


# Limits


def test_the_plan_chosen_on_the_connection_sets_the_windows_and_the_free_row_is_the_default():
    provider = Apollo("cid", "shh")

    assert [(limit.max_requests, limit.window_seconds) for limit in provider.limits] == [(50, 60), (200, 3600), (600, 86400)]
    assert provider.limits_for({}) == provider.limits == provider.limits_for({"plan": "something new"})
    assert [limit.max_requests for limit in provider.limits_for({"plan": "organization"})] == [200, 600, 6000]


@pytest.mark.asyncio
async def test_a_request_past_the_budget_is_not_sent_and_says_when_the_window_reopens():
    clock = [1000.0]
    limiter = ratelimit.VendorLimiter(ratelimit.MemoryWindows(lambda: clock[0]), share=0.8)
    provider, vendor, ctx = setup({"/api/v1/fields": ok({"fields": []})})
    limiter.guard(ctx.http, provider, "team-1", {})

    # 80% of the free plan's 50 a minute.
    for _ in range(40):
        await ctx.http.get("/fields")
    with pytest.raises(ProviderError) as minute:
        await ctx.http.get("/fields")
    assert (minute.value.code, minute.value.retry_after, minute.value.unsent, len(vendor.seen)) == ("rate_limited", 60, True, 40)

    # 80% of 200 an hour: the binding window. A refused request is counted nowhere.
    for _ in range(3):
        clock[0] += 61
        for _ in range(40):
            await ctx.http.get("/fields")
    clock[0] += 61
    with pytest.raises(ProviderError) as hour:
        await ctx.http.get("/fields")
    assert (hour.value.code, hour.value.unsent, len(vendor.seen)) == ("quota_exhausted", True, 160)
    assert hour.value.retry_after == 3600 - 4 * 61

    clock[0] += hour.value.retry_after
    await ctx.http.get("/fields")
    assert len(vendor.seen) == 161


@pytest.mark.asyncio
async def test_two_connections_to_one_team_share_a_budget_and_another_team_has_its_own():
    limiter = ratelimit.VendorLimiter(ratelimit.MemoryWindows(lambda: 0.0), share=1.0)
    limits = Apollo("cid", "shh").limits

    for _ in range(50):
        await limiter.take("apollo", "team-1", limits)
    with pytest.raises(ProviderError):
        await limiter.take("apollo", "team-1", limits)
    await limiter.take("apollo", "team-2", limits)


@pytest.mark.asyncio
async def test_a_budget_that_cannot_be_read_puts_the_request_off():
    class Down:
        async def take(self, windows):
            raise ConnectionError("redis is away")

    with pytest.raises(ProviderError) as refused:
        await ratelimit.VendorLimiter(Down()).take("apollo", "team-1", Apollo("cid", "shh").limits)

    assert (refused.value.code, refused.value.unsent) == ("rate_limited", True)


def test_a_rolling_limit_is_left_to_the_vendor_and_the_headroom_comes_from_the_environment():
    from prospektor.integrations.providers.hubspot import HubSpot

    client = httpx.AsyncClient()
    ratelimit.VendorLimiter(ratelimit.MemoryWindows()).guard(client, HubSpot("cid", "shh"), "42", {})

    assert client.event_hooks["request"] == []
    assert ratelimit.headroom({}) == 0.8 and ratelimit.headroom({"PROSPEKTOR_SYNC_RATE_HEADROOM": "0.5"}) == 0.5
    assert ratelimit.headroom({"PROSPEKTOR_SYNC_RATE_HEADROOM": "7"}) == 0.8


def test_the_counter_is_keyed_by_the_vendor_account():
    limit = Apollo("cid", "shh").limits[1]

    assert ratelimit.window_key("apollo", "team-1", limit) == "pk:cnt:vendor.apollo.standard:team-1:3600s"
