from prospektor.core.merge import drop_sibling_branches, merge_site
from prospektor.core.models import Contact, Found, Lead, SiteResult

URL = "http://smile.com.au"


def lead(**fields):
    defaults = dict(id="1", name="Smile Dental", lat=0, lng=0, website=URL, domain="smile.com.au", country="AU",
                    postcode="2150", locality="Parramatta")  # fmt: skip
    return Lead(**{**defaults, **fields})


def email(value, method="mailto", **near):
    return Found(value=value, page=URL + "/contact", method=method, **near)


def site(emails=(), phones=()):
    return SiteResult(url=URL, status="ok", emails=list(emails), phones=list(phones), pages=2, fetched="2026-10-01")


def test_overture_values_seen_on_site_are_confirmed():
    merged = merge_site(
        lead(emails=[Contact(value="info@smile.com.au")], phones=[Contact(value="+61255509094")]),
        site(emails=[email("info@smile.com.au")], phones=[Found(value="(02) 5550 9094", page=URL, method="tel")]),
    )
    assert merged.emails[0].confirmed and merged.phones[0].confirmed
    assert len(merged.emails) == len(merged.phones) == 1


def test_new_values_are_added_with_their_page():
    merged = merge_site(lead(), site(emails=[email("reception@smile.com.au")]))
    added = merged.emails[0]
    assert (added.value, added.source, added.page, added.kind) == (
        "reception@smile.com.au", "crawl", URL + "/contact", "generic")  # fmt: skip
    assert merged.crawl_status == "ok"


def test_fetched_is_the_crawl_date_for_crawled_and_confirmed_values():
    release = "2026-09-23"
    merged = merge_site(
        lead(
            emails=[Contact(value="info@smile.com.au", fetched=release), Contact(value="old@smile.com.au", fetched=release)],
            phones=[Contact(value="+61255509094", fetched=release)],
        ),
        site(emails=[email("info@smile.com.au"), email("reception@smile.com.au")],
             phones=[Found(value="(02) 5550 9094", page=URL, method="tel"), Found(value="02 5550 9000", page=URL, method="tel")]),
    )  # fmt: skip
    assert [(e.value.partition("@")[0], e.fetched) for e in merged.emails] == [
        ("info", "2026-10-01"),  # in Overture, confirmed on the site
        ("old", release),  # only in Overture
        ("reception", "2026-10-01"),  # found by the crawl
    ]
    assert [p.fetched for p in merged.phones] == ["2026-10-01", "2026-10-01"]


def test_site_result_is_stamped_with_the_day_it_was_made():
    from datetime import date

    made = SiteResult(url=URL, status="ok")
    assert made.fetched == date.today().isoformat()
    assert SiteResult.model_validate_json(site().model_dump_json()).fetched == "2026-10-01"


def test_third_party_addresses_are_dropped():
    merged = merge_site(lead(), site(emails=[email("hello@webagency.com"), email("smile@gmail.com", "text")]))
    assert [e.value for e in merged.emails] == ["smile@gmail.com"]


def test_address_on_the_domain_the_site_redirected_to_is_kept():
    moved = Found(value="info@newsmile.com.au", page="https://newsmile.com.au/contact", method="mailto")
    assert [e.value for e in merge_site(lead(), site(emails=[moved])).emails] == ["info@newsmile.com.au"]


def test_directory_page_keeps_only_the_matching_branch():
    branches = [email(f"{town}@smile.com.au", "jsonld") for town in ("bondi", "manly", "ryde", "parramatta")]
    merged = merge_site(lead(), site(emails=branches))
    assert [e.value for e in merged.emails] == ["parramatta@smile.com.au"]


def test_directory_page_matches_branch_by_postcode():
    branches = [email(f"clinic{n}@smile.com.au", "jsonld", near_postcode=str(2000 + n)) for n in range(5)]
    branches.append(email("west@smile.com.au", "jsonld", near_postcode="2150"))
    merged = merge_site(lead(locality=None), site(emails=branches))
    assert [e.value for e in merged.emails] == ["west@smile.com.au"]


def test_failed_crawl_only_records_the_status():
    merged = merge_site(lead(), SiteResult(url=URL, status="blocked"))
    assert merged.crawl_status == "blocked" and merged.emails == []


def test_site_text_is_carried_onto_the_lead():
    crawled = SiteResult(url=URL, status="ok", text="We offer implants.")
    assert merge_site(lead(), crawled).site_text == "We offer implants."
    assert merge_site(lead(), site()).site_text is None


# Place names in the region with the postcodes seen there, as the pipeline reads them from Overture.
PLACES = {"parramatta": {"2150"}, "maroubra": {"2035"}, "bondijunction": {"2022"}, "miranda": {"2228"},
          "sydney": {"2000", "2150", "2035"}}  # fmt: skip


def branch_emails(merged):
    return [e.value for e in drop_sibling_branches(merged, PLACES).emails]


def test_sibling_branch_addresses_on_a_small_chain_are_not_attached():
    chain = site(emails=[email("maroubra@smile.com.au"), email("parramatta@smile.com.au"), email("info@smile.com.au")])
    # Overture's locality is often just the city, so the branch is recognised by its postcode.
    parramatta = merge_site(lead(locality="Sydney"), chain)
    assert [e.value for e in parramatta.emails] == [
        "maroubra@smile.com.au", "parramatta@smile.com.au", "info@smile.com.au"]  # fmt: skip
    assert branch_emails(parramatta) == ["parramatta@smile.com.au", "info@smile.com.au"]
    maroubra = merge_site(lead(locality="Sydney", postcode="2035"), chain)
    assert branch_emails(maroubra) == ["maroubra@smile.com.au", "info@smile.com.au"]
    # A branch the site has no address for gets neither sibling's.
    assert branch_emails(merge_site(lead(locality="Sydney", postcode="2099"), chain)) == ["info@smile.com.au"]


def test_own_branch_is_recognised_by_name_or_website_and_in_compound_local_parts():
    chain = site(emails=[email("reception.bondi-junction@smile.com.au"), email("reception.maroubra@smile.com.au")])
    by_name = lead(name="Smile Dental Bondi Junction", locality="Sydney", postcode=None)
    assert branch_emails(merge_site(by_name, chain)) == ["reception.bondi-junction@smile.com.au"]
    by_url = lead(website=URL + "/locations/maroubra", locality="Sydney", postcode=None)
    assert branch_emails(merge_site(by_url, chain)) == ["reception.maroubra@smile.com.au"]


def test_single_location_addresses_are_kept():
    # One place-like address is not a naming scheme: Miranda may be the receptionist.
    alone = merge_site(lead(), site(emails=[email("miranda@smile.com.au"), email("info@smile.com.au")]))
    assert branch_emails(alone) == ["miranda@smile.com.au", "info@smile.com.au"]
    # The city the lead is in, and words that are not places at all.
    city = merge_site(lead(), site(emails=[email("sydney@smile.com.au"), email("parramatta@smile.com.au")]))
    assert branch_emails(city) == ["sydney@smile.com.au", "parramatta@smile.com.au"]
    roles = merge_site(lead(), site(emails=[email("manager@smile.com.au"), email("accounts@smile.com.au")]))
    assert branch_emails(roles) == ["manager@smile.com.au", "accounts@smile.com.au"]
    assert drop_sibling_branches(roles, PLACES) is roles


def test_lone_sibling_address_is_dropped_when_its_page_names_the_place():
    found = Found(value="maroubra@smile.com.au", page=URL + "/contact/maroubra/", method="mailto")
    assert branch_emails(merge_site(lead(), site(emails=[found]))) == []


def test_overture_addresses_are_never_dropped_as_siblings():
    held = lead(emails=[Contact(value="maroubra@smile.com.au")])
    merged = merge_site(held, site(emails=[email("maroubra@smile.com.au"), email("bondijunction@smile.com.au")]))
    assert branch_emails(merged) == ["maroubra@smile.com.au"]
