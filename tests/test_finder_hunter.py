"""Hunter's Domain Search client against a fake of the documented endpoint. Hunter itself is never called."""

import asyncio
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from prospektor.sources.base import CallContext
from prospektor.sources.budget import Budget
from prospektor.sources.errors import SourceError, SourceRejected
from prospektor.sources.live import hunter
from prospektor.sources.live.hunter import HunterFinder
from prospektor.sources.spec import Capability

KEY = "hunter-test-key"
NOW = datetime(2026, 10, 8, tzinfo=UTC)


def entry(value, confidence=90, kind="generic"):
    return {"value": value, "type": kind, "confidence": confidence, "verification": {"status": "valid"}}


def ask(handler, domain="smile.com.au"):
    """One find through a mocked transport. Returns the addresses and the requests that were sent."""
    sent: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return handler(request)

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as http:
            ctx = CallContext(
                org_id="org_1", search_id="srch_1", budget=Budget("hunter"), deadline=NOW + timedelta(minutes=3), http=http
            )
            return await HunterFinder(KEY, now=lambda: NOW).find(domain, ctx)

    return asyncio.run(go()), sent


def replying(status, body):
    return lambda request: httpx.Response(status, json=body)


def test_it_asks_for_the_role_addresses_of_the_domain_with_the_key_in_a_header():
    found, [request] = ask(replying(200, {"data": {"emails": [entry("Info@Smile.com.au")]}}))

    assert (request.method, str(request.url.copy_with(query=None))) == ("GET", hunter.URL)
    assert dict(request.url.params) == {"domain": "smile.com.au", "type": "generic", "limit": "10"}
    assert request.headers["X-API-KEY"] == KEY and KEY not in str(request.url)
    assert [(v.value, v.source, v.kind, v.fetched_at) for v in found] == [("info@smile.com.au", "hunter", "generic", NOW.date())]


def test_only_addresses_at_or_above_the_accepted_confidence_are_returned_and_no_named_person():
    emails = [
        entry("info@smile.com.au", 70),
        entry("office@smile.com.au", 69),
        entry("jane.smith@smile.com.au", 99, kind="personal"),
        entry("hello@smile.com.au", None),
        {"type": "generic", "confidence": 99},
        "not an entry",
    ]
    found, _ = ask(replying(200, {"data": {"emails": emails}}))
    assert [v.value for v in found] == ["info@smile.com.au"]


@pytest.mark.parametrize("body", [{"data": {"emails": []}}, {"data": {}}, {"data": None}, {}])
def test_a_domain_hunter_knows_nothing_for_is_an_empty_answer(body):
    assert ask(replying(200, body))[0] == []


@pytest.mark.parametrize("status", [401, hunter.UNVERIFIED_QUOTA_USED_UP])
def test_a_refused_key_or_a_used_up_plan_is_a_rejection_that_names_no_key(status):
    with pytest.raises(SourceRejected) as refused:
        ask(replying(status, {"errors": [{"id": "authentication_failed", "code": status, "details": f"key {KEY}"}]}))
    assert "authentication_failed" in str(refused.value) and KEY not in str(refused.value)


@pytest.mark.parametrize(("status", "retry"), [(hunter.UNVERIFIED_RATE_LIMITED, True), (503, True), (400, False), (451, False)])
def test_other_failures_are_errors_marked_for_retry_or_not(status, retry):
    with pytest.raises(SourceError) as failed:
        ask(replying(status, {"errors": [{"id": "wrong_params"}]}))
    assert failed.value.retry is retry


def test_a_timeout_a_lost_connection_and_a_body_that_is_not_json_are_errors_without_the_request():
    def slow(request):
        raise httpx.ReadTimeout("slow", request=request)

    def gone(request):
        raise httpx.ConnectError("gone", request=request)

    for handler, retry in ((slow, True), (gone, True), (lambda request: httpx.Response(200, text="<html>"), False)):
        with pytest.raises(SourceError) as failed:
            ask(handler)
        assert failed.value.retry is retry and KEY not in str(failed.value) and "smile" not in str(failed.value)


def test_the_declaration_is_a_platform_key_finder_that_ships_off_and_has_never_met_hunter():
    spec = hunter.SPEC
    assert spec.capabilities == {Capability.FIND_EMAIL} and spec.credential.env_var == "PROSPEKTOR_HUNTER_API_KEY"
    assert (spec.credential.scope, spec.data_scope, spec.cost.billed_to) == ("platform", "shared", "platform")
    assert (spec.default_enabled, spec.verified, spec.licence.resale) == (False, False, "unconfirmed")
    # Under the documented 15 requests a second and 500 a minute.
    assert spec.rate_limit.requests_per_second <= 500 / 60
    assert HunterFinder.returns_role_addresses and hunter.LIMIT == 10
