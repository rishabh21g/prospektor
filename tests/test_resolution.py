"""Entity resolution: each rule and veto, worked examples, merging, and the evaluation harness."""

from datetime import date

import pytest
from lake_fixtures import record

from prospektor.core.dedupe import dedupe
from prospektor.core.ids import place_key
from prospektor.resolution.config import Thresholds
from prospektor.resolution.evaluate import evaluate
from prospektor.resolution.keys import addr_key, entry, is_generic, name_key
from prospektor.resolution.lead import to_lead
from prospektor.resolution.resolve import resolve, shared_hosts
from prospektor.resolution.rules import match
from prospektor.resolution.site_agreement import LeadFacts, SiteFacts, site_agreement
from prospektor.sources.record import LegalEntity

T = Thresholds()
# About 110 m, 1.1 km and 6.7 km north of the default pin.
NEAR, MID, FAR = -33.869, -33.86, -33.81
PHONE, OTHER_PHONE = "+61290000001", "+61290000002"
SITE, OTHER_SITE = "http://smile-dental.com", "http://harbour-ortho.com"


def rule(a, b):
    found = match(entry(a, True), entry(b, True), T)
    return found.rule if found else None


def members(lead):
    return {(m.source, m.source_record_id): (m.match_rule, m.match_score) for m in lead.members}


# Keys


def test_name_keys_drop_punctuation_and_legal_forms():
    assert name_key("City Plumbing Pty. Ltd") == "city plumbing"
    assert name_key("Müller & Söhne GmbH") == "müller söhne"
    assert name_key("Ltd") == "ltd"  # never empty


def test_a_name_that_is_only_a_category_word_is_generic():
    assert is_generic(name_key("Dentist")) and is_generic(name_key("Hair Salons")) and is_generic("plumbing")
    assert not is_generic(name_key("Coastline Dental"))


def test_address_keys_need_the_parts_given_apart():
    apart = record("alltheplaces", "a", "X", postcode="2026 ")
    apart.address.street, apart.address.house_number = "Hall Street", "5A"
    assert addr_key(apart) == "2026|5a|hall"
    assert addr_key(record("overture", "o", "X")) is None


# Rules


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [
        # R2: phone and domain, within 2 km.
        ({"phones": (PHONE,), "websites": (SITE,)}, {"phones": (PHONE,), "websites": (SITE,), "lat": MID}, "R2"),
        # R2's guard: a chain's branches share the head-office number and the corporate site.
        ({"phones": (PHONE,), "websites": (SITE,)}, {"phones": (PHONE,), "websites": (SITE,), "lat": FAR}, None),
        # R2 without a trustworthy pin on one side: distance cannot speak against it.
        ({"phones": (PHONE,), "websites": (SITE,)},
         {"phones": (PHONE,), "websites": (SITE,), "lat": None, "lng": None}, "R2"),
        ({"phones": (PHONE,), "websites": (SITE,)},
         {"phones": (PHONE,), "websites": (SITE,), "lat": FAR, "geo_precision": "postcode"}, "R2"),
        # R3 and R4: one identifier, within 250 m.
        ({"websites": (SITE,)}, {"websites": (SITE,), "lat": NEAR}, "R3"),
        ({"websites": (SITE,)}, {"websites": (SITE,), "lat": MID}, None),
        ({"phones": (PHONE,)}, {"phones": (PHONE,), "lat": NEAR}, "R4"),
        ({"phones": (PHONE,)}, {"phones": (PHONE,), "lat": MID}, None),
        # A shared host is nobody's own domain.
        ({"websites": ("http://facebook.com/a",)}, {"websites": ("http://facebook.com/b",), "lat": NEAR}, None),
    ],
)  # fmt: skip
def test_identifier_rules(a, b, expected):
    assert rule(record("overture", "a", "Smile Dental", **a), record("overture", "b", "Harbour Ortho", **b)) == expected


def test_r5_joins_near_identical_names_nearby():
    assert rule(record("overture", "a", "Seaside Family Dental"), record("overture", "b", "Seaside Family Dental ", lat=NEAR)) == "R5"
    assert rule(record("overture", "a", "Seaside Family Dental"), record("overture", "b", "Seaside Family Dental", lat=MID)) is None
    assert rule(record("overture", "a", "Seaside Family Dental"), record("overture", "b", "Harbour Orthodontics", lat=NEAR)) is None
    # Legal forms do not make two names different.
    assert rule(record("overture", "a", "City Plumbing"), record("foursquare_os", "b", "City Plumbing Pty Ltd", lat=NEAR)) == "R5"


def test_r6_joins_the_same_address_when_a_pin_is_missing():
    def at(record_id, name, **fields):
        item = record("alltheplaces", record_id, name, lat=None, lng=None, postcode="2026", **fields)
        item.address.street, item.address.house_number = "Hall St", "5"
        return item

    assert rule(at("a", "Coastline Dental Care"), at("b", "Coastline Dental")) == "R6"
    assert rule(at("a", "Coastline Dental Care"), at("b", "Hall Street Pharmacy")) is None


def test_the_same_record_matches_itself():
    assert rule(record("overture", "a", "Smile"), record("overture", "a", "Smile", lat=FAR)) == "R1"


# Vetoes


def test_v1_two_different_registry_ids_are_two_businesses():
    def registered(record_id, number):
        legal = LegalEntity(scheme="no_orgnr", id=number)
        return record("brreg", record_id, "Rørlegger AS", phones=(PHONE,), websites=(SITE,), legal=legal)

    assert rule(registered("a", "111"), registered("b", "222")) is None
    assert rule(registered("a", "111"), registered("b", "111")) == "R2"


def test_v2_similar_names_with_entirely_different_contacts_stay_apart():
    a = record("overture", "a", "City Smiles Dental", phones=(PHONE,), websites=("http://citysmiles.com",))
    b = record("overture", "b", "City Smile Dental", phones=(OTHER_PHONE,), websites=("http://citysmile.com.au",), lat=NEAR)
    assert rule(a, b) is None
    # With nothing to contradict the names, they are one business, as `dedupe` has them.
    assert rule(a, record("overture", "c", "City Smile Dental", lat=NEAR)) == "R5"
    assert len(dedupe([to_lead(lead) for lead in resolve([a, b])])) == 1  # what `dedupe` alone does


def test_v3_a_generic_name_needs_more_than_the_name():
    assert rule(record("overture", "a", "Dentist"), record("overture", "b", "Dentist", lat=NEAR)) is None
    assert rule(record("overture", "a", "Dentist", phones=(PHONE,)), record("overture", "b", "Dentist", phones=(PHONE,), lat=NEAR)) == "R4"


def test_v4_one_spider_two_refs_are_two_locations_even_on_the_same_pin():
    def branch(record_id, ref, spider="specsavers_au"):
        return record("alltheplaces", record_id, "Specsavers", phones=(PHONE,), websites=(SITE,),
                      source_dataset=spider, source_ref=ref)  # fmt: skip

    assert rule(branch("a", "101"), branch("b", "102")) is None
    # Two spiders covering one brand merge through the normal rules.
    assert rule(branch("a", "101"), branch("b", "102", spider="aggregator")) == "R2"


def test_v5_different_branches_stay_apart():
    a = record("alltheplaces", "a", "Specsavers", websites=(SITE,), branch="Bondi")
    b = record("foursquare_os", "b", "Specsavers", websites=(SITE,), branch="Bondi Junction", lat=NEAR)
    assert rule(a, b) is None
    assert rule(a, b.model_copy(update={"branch": "bondi "})) == "R3"


# Clustering


def test_names_chaining_along_a_street_are_split_but_shared_identifiers_hold():
    """A near B near C near D, each step 200 m: only the pair with a shared phone stays one business."""
    street = [
        record("overture", f"s{n}", "High Street Dental", lat=round(-33.87 + 0.0018 * n, 6), phones=phones)
        for n, phones in enumerate([(PHONE,), (PHONE,), (), ()])
    ]
    leads = resolve(street)
    assert sorted(sorted(key[1] for key in members(lead)) for lead in leads) == [["s0", "s1"], ["s2"], ["s3"]]
    # Two steps span 400 m, inside the limit: the name chain is believed.
    assert len(resolve(street[:3])) == 1


def test_a_companion_adds_to_a_business_and_never_founds_one():
    dentist = record("overture", "d", "Smile Dental", phones=(PHONE,))
    same = record("foursquare_os", "f", "Smile Dental Clinic", phones=(PHONE,), emails=("hello@smile-dental.com",),
                  categories=(), confidence=None, lat=NEAR)  # fmt: skip
    cafe = record("overture", "c", "Corner Cafe", categories=("cafe",), lat=NEAR)
    other_cafe = record("foursquare_os", "c2", "Corner Cafe", categories=(), lat=NEAR)

    leads = resolve([dentist], [same, cafe, other_cafe])

    assert len(leads) == 1
    assert members(leads[0]) == {("foursquare_os", "f"): ("R4", 0.92), ("overture", "d"): ("R4", 0.92)}
    assert [c.value for c in leads[0].contacts if c.field == "email"] == ["hello@smile-dental.com"]


def test_an_identifier_shared_by_too_many_records_is_not_used_to_link():
    mall = [
        record("overture", f"m{n}", f"Mall Shop {n}", phones=(PHONE,), websites=(SITE,), lat=round(-33.87 + n * 0.006, 6))
        for n in range(6)
    ]
    assert len(resolve(mall)) == 1
    assert len(resolve(mall, thresholds=Thresholds(max_block=5))) == 6


def test_a_domain_many_unlike_businesses_share_is_treated_as_a_shared_host():
    booked = [
        record("overture", f"b{n}", name, websites=(f"http://salonkee.lu/{n}",), lat=round(-33.87 + n * 2e-4, 6))
        for n, name in enumerate(["Atelier Nord", "Hair by Lena", "Coiffure Max", "Studio Zen", "Kapsalon Bo"])
    ]
    assert shared_hosts([entry(r, True) for r in booked], T) == {"salonkee.lu"}
    assert len(resolve(booked)) == 5
    chain = [r.model_copy(update={"name": "Supercuts", "brand_wikidata": "Q1"}) for r in booked]
    assert shared_hosts([entry(r, True) for r in chain], T) == set()


def test_resolution_is_the_same_whatever_order_the_records_arrive_in():
    records = [
        record("overture", "a", "Smile Dental", phones=(PHONE,), confidence=0.7),
        record("overture", "b", "Smile Dental Care", phones=(PHONE,), lat=NEAR, confidence=0.9),
        record("foursquare_os", "c", "Smile Dental", lat=NEAR, confidence=None),
        record("overture", "d", "Harbour Orthodontics", lat=FAR),
    ]
    assert resolve(records) == resolve(records[::-1]) == resolve([*records, *records])


# Merging


def test_worked_example_a_three_sources_one_dentist():
    overture = record("overture", "ov", "Coastline Dental Care", lat=-33.8915, lng=151.2767, phones=("+61255501234",),
                      websites=("http://coastlinedentalcare.com",), confidence=0.7, upstreams=["meta", "Overture"])  # fmt: skip
    foursquare = record("foursquare_os", "fsq", "Coastline Dental", lat=-33.8917, lng=151.277, phones=("+61255501234",),
                        websites=("http://facebook.com/coastlinedental",), emails=("reception@coastlinedentalcare.com",),
                        categories=("dental_clinic",), confidence=None)  # fmt: skip

    (lead,) = resolve([overture, foursquare])

    assert members(lead) == {("foursquare_os", "fsq"): ("R4", 0.92), ("overture", "ov"): ("R4", 0.92)}
    assert lead.primary.name == "Coastline Dental"  # Foursquare outranks Overture
    assert lead.primary.website == "http://coastlinedentalcare.com"  # an own domain over a Facebook page
    assert [(c.value, c.source) for c in lead.contacts if c.field == "phone"] == [
        ("+61255501234", "foursquare_os"), ("+61255501234", "overture"),
    ]  # fmt: skip
    assert [c.source for c in lead.contacts if c.field == "email"] == ["foursquare_os"]
    assert lead.confidence == pytest.approx(0.8)  # Overture's 0.7 plus one independent source
    # The identity stays the Overture record's: a lead found before Foursquare existed keeps its key.
    assert lead.anchor == ("overture", "ov") and lead.place_key == place_key("overture", "ov")
    as_lead = to_lead(lead)
    assert (as_lead.id, as_lead.source, as_lead.domain) == ("ov", "overture", "coastlinedentalcare.com")
    assert [(p.value, p.source) for p in as_lead.phones] == [("+61255501234", "foursquare_os")]


def test_an_overture_row_built_from_foursquare_is_not_a_second_opinion():
    overture = record("overture", "ov", "Coastline Dental", phones=(PHONE,), confidence=0.7, upstreams=["Foursquare", "Overture"])
    foursquare = record("foursquare_os", "fsq", "Coastline Dental", phones=(PHONE,), confidence=None)
    (lead,) = resolve([overture, foursquare])
    assert lead.confidence == pytest.approx(0.7)


def test_worked_example_b_a_chain_with_one_national_number_stays_two_leads():
    def branch(record_id, lat):
        return record("overture", record_id, "Opticians", lat=lat, phones=("+611300000000",),
                      websites=("http://opticians-chain.com",), brand_wikidata="Q42")  # fmt: skip

    leads = resolve([branch("north", -33.80), branch("south", -33.86)])
    assert len(leads) == 2 and {lead.chain_key for lead in leads} == {"Q42"}
    # `dedupe`'s rule A merges them into one lead, whatever the distance.
    assert len(dedupe([to_lead(lead) for lead in leads])) == 1


def test_a_domain_on_three_leads_groups_them_as_a_chain_without_merging():
    branches = [record("overture", f"b{n}", f"Northshore Smiles {n}", lat=-33.8 - n * 0.03, websites=("http://northshoresmiles.com.au",)) for n in range(3)]
    leads = resolve(branches)
    assert len(leads) == 3 and {lead.chain_key for lead in leads} == {"northshoresmiles.com.au"}
    assert {lead.chain_key for lead in resolve(branches[:2])} == {None}


def test_worked_example_c_a_register_record_attaches_and_never_names_the_lead():
    plumber = record("overture", "ov", "Rørlegger Nordmann", country="NO", lat=59.91, lng=10.75, phones=("+4722334455",),
                     websites=("http://rorlegger-nordmann.com",), categories=("plumbing",))  # fmt: skip
    legal = LegalEntity(scheme="no_orgnr", id="912345678", legal_name="NORDMANN RØR AS", industry_codes=["nace:43.220"])
    unit = record("brreg", "912345678", "NORDMANN RØR AS", country="NO", lat=None, lng=None, phones=("+4722334455",),
                  websites=("http://www.rorlegger-nordmann.com",), emails=("post@rorlegger-nordmann.com",),
                  categories=(), record_kind="establishment", legal=legal, confidence=None)  # fmt: skip

    (lead,) = resolve([plumber], [unit])

    assert members(lead)[("brreg", "912345678")] == ("R2", 0.98)
    assert lead.primary.name == "Rørlegger Nordmann" and (lead.primary.lat, lead.primary.lng) == (59.91, 10.75)
    assert lead.legal.id == "912345678"
    assert [(c.value, c.source) for c in lead.contacts if c.field == "email"] == [("post@rorlegger-nordmann.com", "brreg")]


def test_worked_example_e_same_building_different_contacts():
    a = record("overture", "a", "City Smiles Dental", phones=(PHONE,), websites=("http://citysmiles.com",))
    b = record("overture", "b", "City Smile Dentistry", phones=(OTHER_PHONE,), websites=("http://citysmile.com.au",), lat=-33.87018)
    assert len(resolve([a, b])) == 2


def test_a_dated_closure_closes_a_business_another_source_says_nothing_about():
    listed = record("overture", "ov", "Old Dental", phones=(PHONE,))  # Overture rarely states a status
    closed = record("foursquare_os", "fsq", "Old Dental", phones=(PHONE,), operating_status="permanently_closed",
                    closed_on=date(2025, 3, 2), confidence=None)  # fmt: skip
    assert resolve([listed], [closed]) == []


def test_a_later_sighting_reopens_and_an_earlier_one_does_not():
    closed = record("foursquare_os", "fsq", "Old Dental", phones=(PHONE,), operating_status="permanently_closed",
                    closed_on=date(2026, 3, 2), confidence=None)  # fmt: skip

    def seen_open(when):
        return record("alltheplaces", "atp", "Old Dental", phones=(PHONE,), operating_status="open",
                      source_updated_on=when, confidence=None)  # fmt: skip

    assert len(resolve([seen_open(date(2026, 9, 26))], [closed])) == 1
    assert resolve([seen_open(date(2026, 1, 1))], [closed]) == []


def test_a_lead_with_only_org_scoped_members_is_keyed_by_that_member():
    google = record("google_places", "ChIJ1", "Customer Only Dental", data_scope="org", confidence=None)
    (lead,) = resolve([google])
    assert lead.anchor == ("google_places", "ChIJ1") and lead.members[0].key_scope == "customer"
    shared = record("foursquare_os", "fsq", "Customer Only Dental", lat=NEAR, confidence=None)
    (lead,) = resolve([google, shared])
    assert lead.anchor == ("foursquare_os", "fsq")  # a shared record is the identity whenever there is one
    assert lead.confidence == pytest.approx(1.0)  # 0.9 prior plus one independent source


def test_a_single_overture_place_keeps_the_identity_v1_gave_it():
    best = record("overture", "best", "Smile Dental", phones=(PHONE,), confidence=0.9)
    duplicate = record("overture", "dup", "Smile Dental Care", phones=(PHONE,), websites=(SITE,), lat=NEAR, confidence=0.7)
    companion = record("overture", "other", "Smile Dental Lab", phones=(PHONE,), categories=("laboratory",), confidence=0.99)

    (lead,) = resolve([best, duplicate], [companion])
    as_lead = to_lead(lead)

    v1 = dedupe([to_lead(solo) for solo in resolve([best]) + resolve([duplicate])])
    assert len(v1) == 1 and v1[0].id == as_lead.id == "best"
    assert lead.place_key == place_key("overture", "best")
    assert (as_lead.name, as_lead.website, as_lead.confidence) == ("Smile Dental", SITE, 0.99)


def test_a_lead_carries_v1s_contact_shape():
    (lead,) = resolve([record("overture", "ov", "Smile Dental", phones=(PHONE,), emails=("info@smile-dental.com",))])
    as_lead = to_lead(lead)
    assert as_lead.phones[0].model_dump() == {
        "value": PHONE, "source": "overture", "page": None, "confirmed": False, "kind": None, "mx": None,
        "verification": None, "verified_by": None, "fetched": "2026-09-23",
    }  # fmt: skip
    assert (as_lead.emails[0].kind, as_lead.category) == ("generic", "dental_clinic")


def test_thresholds_can_be_set_from_the_environment(monkeypatch):
    monkeypatch.setenv("PROSPEKTOR_ER_FAR_KM", "10")
    monkeypatch.setenv("PROSPEKTOR_ER_MAX_BLOCK", "50")
    assert (Thresholds.from_env().far_km, Thresholds.from_env().max_block, Thresholds.from_env().near_km) == (10.0, 50, 0.25)
    a = record("overture", "a", "Smile", phones=(PHONE,), websites=(SITE,))
    b = record("overture", "b", "Smile", phones=(PHONE,), websites=(SITE,), lat=FAR)
    assert len(resolve([a, b])) == 1 and len(resolve([a, b], thresholds=T)) == 2


# The site-agreement rule


@pytest.mark.parametrize(
    ("site", "agreement"),
    [
        (SiteFacts(phones=frozenset({PHONE})), "phone"),
        (SiteFacts(postcodes=frozenset({"SW1A1AA"})), "postcode"),
        (SiteFacts(names=("Contact us", "Bondi Physiotherapy Clinic")), "name"),
        (SiteFacts(registry_ids=frozenset({"912345678"})), "registry_id"),
        # Worked example D: a group's site in another city, with none of the lead's details on it.
        (SiteFacts(phones=frozenset({OTHER_PHONE}), postcodes=frozenset({"4000"}), names=("Health Group",)), None),
        (SiteFacts(), None),
    ],
)
def test_a_site_must_agree_with_the_lead_before_its_values_are_attached(site, agreement):
    lead = LeadFacts(name="Bondi Physiotherapy", phones=frozenset({PHONE}), postcode="SW1A 1AA", registry_id="912345678")
    assert site_agreement(lead, site) == agreement


# The evaluation harness


def test_the_harness_reports_what_a_second_source_adds_and_which_merges_to_look_at():
    overture = [
        record("overture", "o1", "Coastline Dental Care", phones=(PHONE,)),
        record("overture", "o2", "Harbour Orthodontics", lat=MID),
        record("overture", "o3", "Raymond Beck Dental", websites=("http://directory.com/beck",), lat=FAR),
    ]
    foursquare = [
        record("foursquare_os", "f1", "Coastline Dental", phones=(PHONE,), lat=NEAR, confidence=None),
        record("foursquare_os", "f2", "Northside Dental", lat=-33.7, confidence=None),
        # The same directory page as o3's website, 100 m away: joined by R3, and almost certainly wrong.
        record("foursquare_os", "f3", "Cafe Interview", websites=("http://directory.com/cafe",), lat=FAR + 0.001, confidence=None),
    ]

    report = evaluate({"overture": overture, "foursquare_os": foursquare})

    assert report.records == {"overture": 3, "foursquare_os": 3} and report.alone == {"overture": 3, "foursquare_os": 3}
    assert (report.unique, report.cross_source) == (4, 2)
    assert report.only == {"overture": 1, "foursquare_os": 1}
    assert report.merges == {"R4": 2, "R3": 2}
    (suspect,) = report.suspicious
    assert suspect.names == ["Cafe Interview", "Raymond Beck Dental"] and suspect.rules == ["R3"]
    assert any("alike" in reason for reason in suspect.reasons)
