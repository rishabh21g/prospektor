"""Anymail Finder, Findymail and Prospeo against fakes of their documented endpoints. No vendor is called."""

import asyncio
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from prospektor.sources.base import CallContext
from prospektor.sources.budget import Budget
from prospektor.sources.enrichment import LeadView
from prospektor.sources.errors import SourceError, SourceRejected
from prospektor.sources.live import anymailfinder, findymail, prospeo
from prospektor.sources.live.anymailfinder import AnymailFinder
from prospektor.sources.live.findymail import FindymailFinder
from prospektor.sources.live.prospeo import ProspeoConnector, ProspeoFinder
from prospektor.sources.registry import catalogue
from prospektor.sources.spec import Capability, spec_problems

NOW = datetime(2026, 12, 7, tzinfo=UTC)
DOMAIN = "smile.com.au"


def call(finder, handler, *, credential=None, max_calls=None):
    """One find through a mocked transport: the result (or the exception) and the requests sent."""
    sent: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return handler(request)

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as http:
            ctx = CallContext(
                org_id="org_1", search_id="srch_1", budget=Budget(finder.spec.name, max_calls=max_calls),
                deadline=NOW + timedelta(minutes=3), http=http, credential=credential,
            )  # fmt: skip
            if isinstance(finder, ProspeoConnector):
                return await finder.enrich(LeadView(name="Smile", domain=DOMAIN, people=True), ctx)
            return await finder.find(DOMAIN, ctx)

    return asyncio.run(go()), sent


def replying(status, body):
    return lambda request: httpx.Response(status, json=body)


# --- Anymail Finder ---

# The documented example answer of a company search.
COMPANY = {
    "input": {"domain": DOMAIN, "company_name": None, "email_type": "generic"},
    "credits_charged": 1, "email_status": "valid",
    "emails": ["Info@smile.com.au", "bookings@smile.com.au"], "valid_emails": ["Info@smile.com.au", "bookings@smile.com.au"],
    "mx_domain": "outlook.com", "mx_host": "smile-com-au.mail.protection.outlook.com",
}  # fmt: skip


def test_anymailfinder_asks_for_the_domain_s_shared_inboxes_with_the_raw_key():
    found, [request] = call(AnymailFinder("amf-key", now=lambda: NOW), replying(200, COMPANY))
    assert str(request.url) == anymailfinder.URL and request.method == "POST"
    assert request.headers["Authorization"] == "amf-key"
    assert json.loads(request.content) == {"domain": DOMAIN, "email_type": "generic"}
    assert [(value.value, value.source, value.kind) for value in found] == [
        ("info@smile.com.au", "anymailfinder", "generic"), ("bookings@smile.com.au", "anymailfinder", "generic"),
    ]  # fmt: skip


def test_anymailfinder_not_found_and_blacklisted_are_empty_answers():
    for status in ("not_found", "blacklisted"):
        found, _ = call(AnymailFinder("k"), replying(200, COMPANY | {"email_status": status, "valid_emails": []}))
        assert found == []


@pytest.mark.parametrize(("status", "error", "retry"), [(401, SourceRejected, None), (402, SourceRejected, None),
                                                        (503, SourceError, True), (400, SourceError, False)])  # fmt: skip
def test_anymailfinder_errors(status, error, retry):
    with pytest.raises(error) as raised:
        call(AnymailFinder("secret-key"), replying(status, {"error": "unauthorized", "message": "no"}))
    assert "secret-key" not in str(raised.value)
    if retry is not None:
        assert raised.value.retry is retry


# --- Findymail ---


def test_findymail_asks_by_role_with_a_bearer_key_and_its_addresses_are_personal():
    body = {"contacts": [{"name": "Olive Owner", "email": "Olive@smile.com.au", "domain": DOMAIN}, {"name": "x", "email": None}]}
    found, [request] = call(FindymailFinder("fm-key", now=lambda: NOW), replying(200, body))
    assert str(request.url) == findymail.URL and request.headers["Authorization"] == "Bearer fm-key"
    assert json.loads(request.content) == {"domain": DOMAIN, "roles": ["Owner", "Founder", "CEO"]}
    assert [(value.value, value.kind) for value in found] == [("olive@smile.com.au", "personal")]
    assert FindymailFinder.personal


@pytest.mark.parametrize(("status", "error"), [(401, SourceRejected), (402, SourceRejected), (423, SourceRejected),
                                               (429, SourceError), (422, SourceError)])  # fmt: skip
def test_findymail_errors(status, error):
    with pytest.raises(error):
        call(FindymailFinder("k"), replying(status, {"message": "Unauthenticated."}))
    found, _ = call(FindymailFinder("k"), replying(404, {"message": "Not Found"}))
    assert found == []


# --- Prospeo ---


def prospeo_api(*, people=None, email=None, search_error=None, enrich_error=None):
    """Search Person then Enrich Person, as the reference shows them."""
    listed = people if people is not None else [
        {"person": {"person_id": "p_staff", "full_name": "Sam Staff", "current_job_title": "Hygienist"}, "company": {}},
        {"person": {"person_id": "p_owner", "full_name": "Olive Owner", "current_job_title": "Owner & Principal Dentist"},
         "company": {}},
    ]  # fmt: skip
    held = email or {"status": "VERIFIED", "revealed": True, "email": "olive@smile.com.au", "verification_method": "SMTP"}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/search-person":
            if search_error:
                return httpx.Response(400, json={"error": True, "error_code": search_error})
            return httpx.Response(200, json={"error": False, "free": False, "results": listed,
                                             "pagination": {"current_page": 1, "per_page": 25, "total_page": 1}})  # fmt: skip
        if enrich_error:
            return httpx.Response(400, json={"error": True, "error_code": enrich_error})
        body = json.loads(request.content)
        person = {"person_id": body["data"]["person_id"], "full_name": "Olive Owner",
                  "current_job_title": "Owner & Principal Dentist", "email": held}  # fmt: skip
        return httpx.Response(200, json={"error": False, "free_enrichment": False, "person": person, "company": {}})

    return handler


def test_prospeo_reveals_the_owner_like_person_s_verified_address():
    found, [search, enrich] = call(ProspeoFinder("pr-key", now=lambda: NOW), prospeo_api())
    assert search.headers["X-KEY"] == "pr-key" and str(search.url) == prospeo.SEARCH
    assert json.loads(search.content)["filters"] == {"company": {"websites": {"include": [DOMAIN]}}}
    assert json.loads(enrich.content) == {"only_verified_email": True, "data": {"person_id": "p_owner"}}
    assert [(value.value, value.source, value.kind) for value in found] == [("olive@smile.com.au", "prospeo", "personal")]


@pytest.mark.parametrize(
    "email",
    [
        {"status": "UNAVAILABLE", "revealed": False, "email": None},
        {"status": "VERIFIED", "revealed": True, "email": "eoghan.*****@smile.com.au"},  # masked, as in the reference
        {"status": "VERIFIED", "revealed": True, "email": "olive@elsewhere.com"},  # not the lead's domain
    ],
)
def test_prospeo_keeps_no_unverified_masked_or_foreign_address(email):
    assert call(ProspeoFinder("k"), prospeo_api(email=email))[0] == []


def test_prospeo_no_results_and_no_match_are_empty_answers_and_a_bad_key_is_a_refusal():
    assert call(ProspeoFinder("k"), prospeo_api(search_error="NO_RESULTS"))[0] == []
    assert call(ProspeoFinder("k"), prospeo_api(enrich_error="NO_MATCH"))[0] == []
    assert call(ProspeoFinder("k"), prospeo_api(people=[]))[0] == []
    for code in ("INVALID_API_KEY", "INSUFFICIENT_CREDITS"):
        with pytest.raises(SourceRejected):
            call(ProspeoFinder("k"), prospeo_api(search_error=code))
    with pytest.raises(SourceError) as busy:
        call(ProspeoFinder("k"), replying(429, {}))
    assert busy.value.retry


def test_prospeo_as_the_org_s_enrich_place_source_spends_two_requests_on_the_org_s_key():
    connector = ProspeoConnector(now=lambda: NOW)
    found, sent = call(connector, prospeo_api(), credential="org-key", max_calls=2)
    assert [request.headers["X-KEY"] for request in sent] == ["org-key", "org-key"]
    assert found.record_id == "p_owner" and [email.value for email in found.emails] == ["olive@smile.com.au"]
    assert found.attributes == {"person": {"name": "Olive Owner", "title": "Owner & Principal Dentist"}}
    assert connector.requests_for(LeadView(name="Smile", domain=DOMAIN)) == 0


def test_prospeo_is_in_the_catalogue_as_an_org_source_switched_off_by_default(monkeypatch):
    monkeypatch.delenv("PROSPEKTOR_SOURCES_DISABLED", raising=False)
    known = catalogue()
    assert "prospeo" in known.names() and not known.enabled("prospeo")
    assert Capability.ENRICH_PLACE in known.get("prospeo").spec.capabilities
    assert spec_problems(ProspeoConnector.spec) == []


def test_prospeo_checks_a_key_with_the_free_account_read():
    async def go(status, body):
        transport = httpx.MockTransport(lambda request: httpx.Response(status, json=body))
        async with httpx.AsyncClient(transport=transport) as http:
            await ProspeoConnector().check("org-key", http)

    asyncio.run(go(200, {"error": False, "response": {"current_plan": "STARTER", "remaining_credits": 10}}))
    with pytest.raises(SourceRejected):
        asyncio.run(go(400, {"error": True, "error_code": "INVALID_API_KEY"}))
