"""Local mode (the CLI and the MCP server) runs the finder and verifier waterfall on keys from the
environment, and nothing changes without them. Every vendor is a fake behind `httpx.MockTransport`."""

import csv
import json

import httpx
import pytest
from test_pipeline import fake_crawl, home  # noqa: F401  (fixture)

from prospektor.core.export import write_csv
from prospektor.core.pipeline import find_leads
from prospektor.core.suppression import Suppression
from prospektor.sources.live import anymailfinder, findymail
from prospektor.verify import millionverifier, zerobounce

SEARCH = dict(category="dentist", region="-33.8688,151.2093", radius_km=5, limit=1)
FOUND = "bookings@smile.com.au"
_RealClient = httpx.AsyncClient


@pytest.fixture
def vendors(monkeypatch):
    """Every HTTP client the run opens answers from these fakes, and the requests are kept."""
    sent: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        url = str(request.url)
        if url.startswith(anymailfinder.URL):
            body = {"email_status": "valid", "emails": [FOUND], "valid_emails": [FOUND], "credits_charged": 1}
            return httpx.Response(200, json=body)
        if url.startswith(findymail.URL):
            return httpx.Response(401, json={"message": "Unauthenticated."})
        if url.startswith(millionverifier.URL):
            return httpx.Response(200, json={"result": "unknown", "error": ""})
        if url.startswith(zerobounce.URL):
            return httpx.Response(200, json={"status": "valid", "sub_status": ""})
        return httpx.Response(404)

    def client(*args, **kwargs):
        kwargs.pop("transport", None)
        return _RealClient(*args, transport=httpx.MockTransport(answer), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", client)
    fake_crawl(monkeypatch)
    return sent


def _smile_without_an_address(home):  # noqa: F811
    # Overture's address for the first lead is suppressed, so the crawl leaves it with none.
    Suppression(home).add("info@smile.com.au")


def test_without_keys_no_finder_or_verifier_is_asked(home, vendors):  # noqa: F811
    _smile_without_an_address(home)
    result = find_leads(**SEARCH, home=home)
    assert [email.value for email in result.leads[0].emails] == []
    assert vendors == []


def test_with_keys_the_finders_and_verifiers_run_and_each_address_names_its_providers(
    home, vendors, monkeypatch, tmp_path  # noqa: F811
):
    _smile_without_an_address(home)
    monkeypatch.setenv("PROSPEKTOR_ANYMAILFINDER_API_KEY", "amf")
    monkeypatch.setenv("MILLIONVERIFIER_API_KEY", "mv")
    monkeypatch.setenv("PROSPEKTOR_ZEROBOUNCE_API_KEY", "zb")
    messages: list[str] = []

    result = find_leads(**SEARCH, home=home, on_status=messages.append)

    [email] = result.leads[0].emails
    assert (email.value, email.source, email.verification, email.verified_by) == (FOUND, "anymailfinder", "ok", "zerobounce")
    # MillionVerifier is cheaper so it is asked first; its `unknown` hands the address on to ZeroBounce.
    hosts = [request.url.host for request in vendors]
    assert hosts == ["api.anymailfinder.com", "api.millionverifier.com", "api.zerobounce.net"]
    assert "Email finders, in the order they are asked: anymailfinder" in messages

    out = tmp_path / "leads.csv"
    write_csv(result.leads, out)
    [row] = list(csv.DictReader(out.open(encoding="utf-8")))
    assert (row["emails"], row["email_sources"], row["email_verified_by"]) == (FOUND, "anymailfinder", "zerobounce")


def test_a_refused_finder_hands_over_to_the_next_and_is_reported(home, vendors, monkeypatch):  # noqa: F811
    _smile_without_an_address(home)
    monkeypatch.setenv("PROSPEKTOR_FINDYMAIL_API_KEY", "fm")
    monkeypatch.setenv("PROSPEKTOR_ANYMAILFINDER_API_KEY", "amf")
    monkeypatch.setenv("PROSPEKTOR_EMAIL_FINDERS", "findymail,anymailfinder")
    monkeypatch.setenv("PROSPEKTOR_ZEROBOUNCE_API_KEY", "zb")
    events = []

    result = find_leads(**SEARCH, home=home, include_personal=True, on_event=events.append)

    assert [email.source for email in result.leads[0].emails] == ["anymailfinder"]
    skipped = [event for event in events if event.type == "source.skipped"]
    assert [event.source for event in skipped] == ["findymail"]


def test_finders_without_a_verifier_key_are_skipped_and_say_so(home, vendors, monkeypatch):  # noqa: F811
    _smile_without_an_address(home)
    monkeypatch.setenv("PROSPEKTOR_ANYMAILFINDER_API_KEY", "amf")
    messages: list[str] = []
    result = find_leads(**SEARCH, home=home, on_status=messages.append)
    assert result.leads[0].emails == [] and vendors == []
    assert any("no verifier key is set" in message for message in messages)


def test_the_json_output_carries_the_verifier(home, vendors, monkeypatch, tmp_path):  # noqa: F811
    from prospektor.core.export import write_json

    _smile_without_an_address(home)
    monkeypatch.setenv("PROSPEKTOR_ANYMAILFINDER_API_KEY", "amf")
    monkeypatch.setenv("PROSPEKTOR_ZEROBOUNCE_API_KEY", "zb")
    out = tmp_path / "leads.json"
    write_json(find_leads(**SEARCH, home=home).leads, out)
    [email] = json.loads(out.read_text())[0]["emails"]
    assert (email["source"], email["verified_by"]) == ("anymailfinder", "zerobounce")
