"""ZeroBounce, NeverBounce and the verifier chain, against fakes of the documented endpoints. No vendor is called."""

import asyncio

import httpx
import pytest

from prospektor.pipeline.verification import EmailChecker
from prospektor.verify import chain, neverbounce, zerobounce
from prospektor.verify.chain import Verdict, VerifierChain, build_verifier, configured, make_verifier
from prospektor.verify.millionverifier import MillionVerifier
from prospektor.verify.neverbounce import NeverBounce
from prospektor.verify.provider import MissingVerifierKey, VerifierError, VerifierRejected
from prospektor.verify.zerobounce import ZeroBounce


def client(handler, sent=None):
    def respond(request: httpx.Request) -> httpx.Response:
        if sent is not None:
            sent.append(request)
        return handler(request)

    return httpx.AsyncClient(transport=httpx.MockTransport(respond))


def zb(status, sub_status="", http_status=200, **extra):
    # The documented example answer, trimmed to the fields read.
    body = {"address": "info@smile.com.au", "status": status, "sub_status": sub_status, "free_email": False,
            "mx_found": "true", "processed_at": "2026-06-18 07:05:00.033"}  # fmt: skip
    return lambda request: httpx.Response(http_status, json=body | extra)


def nb(body, http_status=200):
    return lambda request: httpx.Response(http_status, json=body)


def verify(verifier, email="info@smile.com.au"):
    async def go():
        try:
            return await verifier.verify(email)
        finally:
            await verifier.aclose()

    return asyncio.run(go())


# --- ZeroBounce ---


def test_zerobounce_sends_the_key_and_address_as_documented_and_reads_valid_as_ok():
    sent: list[httpx.Request] = []
    assert verify(ZeroBounce("zb-key", client(zb("valid"), sent))) == "ok"
    params = sent[0].url.params
    assert str(sent[0].url).startswith(zerobounce.URL)
    assert (params["api_key"], params["email"], params["timeout"]) == ("zb-key", "info@smile.com.au", "15")


@pytest.mark.parametrize(
    ("status", "sub_status", "ours"),
    [
        ("catch-all", "", "catch_all"), ("invalid", "mailbox_not_found", "invalid"), ("unknown", "greylisted", "unknown"),
        ("do_not_mail", "disposable", "disposable"), ("do_not_mail", "role_based", "ok"),
        ("do_not_mail", "toxic", "invalid"), ("spamtrap", "", "invalid"), ("valid", "role_based_accept_all", "catch_all"),
    ],
)  # fmt: skip
def test_zerobounce_statuses_map_onto_ours(status, sub_status, ours):
    assert verify(ZeroBounce("k", client(zb(status, sub_status)))) == ours


def test_zerobounce_reads_a_bad_key_or_an_empty_balance_as_a_refusal_and_a_429_as_worth_a_retry():
    body = {"error": "Invalid API Key or your account ran out of credits"}
    with pytest.raises(VerifierRejected):
        verify(ZeroBounce("k", client(nb(body))))
    with pytest.raises(VerifierError) as busy:
        verify(ZeroBounce("k", client(nb({}, http_status=429))))
    assert busy.value.retry and "k" not in str(busy.value)
    with pytest.raises(VerifierError):
        verify(ZeroBounce("k", client(zb("brand_new_status"))))


# --- NeverBounce ---


def test_neverbounce_sends_the_key_and_address_and_maps_its_results():
    sent: list[httpx.Request] = []
    answer = {"status": "success", "result": "valid", "flags": ["has_dns", "has_dns_mx"], "suggested_correction": "",
              "execution_time": 499}  # fmt: skip
    assert verify(NeverBounce("nb-key", client(nb(answer), sent))) == "ok"
    assert str(sent[0].url).startswith(neverbounce.URL) and sent[0].url.params["key"] == "nb-key"
    for result, ours in (("catchall", "catch_all"), ("invalid", "invalid"), ("disposable", "disposable"), ("unknown", "unknown")):
        assert verify(NeverBounce("k", client(nb(answer | {"result": result})))) == ours


def test_neverbounce_failures_come_as_http_200_with_a_status():
    with pytest.raises(VerifierRejected):
        verify(NeverBounce("k", client(nb({"status": "auth_failure", "message": "Invalid API key"}))))
    with pytest.raises(VerifierError) as throttled:
        verify(NeverBounce("k", client(nb({"status": "throttle_triggered", "message": "slow down"}))))
    assert throttled.value.retry
    with pytest.raises(VerifierError) as general:
        verify(NeverBounce("k", client(nb({"status": "general_failure", "message": "Missing required parameter"}))))
    assert not general.value.retry and not isinstance(general.value, VerifierRejected)


# --- the chain ---


class Fake:
    def __init__(self, name, *answers):
        self.name = name
        self.answers = list(answers)
        self.asked: list[str] = []
        self.closed = False

    async def verify(self, email):
        self.asked.append(email)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def aclose(self):
        self.closed = True


def decide(verifier, email="info@smile.com.au"):
    return asyncio.run(verifier.decide(email))


def test_the_first_decisive_answer_ends_the_chain_and_names_its_verifier():
    first, second = Fake("millionverifier", "invalid"), Fake("zerobounce", "ok")
    assert decide(VerifierChain([first, second])) == Verdict(status="invalid", verifier="millionverifier")
    assert second.asked == []


def test_unknown_and_catch_all_hand_over_to_the_next_and_the_best_open_answer_is_kept():
    first, second, third = Fake("millionverifier", "unknown"), Fake("zerobounce", "ok"), Fake("neverbounce", "ok")
    assert decide(VerifierChain([first, second, third])) == Verdict(status="ok", verifier="zerobounce")
    assert third.asked == []
    open_only = VerifierChain([Fake("millionverifier", "unknown"), Fake("zerobounce", "catch_all")])
    assert decide(open_only) == Verdict(status="catch_all", verifier="zerobounce")


def test_an_error_hands_over_and_a_refused_key_is_never_asked_again():
    refusing = Fake("millionverifier", VerifierRejected("insufficient credits"))
    failing = Fake("zerobounce", VerifierError("HTTP 503", retry=True))
    last = Fake("neverbounce", "ok")
    links = VerifierChain([refusing, failing, last])
    assert decide(links) == Verdict(status="ok", verifier="neverbounce")
    assert decide(links, "sales@smile.com.au").verifier == "neverbounce"
    assert len(refusing.asked) == 1 and len(failing.asked) == 2
    assert links.refused == {"millionverifier": "insufficient credits"}


def test_when_every_verifier_refuses_the_chain_refuses_and_when_all_fail_it_fails():
    with pytest.raises(VerifierRejected):
        decide(VerifierChain([Fake("a", VerifierRejected("no")), Fake("b", VerifierRejected("no"))]))
    with pytest.raises(VerifierError) as failed:
        decide(VerifierChain([Fake("a", VerifierError("x", retry=True))]))
    assert failed.value.retry


def test_the_checker_records_and_caches_under_the_verifier_that_decided():
    class Cache:
        def __init__(self):
            self.put_by: list[tuple[str, str, str]] = []

        async def get(self, email):
            return None

        async def put(self, email, provider, status):
            self.put_by.append((email, provider, status))

    cache = Cache()
    checker = EmailChecker(VerifierChain([Fake("millionverifier", "unknown"), Fake("zerobounce", "invalid")]), cache)
    checked = asyncio.run(checker.check("info@smile.com.au"))
    assert (checked.status, checked.origin, checked.verifier) == ("invalid", "verifier", "zerobounce")
    assert cache.put_by == [("info@smile.com.au", "zerobounce", "invalid")]


# --- which verifiers the environment configures ---


def names(verifier):
    if verifier is None:
        return None
    return [link.name for link in verifier.links] if isinstance(verifier, VerifierChain) else [verifier.name]


def test_auto_takes_every_verifier_with_a_key_cheapest_first(monkeypatch):
    assert build_verifier() is None
    monkeypatch.setenv("NEVERBOUNCE_API_KEY", "n")
    assert names(build_verifier()) == ["neverbounce"]
    monkeypatch.setenv("PROSPEKTOR_ZEROBOUNCE_API_KEY", "z")
    monkeypatch.setenv("MILLIONVERIFIER_API_KEY", "m")  # v1's name still works
    assert names(build_verifier()) == ["millionverifier", "zerobounce", "neverbounce"]
    monkeypatch.setenv("PROSPEKTOR_MILLIONVERIFIER_API_KEY", "pm")
    assert configured()[0] == (MillionVerifier, "pm")  # the prefixed name wins


def test_an_explicit_list_picks_the_verifiers_and_their_order(monkeypatch):
    for name in ("MILLIONVERIFIER_API_KEY", "PROSPEKTOR_ZEROBOUNCE_API_KEY", "PROSPEKTOR_NEVERBOUNCE_API_KEY"):
        monkeypatch.setenv(name, "k")
    monkeypatch.setenv(chain.VERIFIERS_ENV, "neverbounce, zerobounce")
    assert names(build_verifier()) == ["neverbounce", "zerobounce"]
    monkeypatch.setenv(chain.VERIFIERS_ENV, "zerobounce")
    assert names(build_verifier()) == ["zerobounce"]  # one alone is not wrapped


def test_make_verifier_names_every_key_it_reads_when_none_is_set():
    with pytest.raises(MissingVerifierKey) as missing:
        make_verifier()
    for name in ("MILLIONVERIFIER_API_KEY", "ZEROBOUNCE_API_KEY", "NEVERBOUNCE_API_KEY"):
        assert name in str(missing.value)
