import asyncio
import time

import httpx
import pytest

from prospektor.core.models import Contact, Lead
from prospektor.verify.cache import VerifyCache
from prospektor.verify.chain import make_verifier
from prospektor.verify.millionverifier import URL, MillionVerifier
from prospektor.verify.provider import MissingVerifierKey, VerifierError, VerifierRejected
from prospektor.verify.run import only_accepted, verify_leads


def answer(result="ok", error="", **extra):
    codes = {"ok": 1, "catch_all": 2, "unknown": 3, "error": 4, "disposable": 5, "invalid": 6}
    body = {"email": "a@b.com", "quality": "good", "result": result, "resultcode": codes.get(result, 0),
            "subresult": "ok", "free": False, "role": True, "didyoumean": "", "credits": 99,
            "executiontime": 1, "error": error, "livemode": True}  # fmt: skip
    return httpx.Response(200, json=body | extra)


def verifier_for(handler, calls=None):
    """A MillionVerifier whose HTTP goes to handler(email) instead of the network."""

    def respond(request: httpx.Request) -> httpx.Response:
        assert str(request.url).startswith(URL)
        assert request.url.params["api"] == "secret"
        if calls is not None:
            calls.append(request.url.params["email"])
        return handler(request.url.params["email"])

    return MillionVerifier("secret", httpx.AsyncClient(transport=httpx.MockTransport(respond)))


def lead(*emails, id="1"):
    return Lead(id=id, name="Smile Dental", lat=0, lng=0, emails=[Contact(value=email) for email in emails])


def run(leads, verifier, cache, messages=None):
    on_status = messages.append if messages is not None else lambda message: None
    return asyncio.run(verify_leads(leads, verifier, cache, on_status=on_status, retry_delay=0))


@pytest.fixture
def cache(tmp_path):
    cache = VerifyCache(tmp_path / "verify.sqlite")
    yield cache
    cache.close()


@pytest.mark.parametrize("result", ["ok", "catch_all", "invalid", "disposable", "unknown"])
def test_results_are_passed_through(result):
    assert asyncio.run(verifier_for(lambda email: answer(result)).verify("info@smile.com.au")) == result


def test_failures_raise_without_leaking_the_key():
    def check(handler) -> VerifierError:
        with pytest.raises(VerifierError) as caught:
            asyncio.run(verifier_for(handler).verify("info@smile.com.au"))
        assert "secret" not in str(caught.value)
        return caught.value

    def timeout(email):
        raise httpx.ConnectTimeout("timed out")

    assert check(timeout).retry
    assert check(lambda email: httpx.Response(503)).retry
    assert check(lambda email: httpx.Response(429)).retry
    assert check(lambda email: answer("error")).retry
    assert not check(lambda email: answer("something_new")).retry
    assert not check(lambda email: httpx.Response(200, text="<html>")).retry
    assert isinstance(check(lambda email: answer("error", error="Invalid apikey")), VerifierRejected)
    assert isinstance(check(lambda email: answer("error", error="Insufficient credits")), VerifierRejected)


def test_statuses_are_recorded_and_each_address_is_asked_once(cache):
    calls, messages = [], []
    results = {"info@smile.com.au": "ok", "old@smile.com.au": "invalid", "any@smile.com.au": "catch_all"}
    verifier = verifier_for(lambda email: answer(results[email]), calls)
    leads = [lead("info@smile.com.au", "old@smile.com.au"), lead("info@smile.com.au", "any@smile.com.au", id="2")]

    verified, stats = run(leads, verifier, cache, messages)
    assert [[e.verification for e in each.emails] for each in verified] == [["ok", "invalid"], ["ok", "catch_all"]]
    assert sorted(calls) == sorted(results)
    assert (stats.looked_up, stats.cached, stats.failed) == (3, 0, 0)
    assert messages == ["Verifying 3 email addresses (0 already verified)...", "Verified 3 addresses, 0 more from cache"]
    # Nothing is dropped unless asked.
    assert [[e.value for e in each.emails] for each in only_accepted(verified)] == [
        ["info@smile.com.au"],
        ["info@smile.com.au"],
    ]


def test_second_run_is_answered_from_the_cache_until_it_expires(cache):
    calls = []
    verifier = verifier_for(lambda email: answer("ok"), calls)
    run([lead("info@smile.com.au")], verifier, cache)
    verified, stats = run([lead("info@smile.com.au")], verifier, cache)
    assert len(calls) == 1 and (stats.looked_up, stats.cached) == (0, 1)
    assert verified[0].emails[0].verification == "ok"

    assert cache.get("info@smile.com.au", max_age_days=30) == "ok"
    cache._db.execute("UPDATE verify SET checked_at = ?", (time.time() - 31 * 86400,))
    assert cache.get("info@smile.com.au") is None
    run([lead("info@smile.com.au")], verifier, cache)
    assert len(calls) == 2


def test_transient_error_is_retried_once(cache):
    calls = []

    def flaky(email):
        return httpx.Response(502) if len(calls) == 1 else answer("ok")

    verified, stats = run([lead("info@smile.com.au")], verifier_for(flaky, calls), cache)
    assert len(calls) == 2
    assert verified[0].emails[0].verification == "ok" and stats.failed == 0


def test_failed_lookup_marks_only_that_address_unknown_and_is_not_cached(cache):
    calls, messages = [], []

    def handler(email):
        return httpx.Response(500) if email.startswith("bad") else answer("ok")

    verifier = verifier_for(handler, calls)
    verified, stats = run([lead("bad@smile.com.au", "info@smile.com.au")], verifier, cache, messages)
    assert [e.verification for e in verified[0].emails] == ["unknown", "ok"]
    assert calls.count("bad@smile.com.au") == 2  # one retry, no more
    assert (stats.looked_up, stats.failed) == (1, 1)
    assert messages[-1] == "Verified 1 addresses, 0 more from cache; 1 lookups failed and are marked unknown"
    assert cache.get("bad@smile.com.au") is None and cache.get("info@smile.com.au") == "ok"


def test_provider_unknown_is_recorded_but_asked_again_next_run(cache):
    calls = []
    verifier = verifier_for(lambda email: answer("unknown"), calls)
    verified, stats = run([lead("info@smile.com.au")], verifier, cache)
    assert verified[0].emails[0].verification == "unknown" and stats.failed == 0
    run([lead("info@smile.com.au")], verifier, cache)
    assert len(calls) == 2


def test_rejected_account_stops_asking(cache):
    calls, messages = [], []
    verifier = verifier_for(lambda email: answer("error", error="Insufficient credits"), calls)
    addresses = [f"clinic{n}@smile.com.au" for n in range(40)]
    verified, stats = run([lead(*addresses)], verifier, cache, messages)
    assert {e.verification for e in verified[0].emails} == {"unknown"}
    assert len(calls) <= 10  # only the lookups already in flight
    assert (stats.looked_up, stats.failed) == (0, 40)
    assert "Insufficient credits" in messages[-2]


def test_missing_key(monkeypatch):
    monkeypatch.delenv("MILLIONVERIFIER_API_KEY", raising=False)
    with pytest.raises(MissingVerifierKey, match="MILLIONVERIFIER_API_KEY"):
        make_verifier()
    monkeypatch.setenv("MILLIONVERIFIER_API_KEY", "secret")
    verifier = make_verifier()
    assert verifier.name == "millionverifier"
    asyncio.run(verifier.aclose())
