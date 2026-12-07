"""A domain's mail profile from its DNS records: pure classification, and a lookup that never calls an unanswered question "absent"."""

import pytest

from prospektor.core.models import MailProfile
from prospektor.crawl import mail_infra
from prospektor.crawl.mail_infra import classify

GOOGLE_MX = ["aspmx.l.google.com.", "alt1.aspmx.l.google.com."]


def test_google_workspace_with_a_dedicated_sender_and_a_strict_policy():
    profile = classify(GOOGLE_MX, ["some-verification=abc", "v=spf1 include:_spf.google.com include:sendgrid.net ~all"], ["v=DMARC1; p=reject; rua=mailto:d@x.com"])

    assert profile == MailProfile(provider="google", provider_name="Google Workspace", spf=True, dmarc="reject", sender="SendGrid")


def test_microsoft_365_names_itself_as_the_sender_when_no_platform_is_used():
    profile = classify(["acme-co-uk.mail.protection.outlook.com"], ["v=spf1 include:spf.protection.outlook.com -all"], [])

    assert (profile.provider, profile.provider_name, profile.sender, profile.dmarc) == ("microsoft", "Microsoft 365", "Microsoft 365", None)


def test_an_unknown_mail_host_is_named_by_its_operators_domain():
    profile = classify(["mxa-canary.global.inbound.cf-emailsecurity.net"], [], [])

    assert (profile.provider, profile.provider_name, profile.spf) == ("other", "cf-emailsecurity.net", False)


def test_a_domain_with_no_mail_server_takes_no_mail():
    assert classify([], ["v=spf1 -all"], []) == MailProfile(provider="none", spf=True)


@pytest.mark.parametrize(
    ("record", "policy"),
    [("v=DMARC1; p=none", "none"), ("v=DMARC1;p=QUARANTINE;pct=50", "quarantine"), ("p=reject", None), ("v=DMARC1; p=sometimes", None)],
)
def test_the_dmarc_policy_is_read_only_from_a_valid_record(record, policy):
    assert classify(GOOGLE_MX, [], [record]).dmarc == policy


def answers(found: dict[tuple[str, str], list[str] | None]):
    async def records(name: str, kind: str):
        return found[name, kind]

    return records


@pytest.mark.asyncio
async def test_lookup_asks_three_questions_and_classifies_the_answers(monkeypatch):
    found = {("acme.com", "MX"): GOOGLE_MX, ("acme.com", "TXT"): ["v=spf1 include:_spf.google.com ~all"], ("_dmarc.acme.com", "TXT"): []}
    monkeypatch.setattr(mail_infra, "_records", answers(found))

    assert await mail_infra.lookup("acme.com") == MailProfile(provider="google", provider_name="Google Workspace", spf=True, sender="Google Workspace")


@pytest.mark.asyncio
async def test_a_question_dns_did_not_answer_makes_the_profile_unknown_not_empty(monkeypatch):
    found = {("acme.com", "MX"): GOOGLE_MX, ("acme.com", "TXT"): None, ("_dmarc.acme.com", "TXT"): []}
    monkeypatch.setattr(mail_infra, "_records", answers(found))

    assert await mail_infra.lookup("acme.com") is None


# In the pipeline: enrich looks the profile up and the stores keep it

import asyncio  # noqa: E402

from test_stages import SEARCH, dataset_lead, stored, with_leads  # noqa: E402

from prospektor.core.export_file import mail_cells  # noqa: E402
from prospektor.core.models import Contact  # noqa: E402
from prospektor.pipeline.stages.enrich import enrich, mail_domain  # noqa: E402

GOOGLE = MailProfile(provider="google", provider_name="Google Workspace", spf=True, dmarc="reject")


def looking_up(profile, asked: list[str]):
    async def look_up(domain: str):
        asked.append(domain)
        return profile

    return look_up


def test_enrich_stores_the_mail_profile_of_the_leads_own_domain(tmp_path):
    asked: list[str] = []
    ports = with_leads(tmp_path, dataset_lead(), dataset_lead("2", emails=[]), mail_profile=looking_up(GOOGLE, asked))

    asyncio.run(enrich(SEARCH, "1", ports))
    asyncio.run(enrich(SEARCH, "2", ports))

    assert asked == ["smile.com.au"]
    assert stored(ports).mail == GOOGLE
    # A lead with no address is not enriched, so nothing is asked about it.
    assert stored(ports, "2").mail is None


def test_an_unanswered_lookup_and_a_search_without_a_crawl_leave_the_profile_empty(tmp_path):
    asked: list[str] = []
    ports = with_leads(tmp_path, dataset_lead(), mail_profile=looking_up(None, asked))

    asyncio.run(enrich(SEARCH, "1", ports))
    asyncio.run(enrich(SEARCH.model_copy(update={"crawl": False}), "1", ports))

    assert asked == ["smile.com.au"] and stored(ports).mail is None


def test_a_lead_on_a_shared_host_is_judged_by_its_first_address_of_its_own():
    on_facebook = dataset_lead(domain=None, emails=[Contact(value="smile@gmail.com"), Contact(value="jo@SmileDental.com.au")])

    assert mail_domain(on_facebook) == "smiledental.com.au"
    assert mail_domain(dataset_lead(domain=None, emails=[Contact(value="smile@gmail.com")])) is None


def test_the_csv_cells_are_blank_until_the_mail_was_looked_up():
    assert mail_cells(None) == {"mail_provider": None, "mail_spf": None, "mail_dmarc": None, "mail_sender": None}
    assert mail_cells(GOOGLE) == {"mail_provider": "Google Workspace", "mail_spf": "yes", "mail_dmarc": "reject", "mail_sender": None}
    assert mail_cells(MailProfile(provider="none"))["mail_provider"] == "none"


@pytest.mark.asyncio
async def test_servers_that_fail_are_asked_again_and_are_never_read_as_no_record(monkeypatch):
    import dns.resolver

    calls: list[str] = []

    async def resolve(name, kind, lifetime, tcp=False):
        calls.append(kind)
        raise dns.resolver.NoNameservers()

    monkeypatch.setattr(mail_infra.dns.asyncresolver, "resolve", resolve)

    assert await mail_infra._records("acme.com", "TXT") is None
    assert calls == ["TXT", "TXT"]


@pytest.mark.asyncio
async def test_a_name_without_the_record_is_an_empty_answer(monkeypatch):
    import dns.resolver

    asked: list[tuple[str, bool]] = []

    async def resolve(name, kind, lifetime, tcp=False):
        asked.append((kind, tcp))
        raise dns.resolver.NoAnswer()

    monkeypatch.setattr(mail_infra.dns.asyncresolver, "resolve", resolve)

    assert await mail_infra._records("acme.com", "MX") == []
    assert await mail_infra._records("acme.com", "TXT") == []
    # An empty TXT answer over UDP is checked once over TCP before it is believed.
    assert asked == [("MX", False), ("TXT", False), ("TXT", True)]
