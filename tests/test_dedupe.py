from prospektor.core.dedupe import dedupe
from prospektor.core.models import Contact, Lead


def lead(id, name, lat=-33.87, lng=151.21, phones=(), emails=(), **fields):
    return Lead(
        id=id,
        name=name,
        lat=lat,
        lng=lng,
        phones=[Contact(value=p) for p in phones],
        emails=[Contact(value=e) for e in emails],
        **fields,
    )


def test_same_domain_nearby_is_merged_and_contacts_are_combined():
    merged = dedupe(
        [
            lead("a", "Smile Dental", domain="smile.com.au", website="http://smile.com.au", confidence=0.9),
            lead("b", "Smile Dental Care", lat=-33.8701, domain="smile.com.au", phones=["+61290000001"],
                 emails=["info@smile.com.au"], confidence=0.7),
        ]
    )
    assert len(merged) == 1
    assert merged[0].id == "a"
    assert [p.value for p in merged[0].phones] == ["+61290000001"]
    assert [e.value for e in merged[0].emails] == ["info@smile.com.au"]


def test_chain_branches_far_apart_stay_separate():
    leads = [
        lead("a", "Northshore Smiles Parramatta", lat=-33.815, lng=151.00, domain="northshoresmiles.com.au"),
        lead("b", "Northshore Smiles Bondi", lat=-33.891, lng=151.27, domain="northshoresmiles.com.au"),
    ]
    assert len(dedupe(leads)) == 2


def test_same_phone_and_domain_is_merged_regardless_of_distance():
    leads = [
        lead("a", "City Plumbing", lat=-33.80, domain="cityplumbing.com", phones=["+61290000002"]),
        lead("b", "City Plumbing Pty Ltd", lat=-33.90, domain="cityplumbing.com", phones=["+61290000002"]),
    ]
    assert len(dedupe(leads)) == 1


def test_near_identical_names_nearby_are_merged():
    leads = [lead("a", "Seaside Family Dental"), lead("b", "Seaside Family Dental ", lat=-33.8702)]
    assert len(dedupe(leads)) == 1


def test_different_businesses_in_the_same_building_stay_separate():
    leads = [
        lead("a", "Seaside Family Dental", domain="seasidefamilydental.com.au"),
        lead("b", "Harbour Orthodontics", domain="harbourortho.com.au"),
    ]
    assert len(dedupe(leads)) == 2


def test_empty():
    assert dedupe([]) == []
