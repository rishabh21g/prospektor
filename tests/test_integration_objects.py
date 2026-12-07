"""A lead as the objects a CRM holds, and the fields each is sent."""

from datetime import UTC, datetime

import pytest

from prospektor.core.models import Contact, Lead
from prospektor.integrations import mapping
from prospektor.integrations.objects import primary_email, primary_phone, to_records
from prospektor.integrations.provider import MappingRule

KEY = "overture:abc"
WHEN = datetime(2026, 10, 7, 12, 0, tzinfo=UTC)


def lead(**fields) -> Lead:
    return Lead(id="abc", name="Smile Dental", lat=-33.87, lng=151.21, domain="smile.com.au", **fields)


def crawled(value: str, **fields) -> Contact:
    return Contact(value=value, source="crawl", page="https://smile.com.au/contact", fetched="2026-10-01", **fields)


def values(of: Lead, record) -> dict:
    return mapping.source_values(of, record, lead_id="lead_1", search_id="srch_1", lead_url=None, synced_at=WHEN)


def test_a_shared_inbox_becomes_one_contact_with_no_name_invented():
    records = to_records(lead(emails=[crawled("Info@Smile.com.au", kind="generic")]), KEY, "role_contact")

    assert [(record.object_kind, record.object_key) for record in records] == [("company", ""), ("contact", "info@smile.com.au")]


def test_a_lead_with_no_email_is_a_company_only():
    assert [record.object_kind for record in to_records(lead(phones=[crawled("+61255509094")]), KEY, "role_contact")] == ["company"]


def test_the_primary_email_is_the_verified_person_over_the_first_seen_inbox():
    emails = [
        crawled("info@smile.com.au", kind="generic"),
        crawled("bad@smile.com.au", kind="personal", verification="invalid"),
        Contact(value="jo@smile.com.au", kind="personal", verification="ok"),
    ]

    assert primary_email(lead(emails=emails)).value == "jo@smile.com.au"
    assert [record.object_key for record in to_records(lead(emails=emails), KEY, "all_emails")[1:]] == ["jo@smile.com.au", "info@smile.com.au"]


def test_the_primary_phone_is_the_one_seen_on_the_site():
    phones = [Contact(value="+61200000000"), crawled("+61255509094")]

    assert primary_phone(lead(phones=phones)).value == "+61255509094"


def test_company_only_makes_no_contact_and_all_emails_stops_at_five():
    many = [crawled(f"a{index}@smile.com.au") for index in range(8)]

    assert len(to_records(lead(emails=many), KEY, "company_only")) == 1
    assert len(to_records(lead(emails=many), KEY, "all_emails")) == 6


def rule(source: str, target: str, kind: str = "company", **fields) -> MappingRule:
    return MappingRule(object_kind=kind, target_field=target, source_field=source, **fields)


def test_an_empty_value_is_left_out_so_a_push_never_blanks_a_field():
    company = to_records(lead(), KEY, "role_contact")[0]
    rules = [rule("name", "name"), rule("website", "website"), rule("phones", "phones", transform="join_semicolon")]

    assert mapping.build_payload(rules, company, values(lead(), company), first_push=True) == {"name": "Smile Dental"}


def test_first_push_only_fields_go_once_and_the_key_always_goes():
    company = to_records(lead(), KEY, "role_contact")[0]
    rules = [rule("prospektor_id", "prospektor_id", create_in_target=True), rule("name", "name", write_policy="first_push_only")]
    known = values(lead(), company)

    assert mapping.build_payload(rules, company, known, first_push=True) == {"prospektor_id": KEY, "name": "Smile Dental"}
    assert mapping.build_payload(rules, company, known, first_push=False) == {"prospektor_id": KEY}


def test_a_record_we_did_not_create_gets_only_our_own_fields():
    of = lead(emails=[crawled("info@smile.com.au", kind="generic")], icp_score=80)
    contact = to_records(of, KEY, "role_contact")[1]
    rules = [
        rule("email", "email", "contact"),
        rule("name", "company", "contact"),
        rule("icp_score", "prospektor_score", "contact", create_in_target=True),
    ]

    sent = mapping.build_payload(rules, contact, values(of, contact), first_push=True, own_only=True)

    assert sent == {"email": "info@smile.com.au", "prospektor_score": 80}


def test_the_hash_ignores_the_push_time_and_follows_a_changed_score():
    rules = [rule("icp_score", "score"), rule("synced_at", "synced_at"), rule("name", "name", write_policy="first_push_only")]
    company = to_records(lead(), KEY, "role_contact")[0]
    first = mapping.payload_hash(rules, company, values(lead(icp_score=50), company))
    later = mapping.source_values(lead(icp_score=50), company, lead_id="lead_1", search_id="srch_1", lead_url=None, synced_at=datetime(2027, 1, 1, tzinfo=UTC))

    assert mapping.payload_hash(rules, company, later) == first
    assert mapping.payload_hash(rules, company, values(lead(icp_score=51), company)) != first


@pytest.mark.parametrize(
    ("name", "value", "expected"),
    [
        ("join_semicolon", ["a", "b"], "a; b"),
        ("first", ["a", "b"], "a"),
        ("lowercase", "Info@X.com", "info@x.com"),
        ("e164", "+61 2 5550 9094", "+61255509094"),
        ("e164", "not a phone", None),
        ("truncate:3", "abcdef", "abc"),
        ("bool_yes_no", False, "no"),
        ("iso_date", "2026-10-01", "2026-10-01"),
        ("epoch_ms", "2026-10-01T00:00:00+00:00", 1790812800000),
        ("iso_date", "", None),
    ],
)
def test_transforms(name, value, expected):
    assert mapping.transform(name, value) == expected


def test_a_saved_mapping_is_checked():
    mapping.check([rule("name", "name"), MappingRule(object_kind="company", target_field="owner", constant_value="42")])
    for bad in (
        [rule("nope", "x")],
        [rule("name", "x", transform="reverse")],
        [rule("name", "x"), rule("domain", "x")],
        [MappingRule(object_kind="company", target_field="x")],
        [rule("prospektor_id", "prospektor_id", enabled=False)],
    ):
        with pytest.raises(mapping.InvalidMapping):
            mapping.check(bad)
