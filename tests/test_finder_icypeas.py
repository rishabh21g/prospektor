"""Icypeas' Domain Scan client against a fake of the documented endpoints. Icypeas itself is never called."""

import asyncio
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from prospektor.sources.base import CallContext
from prospektor.sources.budget import Budget
from prospektor.sources.errors import SourceError, SourceRejected
from prospektor.sources.live import icypeas
from prospektor.sources.live.icypeas import IcypeasFinder
from prospektor.sources.spec import Capability, spec_problems

KEY = "icypeas-test-key"
NOW = datetime(2026, 10, 8, tzinfo=UTC)
SCAN = "p_gfS5EB4liCGm90KDFC"


def item(status, *emails):
    """A search item in the shape of the documented notification payload."""
    listed = [{"email": email, "certainty": certainty, "mxProvider": "google"} for email, certainty in emails]
    return {"_id": SCAN, "status": status, "results": {"emails": listed, "phones": []}}


class FakeIcypeas:
    """Starts a scan as `NONE`, then answers each read with the next of `reads`."""

    def __init__(self, *reads, start=None):
        self.reads = list(reads)
        self.start = start or httpx.Response(200, json={"success": True, "item": {"status": "NONE", "_id": SCAN}})
        self.sent: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.sent.append(request)
        if str(request.url) == icypeas.START_URL:
            return self.start
        answer = self.reads.pop(0)
        return answer if isinstance(answer, httpx.Response) else httpx.Response(200, json={"success": True, "items": [answer]})


def ask(fake, domain="smile.com.au"):
    """One find through a mocked transport. Returns the addresses and the waits between reads."""
    waits: list[float] = []

    async def sleep(seconds):
        waits.append(seconds)

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(fake)) as http:
            ctx = CallContext(
                org_id="org_1", search_id="srch_1", budget=Budget("icypeas"), deadline=NOW + timedelta(minutes=3), http=http
            )
            return await IcypeasFinder(KEY, now=lambda: NOW, sleep=sleep).find(domain, ctx)

    return asyncio.run(go()), waits


def test_a_scan_is_started_then_read_until_it_is_done_with_the_bare_key_as_authorization():
    fake = FakeIcypeas(item("IN_PROGRESS"), item("DEBITED", ("Contact@Smile.com.au", "ultra_sure")))
    found, waits = ask(fake)

    start, first, second = fake.sent
    assert (start.method, str(start.url), json.loads(start.content)) == ("POST", icypeas.START_URL, {"domainOrCompany": "smile.com.au"})
    assert [str(read.url) for read in (first, second)] == [icypeas.READ_URL] * 2
    assert json.loads(first.content) == {"id": SCAN}
    assert {request.headers["Authorization"] for request in fake.sent} == {KEY}
    assert waits == list(icypeas.UNVERIFIED_POLL_DELAYS_S[:2])
    assert [(v.value, v.source, v.fetched_at) for v in found] == [("contact@smile.com.au", "icypeas", NOW.date())]


def test_only_addresses_icypeas_is_sure_or_probably_sure_of_are_returned():
    emails = [
        ("info@smile.com.au", "very_sure"),
        ("admin@smile.com.au", "probable"),
        ("sales@smile.com.au", "not_found"),
        ("jobs@smile.com.au", "undeliverable"),
        ("hr@smile.com.au", None),
    ]
    found, _ = ask(FakeIcypeas(item("FOUND", *emails)))
    assert [v.value for v in found] == ["info@smile.com.au", "admin@smile.com.au"]


@pytest.mark.parametrize("status", ["NOT_FOUND", "DEBITED_NOT_FOUND", "BAD_INPUT"])
def test_a_domain_with_nothing_to_find_is_an_empty_answer(status):
    assert ask(FakeIcypeas(item(status)))[0] == []


def test_a_scan_already_finished_when_it_starts_is_not_read():
    done = httpx.Response(200, json={"success": True, "item": item("FOUND", ("info@smile.com.au", "ultra_sure"))})
    fake = FakeIcypeas(start=done)
    found, waits = ask(fake)
    assert [v.value for v in found] == ["info@smile.com.au"] and waits == [] and len(fake.sent) == 1


def test_a_scan_still_pending_after_the_last_wait_is_given_up_to_be_asked_again():
    polls = len(icypeas.UNVERIFIED_POLL_DELAYS_S)
    fake = FakeIcypeas(*[item("IN_PROGRESS")] * polls)
    with pytest.raises(SourceError) as failed:
        ask(fake)
    assert failed.value.retry and len(fake.sent) == 1 + polls


def test_an_account_out_of_credits_or_a_refused_key_is_a_rejection_that_names_no_key():
    for fake in (FakeIcypeas(item("INSUFFICIENT_FUNDS")), FakeIcypeas(start=httpx.Response(401, json={"success": False}))):
        with pytest.raises(SourceRejected) as refused:
            ask(fake)
        assert KEY not in str(refused.value)


@pytest.mark.parametrize(
    ("answer", "retry"),
    [
        (httpx.Response(429, json={}), True),
        (httpx.Response(502, text="bad gateway"), True),
        (httpx.Response(200, json={"success": False, "validationErrors": []}), False),
        (httpx.Response(200, json={"success": True, "items": []}), False),
        (httpx.Response(200, json={"success": True}), False),
        (httpx.Response(200, text="<html>"), False),
        (item("ABORTED"), False),
    ],
)
def test_other_failures_are_errors_marked_for_retry_or_not(answer, retry):
    with pytest.raises(SourceError) as failed:
        ask(FakeIcypeas(answer))
    assert failed.value.retry is retry and KEY not in str(failed.value)


def test_the_declaration_is_a_platform_key_finder_whose_gate_keeps_reads_inside_their_limit():
    spec = icypeas.SPEC
    assert spec_problems(spec) == []
    assert spec.capabilities == {Capability.FIND_EMAIL} and spec.credential.env_var == "PROSPEKTOR_ICYPEAS_API_KEY"
    assert (spec.credential.scope, spec.data_scope, spec.licence.resale) == ("platform", "shared", "allowed")
    assert (spec.default_enabled, spec.verified) == (True, False)
    # Every find the gate lets through may read as many times as there are waits.
    reads_a_minute = spec.rate_limit.requests_per_second * 60 * len(icypeas.UNVERIFIED_POLL_DELAYS_S)
    assert reads_a_minute <= icypeas.READS_PER_MINUTE
    assert IcypeasFinder.returns_role_addresses
